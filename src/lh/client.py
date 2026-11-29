"""LH 지적확정측량 시스템(lcs.lh.or.kr) JSON API 클라이언트."""

from __future__ import annotations

import logging
import time
from typing import Any, Callable

import requests

from src.lh.models import (
    NOTICE_LIST_API_URL,
    NOTICE_LIST_VIEW_URL,
    PAN_LIST_API_URL,
    PAN_LIST_VIEW_URL,
    LhNotice,
    LhPan,
)

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT = 15
DEFAULT_MAX_RETRIES = 3
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (compatible; BidTelegramBot/1.0; +https://github.com/off-love/bid-telegram)"
)


class LhApiError(RuntimeError):
    """LH API 호출 또는 응답 스키마 검증 실패."""


def create_session() -> requests.Session:
    """LH 시스템 조회용 HTTP 세션을 생성한다."""
    session = requests.Session()
    session.headers.update({
        "User-Agent": DEFAULT_USER_AGENT,
        "Accept": "application/json, text/javascript, */*; q=0.01",
    })
    return session


def _post_json(
    session: requests.Session,
    url: str,
    payload: dict[str, Any],
    referer: str,
    timeout: int = DEFAULT_TIMEOUT,
    max_retries: int = DEFAULT_MAX_RETRIES,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """JSON POST 요청을 수행하고 응답 스키마(resultList)를 검증한다."""
    headers = {
        "Content-Type": "application/json",
        "X-Requested-With": "XMLHttpRequest",
        "Referer": referer,
    }
    last_error: Exception | None = None

    for attempt in range(max_retries):
        try:
            resp = session.post(url, json=payload, headers=headers, timeout=timeout)
            if resp.status_code >= 500:
                raise LhApiError(f"LH 서버 오류 HTTP {resp.status_code}: {url}")
            if resp.status_code != 200:
                raise LhApiError(f"예상치 못한 HTTP 상태 {resp.status_code}: {url}")

            try:
                data = resp.json()
            except ValueError as exc:
                raise LhApiError(f"JSON 파싱 실패 (사이트 점검/리다이렉트 가능성): {url}") from exc

            if not isinstance(data, dict) or not isinstance(data.get("resultList"), list):
                raise LhApiError(f"응답 스키마 오류(resultList 누락): {url}")

            return data

        except (requests.RequestException, LhApiError) as exc:
            last_error = exc
            is_retryable = isinstance(exc, requests.RequestException) or "서버 오류" in str(exc)
            if is_retryable and attempt < max_retries - 1:
                delay = 2 ** (attempt + 1)
                logger.warning(
                    "LH API 재시도 (%d/%d, %d초 후): %s",
                    attempt + 1,
                    max_retries,
                    delay,
                    exc,
                )
                sleep_fn(delay)
                continue
            raise LhApiError(str(exc)) from exc

    raise LhApiError(str(last_error or "LH API 요청 실패"))


def fetch_pans(
    page_no: int = 1,
    page_unit_cnt: int = 20,
    session: requests.Session | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> list[LhPan]:
    """LH 공고 목록을 조회한다."""
    own_session = session is None
    sess = session or create_session()
    try:
        data = _post_json(
            sess,
            PAN_LIST_API_URL,
            {
                "panNm": "",
                "lrePanPgrsSsCd": "",
                "pageNo": page_no,
                "pageUnitCnt": page_unit_cnt,
            },
            referer=PAN_LIST_VIEW_URL,
            sleep_fn=sleep_fn,
        )
    finally:
        if own_session:
            sess.close()

    rows = data["resultList"]
    pans = [LhPan.from_api(row) for row in rows if isinstance(row, dict)]
    valid_pans = [p for p in pans if p.lre_pan_no]
    if rows and not valid_pans:
        raise LhApiError("공고 목록 응답에 lrePanNo 필드가 없습니다(스키마 변경 의심).")

    return valid_pans


def fetch_notices(
    page_no: int = 1,
    page_unit_cnt: int = 20,
    session: requests.Session | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> list[LhNotice]:
    """LH 공지사항 목록을 조회한다."""
    own_session = session is None
    sess = session or create_session()
    try:
        data = _post_json(
            sess,
            NOTICE_LIST_API_URL,
            {
                "pageNo": page_no,
                "pageUnitCnt": page_unit_cnt,
            },
            referer=NOTICE_LIST_VIEW_URL,
            sleep_fn=sleep_fn,
        )
    finally:
        if own_session:
            sess.close()

    rows = data["resultList"]
    notices = [LhNotice.from_api(row) for row in rows if isinstance(row, dict)]
    valid_notices = [n for n in notices if n.annc_fcts_sn]
    if rows and not valid_notices:
        raise LhApiError("공지 목록 응답에 anncFctsSn 필드가 없습니다(스키마 변경 의심).")

    return valid_notices
