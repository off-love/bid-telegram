import requests

from src.api import prebid_client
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


def _prebid_item(no: str, amt: str = "100,000,000") -> dict:
    return {
        "bfSpecRgstNo": no,
        "prdctClsfcNoNm": "지적확정측량 용역",
        "orderInsttNm": "충청남도개발공사",
        "rgstDt": "2026-12-03 10:17:31",
        "opninRgstClseDt": "2026-12-08 18:00:00",
        "asignBdgtAmt": amt,
    }


def test_prebid_api_key_uses_prebid_secret_without_common_key(monkeypatch):
    monkeypatch.delenv("G2B_API_KEY", raising=False)
    monkeypatch.setenv("G2B_PREBID_API_KEY", "prebid-key")

    assert prebid_client._get_api_key() == "prebid-key"


def test_fetch_prebid_notices_uses_prdct_clsfc_only_splits_and_retries(monkeypatch):
    calls = []
    attempts = {"count": 0}

    def fake_get(url, params, timeout):
        attempts["count"] += 1
        calls.append((url, dict(params)))
        if attempts["count"] == 1:
            return _Response({}, status_code=500)
        if params["inqryBgnDt"] == "202611260000":
            return _Response(
                {
                    "response": {
                        "header": {"resultCode": "00"},
                        "body": {"totalCount": 1, "items": [_prebid_item("R26BD0001", "50,000,000.0")]},
                    }
                }
            )
        return _Response(
            {
                "response": {
                    "header": {"resultCode": "00"},
                    "body": {"totalCount": 2, "items": [_prebid_item("R26BD0001"), _prebid_item("R26BD0002")]},
                }
            }
        )

    monkeypatch.setenv("G2B_PREBID_API_KEY", "prebid-key")
    monkeypatch.setattr(prebid_client.requests, "get", fake_get)
    monkeypatch.setattr(prebid_client.time, "sleep", lambda seconds: None)

    notices = prebid_client.fetch_prebid_notices(
        BidType.SERVICE,
        keyword="측량",
        inqry_bgn_dt="202611260000",
        inqry_end_dt="202612032200",
    )

    assert len(calls) == 3
    first_params = calls[1][1]
    assert first_params["prdctClsfcNoNm"] == "측량"
    assert "prcureNm" not in first_params
    assert "bidNtceNm" not in first_params
    assert [n.unique_key for n in notices] == ["R26BD0001", "R26BD0002"]
    assert notices[0].asign_bdgt_amt == 50_000_000


def test_prebid_api_key_unquotes_encoded_key_and_unwraps_item_dict(monkeypatch):
    monkeypatch.delenv("G2B_API_KEY", raising=False)
    monkeypatch.setenv("G2B_PREBID_API_KEY", "abc%2Bdef%3D%3D")
    assert prebid_client._get_api_key() == "abc+def=="

    items, total = prebid_client._extract_items(
        {
            "response": {
                "header": {"resultCode": "00"},
                "body": {"totalCount": 1, "items": {"item": [_prebid_item("R26BD9001")]}},
            }
        }
    )
    assert total == 1
    assert len(items) == 1
    assert items[0]["bfSpecRgstNo"] == "R26BD9001"
