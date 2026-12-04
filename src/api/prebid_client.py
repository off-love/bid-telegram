"""
사전규격정보서비스 API 클라이언트

사전규격공개 정보를 업종별로 조회합니다.
"""

from __future__ import annotations

import logging
import os
import time
from typing import Any
from urllib.parse import unquote

import requests

from src.core.models import BidType, PreBidNotice
from src.utils.time_utils import get_query_range, split_query_range

logger = logging.getLogger(__name__)

BASE_URL = "https://apis.data.go.kr/1230000/ao/HrcspSsstndrdInfoService"
MAX_PAGES = 20
MAX_QUERY_DAYS = 5


def _get_api_key() -> str:
    """사전규격 API 인증키 (별도 키 또는 공용 키)"""
    key = os.environ.get("G2B_PREBID_API_KEY", "")
    if not key:
        key = os.environ.get("G2B_API_KEY", "")
    if not key:
        raise ValueError(
            "G2B_PREBID_API_KEY 또는 G2B_API_KEY 환경변수가 설정되지 않았습니다."
        )
    if "%" in key:
        key = unquote(key)
    return key


def _build_operation_name(bid_type: BidType) -> str:
    """사전규격 API 오퍼레이션 이름"""
    mapping = {
        BidType.SERVICE: "getPublicPrcureThngInfoServcPPSSrch",
        BidType.GOODS: "getPublicPrcureThngInfoThngPPSSrch",
        BidType.CONSTRUCTION: "getPublicPrcureThngInfoCnstwkPPSSrch",
        BidType.FOREIGN: "getPublicPrcureThngInfoFrgcptPPSSrch",
    }
    return mapping[bid_type]


def _safe_str(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _parse_int(value: Any) -> int:
    if value is None:
        return 0
    cleaned = str(value).replace(",", "").strip()
    if not cleaned:
        return 0
    try:
        return int(cleaned)
    except ValueError:
        try:
            return int(float(cleaned))
        except (ValueError, TypeError):
            return 0


def _sanitize_error(error: object, api_key: str) -> str:
    """오류 메시지에 API 키가 노출되지 않도록 마스킹합니다."""
    message = str(error)
    if api_key:
        message = message.replace(api_key, "[REDACTED]")
    return message


def _parse_prebid_notice(item: dict[str, Any], bid_type: BidType) -> PreBidNotice:
    """API 응답 항목을 PreBidNotice 객체로 변환"""
    prcure_no = _safe_str(item.get("bfSpecRgstNo") or item.get("refNo") or "")

    prcure_nm = _safe_str(
        item.get("prcureNm") or item.get("bidNtceNm") or item.get("prdctClsfcNoNm") or ""
    )

    ntce_instt_nm = _safe_str(
        item.get("orderInsttNm") or item.get("ntceInsttNm") or item.get("rlDminsttNm") or item.get("insttNm") or ""
    )

    rcpt_dt = _safe_str(item.get("rgstDt") or item.get("rcptDt") or "")

    opnn_reg_clse_dt = _safe_str(
        item.get("opninRgstClseDt") or item.get("bfSpecOpnnRcptClseDt") or ""
    )

    asign_bdgt_amt = _parse_int(item.get("asignBdgtAmt") or item.get("bdgtAmt"))

    dtl_url = ""
    if prcure_no:
        dtl_url = f"https://www.g2b.go.kr:8081/ep/preparation/prebid/preBidDetail.do?preBidRegNo={prcure_no}"

    return PreBidNotice(
        prcure_no=prcure_no,
        prcure_nm=prcure_nm,
        ntce_instt_nm=ntce_instt_nm,
        rcpt_dt=rcpt_dt,
        opnn_reg_clse_dt=opnn_reg_clse_dt,
        asign_bdgt_amt=asign_bdgt_amt,
        dtl_url=dtl_url,
        bid_type=bid_type,
    )


def _request_json_with_retry(
    url: str,
    params: dict[str, str],
    api_key: str,
    max_retries: int = 3,
    timeout: int = 30,
) -> dict[str, Any]:
    """일시적 네트워크·서버 오류(429/5xx)에 대해 지수 백오프로 재시도합니다."""
    last_error: Exception | None = None
    for attempt in range(max_retries):
        try:
            response = requests.get(url, params=params, timeout=timeout)
            status_code = getattr(response, "status_code", 200)
            if status_code == 429 or 500 <= status_code < 600:
                if attempt < max_retries - 1:
                    logger.warning(
                        "사전규격 API HTTP %d 응답, 재시도 (%d/%d)",
                        status_code,
                        attempt + 1,
                        max_retries,
                    )
                    time.sleep(2 ** attempt)
                    continue
                response.raise_for_status()

            response.raise_for_status()
            return response.json()
        except requests.HTTPError as e:
            status_code = getattr(getattr(e, "response", None), "status_code", 0)
            safe_err = _sanitize_error(e, api_key)
            if status_code == 429 or 500 <= status_code < 600:
                last_error = RuntimeError(f"사전규격 API HTTP 오류: {safe_err}")
                if attempt < max_retries - 1:
                    time.sleep(2 ** attempt)
                    continue
                raise last_error from e
            raise RuntimeError(f"사전규격 API HTTP 오류: {safe_err}") from e
        except (requests.RequestException, ValueError) as e:
            safe_err = _sanitize_error(e, api_key)
            last_error = RuntimeError(f"사전규격 API 요청 실패: {safe_err}")
            logger.warning(
                "사전규격 API 호출 실패 (%d/%d): %s",
                attempt + 1,
                max_retries,
                safe_err,
            )
            if attempt < max_retries - 1:
                time.sleep(2 ** attempt)
                continue
            raise last_error from e

    raise last_error or RuntimeError("사전규격 API 요청 실패")


def _extract_items(response_data: dict[str, Any]) -> tuple[list[dict[str, Any]], int]:
    if not isinstance(response_data, dict):
        raise RuntimeError("사전규격 API 응답 형식이 올바르지 않습니다.")

    error_resp = response_data.get("nkoneps.com.response.ResponseError")
    if error_resp and "response" not in response_data:
        err_header = error_resp.get("header", {})
        err_code = str(err_header.get("resultCode", "ERROR"))
        err_msg = err_header.get("resultMsg", "알 수 없음")
        raise RuntimeError(f"사전규격 API 오류 [{err_code}]: {err_msg}")

    resp = response_data.get("response", {})
    header = resp.get("header", {})
    result_code = str(header.get("resultCode", ""))

    if result_code != "00":
        raise RuntimeError(
            "사전규격 API 오류 "
            f"[{result_code}]: {header.get('resultMsg', '알 수 없음')}"
        )

    body = resp.get("body", {})
    try:
        total_count = int(body.get("totalCount", 0))
    except (ValueError, TypeError):
        total_count = 0

    items = body.get("items", [])
    if isinstance(items, dict) and "item" in items:
        items = items["item"]
    if not items:
        return [], total_count

    if isinstance(items, dict):
        items = [items]

    return items, total_count


def _fetch_prebid_page(
    bid_type: BidType,
    page_no: int = 1,
    num_of_rows: int = 999,
    inqry_bgn_dt: str = "",
    inqry_end_dt: str = "",
    keyword: str = "",
) -> dict[str, Any]:
    """API 한 페이지 호출"""
    operation = _build_operation_name(bid_type)
    url = f"{BASE_URL}/{operation}"
    api_key = _get_api_key()

    params = {
        "ServiceKey": api_key,
        "type": "json",
        "pageNo": str(page_no),
        "numOfRows": str(num_of_rows),
        "inqryDiv": "1",
        "inqryBgnDt": inqry_bgn_dt,
        "inqryEndDt": inqry_end_dt,
    }

    if keyword:
        params["prdctClsfcNoNm"] = keyword

    logger.debug(
        "사전규격 API 호출: %s (키워드=%s, 기간=%s~%s, page=%d)",
        operation, keyword or "전체", inqry_bgn_dt, inqry_end_dt, page_no,
    )

    return _request_json_with_retry(url, params, api_key)


def fetch_prebid_notices(
    bid_type: BidType,
    keyword: str = "",
    buffer_hours: int = 1,
    max_results: int = 999,
    inqry_bgn_dt: str | None = None,
    inqry_end_dt: str | None = None,
) -> list[PreBidNotice]:
    """사전규격 공개 목록 조회 (페이지네이션 및 구간 분할 지원)"""
    if inqry_bgn_dt and inqry_end_dt:
        bgn_dt, end_dt = inqry_bgn_dt, inqry_end_dt
    else:
        bgn_dt, end_dt = get_query_range(buffer_hours)

    page_size = min(max(max_results, 1), 999)
    all_notices: list[PreBidNotice] = []
    seen_keys: set[str] = set()

    for chunk_bgn, chunk_end in split_query_range(bgn_dt, end_dt, max_days=MAX_QUERY_DAYS):
        chunk_count = 0
        page_no = 1

        while True:
            data = _fetch_prebid_page(
                bid_type=bid_type,
                page_no=page_no,
                num_of_rows=page_size,
                inqry_bgn_dt=chunk_bgn,
                inqry_end_dt=chunk_end,
                keyword=keyword,
            )

            items, total_count = _extract_items(data)
            if not items:
                break

            for item in items:
                notice = _parse_prebid_notice(item, bid_type)
                chunk_count += 1
                if notice.unique_key not in seen_keys:
                    seen_keys.add(notice.unique_key)
                    all_notices.append(notice)

            logger.info(
                "  → 사전규격 %d건 조회 (페이지 %d, 전체 %d건)",
                len(items), page_no, total_count,
            )

            if (total_count > 0 and chunk_count >= total_count) or (
                total_count == 0 and len(items) < page_size
            ) or page_no >= MAX_PAGES:
                break

            page_no += 1
            time.sleep(0.3)

    logger.info("사전규격 조회 완료: %s %s → %d건", bid_type.display_name, keyword or "(전체)", len(all_notices))
    return all_notices
