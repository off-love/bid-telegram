import pytest
import requests

from src.lh.client import LhApiError, fetch_notices, fetch_pans


class _FakeResponse:
    def __init__(self, status_code: int, json_data=None, json_error: bool = False):
        self.status_code = status_code
        self._json_data = json_data
        self._json_error = json_error

    def json(self):
        if self._json_error:
            raise ValueError("Invalid JSON")
        return self._json_data


class _FakeSession:
    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = []

    def post(self, url, json=None, headers=None, timeout=None):
        self.calls.append({"url": url, "json": json, "headers": headers, "timeout": timeout})
        item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def close(self):
        pass


def test_fetch_pans_parses_valid_response():
    payload = {
        "pageUnitCnt": 20,
        "totCnt": 59,
        "pageNo": 1,
        "resultList": [
            {
                "lrePanNo": "LR26102601",
                "panNm": "경산대임 공공주택지구 지적확정측량 용...",
                "panStDt": "2026-11-02",
                "panEdDt": "2026-11-13",
                "araHdqNm": "대구경북지역본부",
                "depNm": "단지사업2팀",
                "rpsbEmpnm": "박수민",
                "lrePanPgrsSsCd": "05",
                "lrePanPgrsSsNm": "예비선정",
            }
        ],
    }
    sess = _FakeSession([_FakeResponse(200, payload)])
    pans = fetch_pans(session=sess, sleep_fn=lambda _: None)

    assert len(pans) == 1
    assert pans[0].lre_pan_no == "LR26102601"
    assert pans[0].status_cd == "05"
    assert pans[0].status_nm == "예비선정"
    assert pans[0].rpsb_empnm == "박수민"


def test_fetch_notices_parses_valid_response():
    payload = {
        "pageUnitCnt": 20,
        "totCnt": 33,
        "pageNo": 1,
        "resultList": [
            {
                "anncFctsSn": 35,
                "anncFctsTl": "구리갈매역세권 공공주택지구 지적확정측량 용역 업체 선정 결과 공지",
                "anncFctsCts": "1. [주관업체] 주식회사 한양지에스티(50%)",
                "anncUpdDttm": "2026.10.26",
            }
        ],
    }
    sess = _FakeSession([_FakeResponse(200, payload)])
    notices = fetch_notices(session=sess, sleep_fn=lambda _: None)

    assert len(notices) == 1
    assert notices[0].annc_fcts_sn == "35"
    assert notices[0].detail_url.endswith("anncFctsSn=35")


def test_fetch_raises_on_html_or_missing_result_list():
    sess_html = _FakeSession([_FakeResponse(200, json_error=True)])
    with pytest.raises(LhApiError):
        fetch_pans(session=sess_html, sleep_fn=lambda _: None)

    sess_bad_schema = _FakeSession([_FakeResponse(200, {"message": "maintenance"})])
    with pytest.raises(LhApiError):
        fetch_notices(session=sess_bad_schema, sleep_fn=lambda _: None)

    sess_missing_pk = _FakeSession([_FakeResponse(200, {"resultList": [{"foo": "bar"}]})])
    with pytest.raises(LhApiError):
        fetch_pans(session=sess_missing_pk, sleep_fn=lambda _: None)


def test_fetch_retries_on_500_and_network_error():
    delays = []
    sess_fail = _FakeSession([
        _FakeResponse(503),
        _FakeResponse(503),
        _FakeResponse(503),
    ])
    with pytest.raises(LhApiError):
        fetch_pans(session=sess_fail, sleep_fn=delays.append)
    assert delays == [2, 4]

    delays.clear()
    sess_recover = _FakeSession([
        requests.ConnectionError("temporary"),
        _FakeResponse(200, {"resultList": []}),
    ])
    assert fetch_notices(session=sess_recover, sleep_fn=delays.append) == []
    assert delays == [2]
