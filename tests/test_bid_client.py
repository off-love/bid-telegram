import pytest
import requests

from src.api import bid_client
from src.core.models import BidType


class _Response:
    def __init__(self, payload, status_code: int = 200):
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code} Error", response=self)
        return None

    def json(self):
        return self._payload


def _bid_item(no: str, ord_: str = "000", name: str = "지적측량 입찰공고") -> dict:
    return {
        "bidNtceNo": no,
        "bidNtceOrd": ord_,
        "bidNtceNm": name,
        "ntceInsttNm": "서울특별시",
        "dmndInsttNm": "서울특별시",
        "bidNtceDt": "2026-04-30 10:00:00",
        "bidClseDt": "2026-05-07 18:00:00",
        "presmptPrce": "100000000",
        "bidNtceDtlUrl": "https://example.com/bid",
        "ntceDivNm": "일반",
    }


def test_fetch_bid_notices_uses_ppssrch_endpoint_and_query_range(monkeypatch):
    captured = {}

    def fake_get(url, params, timeout):
        captured["url"] = url
        captured["params"] = params
        captured["timeout"] = timeout
        return _Response(
            {
                "response": {
                    "header": {"resultCode": "00"},
                    "body": {
                        "totalCount": 1,
                        "items": [_bid_item("R26BK0001")],
                    },
                }
            }
        )

    monkeypatch.setenv("G2B_API_KEY", "api-key")
    monkeypatch.setattr(bid_client.requests, "get", fake_get)
    monkeypatch.setattr(bid_client.time, "sleep", lambda seconds: None)

    notices = bid_client.fetch_bid_notices(
        BidType.SERVICE,
        keyword="측량",
        inqry_bgn_dt="202604301000",
        inqry_end_dt="202604301100",
    )

    assert captured["url"].endswith("/getBidPblancListInfoServcPPSSrch")
    assert captured["params"]["inqryBgnDt"] == "202604301000"
    assert captured["params"]["inqryEndDt"] == "202604301100"
    assert captured["params"]["bidNtceNm"] == "측량"
    assert notices[0].unique_key == "R26BK0001-000"
    assert notices[0].dmin_instt_nm == "서울특별시"


def test_fetch_bid_notices_paginates_beyond_max_results_and_splits_long_range(monkeypatch):
    calls = []

    def fake_get(url, params, timeout):
        calls.append((params["inqryBgnDt"], params["inqryEndDt"], params["pageNo"]))
        if params["inqryBgnDt"] == "202611260000":
            if params["pageNo"] == "1":
                items = [_bid_item(f"R26BK1{i:04d}") for i in range(999)]
                return _Response({"response": {"header": {"resultCode": "00"}, "body": {"totalCount": 1001, "items": items}}})
            items = [_bid_item("R26BK10999"), _bid_item("R26BK11000")]
            return _Response({"response": {"header": {"resultCode": "00"}, "body": {"totalCount": 1001, "items": items}}})
        return _Response(
            {
                "response": {
                    "header": {"resultCode": "00"},
                    "body": {"totalCount": 2, "items": [_bid_item("R26BK11000"), _bid_item("R26BK20001")]},
                }
            }
        )

    monkeypatch.setenv("G2B_API_KEY", "api-key")
    monkeypatch.setattr(bid_client.requests, "get", fake_get)
    monkeypatch.setattr(bid_client.time, "sleep", lambda seconds: None)

    notices = bid_client.fetch_bid_notices(
        BidType.SERVICE,
        keyword="측량",
        max_results=999,
        inqry_bgn_dt="202611260000",
        inqry_end_dt="202612032200",
    )

    assert calls == [
        ("202611260000", "202612010000", "1"),
        ("202611260000", "202612010000", "2"),
        ("202612010000", "202612032200", "1"),
    ]
    assert len(notices) == 1002
    assert notices[-1].unique_key == "R26BK20001-000"


def test_fetch_bid_notices_retries_on_server_and_network_errors_and_redacts_key(monkeypatch):
    attempts = {"count": 0}

    def fake_get(url, params, timeout):
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise requests.ConnectionError("failed ServiceKey=secret-g2b-key")
        if attempts["count"] == 2:
            return _Response({}, status_code=503)
        return _Response({"response": {"header": {"resultCode": "00"}, "body": {"totalCount": 1, "items": [_bid_item("R26BK9999")]}}})

    monkeypatch.setenv("G2B_API_KEY", "secret-g2b-key")
    monkeypatch.setattr(bid_client.requests, "get", fake_get)
    monkeypatch.setattr(bid_client.time, "sleep", lambda seconds: None)

    notices = bid_client.fetch_bid_notices(
        BidType.SERVICE,
        keyword="측량",
        inqry_bgn_dt="202612010000",
        inqry_end_dt="202612010100",
    )
    assert attempts["count"] == 3
    assert [n.unique_key for n in notices] == ["R26BK9999-000"]


def test_extract_items_handles_nkoneps_response_error():
    with pytest.raises(RuntimeError, match=r"입찰공고 API 오류 \[07\]: 입력범위 초과"):
        bid_client._extract_items(
            {
                "nkoneps.com.response.ResponseError": {
                    "header": {"resultCode": "07", "resultMsg": "입력범위 초과"}
                }
            }
        )


def test_bid_api_key_uses_bid_secret_without_common_key(monkeypatch):
    monkeypatch.delenv("G2B_API_KEY", raising=False)
    monkeypatch.delenv("G2B_PREBID_API_KEY", raising=False)
    monkeypatch.setenv("G2B_BID_API_KEY", "bid-key")

    assert bid_client._get_api_key() == "bid-key"


def test_bid_api_key_unquotes_encoded_key_and_unwraps_item_dict(monkeypatch):
    monkeypatch.delenv("G2B_API_KEY", raising=False)
    monkeypatch.setenv("G2B_BID_API_KEY", "abc%2Bdef%2Fghi%3D%3D")
    assert bid_client._get_api_key() == "abc+def/ghi=="

    items, total = bid_client._extract_items(
        {
            "response": {
                "header": {"resultCode": "00"},
                "body": {"totalCount": 1, "items": {"item": _bid_item("R26BK9001")}},
            }
        }
    )
    assert total == 1
    assert len(items) == 1
    assert items[0]["bidNtceNo"] == "R26BK9001"
