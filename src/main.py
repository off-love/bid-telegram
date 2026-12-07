"""
나라장터 입찰 알림 서비스 — 메인 실행 스크립트

GitHub Actions에서 주기적으로 실행되어:
1. 프로필 설정을 로드
2. 프로필별 사전규격/입찰공고를 API에서 조회
3. 키워드/조건 필터링
4. 중복 확인 (state.json)
5. 신규 공고를 텔레그램으로 발송
6. 상태 저장
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
import logging
import os
from pathlib import Path
import sys
import time

from src.api.prebid_client import fetch_prebid_notices
from src.api.bid_client import fetch_bid_notices
from src.core.filter import filter_notices
from src.core.formatter import format_prebid_notice, format_bid_notice, format_summary
from src.core.models import PreBidNotice, BidNotice
from src.storage.profile_manager import load_profiles
from src.storage.state_manager import (
    load_state,
    save_state,
    is_notified,
    mark_notified,
    get_last_check,
    update_last_check,
    update_last_check_for,
    cleanup_old_records,
)
from src.storage.pending_queue import deliver_pending, enqueue
from src.storage.subscriber_manager import load_subscribers, remove_subscriber
from src.telegram_bot import send_message, broadcast_message
from src.utils.business_hours import get_active_dnd_reason
from src.utils.time_utils import (
    format_api_dt,
    get_incremental_query_range,
    now_kst,
)

# 로깅 설정
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("main")

QUERY_OVERLAP_MINUTES = 30


@dataclass
class ProfileProcessResult:
    """프로필 처리 결과"""

    prebid_count: int = 0
    bid_count: int = 0
    had_failures: bool = False
    bid_failed: bool = False
    prebid_failed: bool = False


def _optimize_search_keywords(keywords: list[str]) -> list[str]:
    """포함 관계에 있는 상위 키워드를 제거해 API 호출 수를 줄입니다."""
    cleaned: list[str] = []
    seen: set[str] = set()
    for kw in keywords:
        text = str(kw).strip()
        if not text:
            continue
        key = text.lower()
        if key not in seen:
            seen.add(key)
            cleaned.append(text)

    optimized: list[str] = []
    for kw in cleaned:
        kw_lower = kw.lower()
        if any(other.lower() != kw_lower and other.lower() in kw_lower for other in cleaned):
            continue
        optimized.append(kw)
    return optimized


def _dedupe_notices(notices):
    """unique_key 기준으로 조회 결과 중복을 제거합니다."""
    seen = set()
    unique = []
    for notice in notices:
        if notice.unique_key in seen:
            continue
        seen.add(notice.unique_key)
        unique.append(notice)
    return unique


def _collect_subscribers() -> set[str]:
    """기존 prebid 구독자 파일을 통합 알림 수신자 목록으로 사용합니다."""
    subscribers = load_subscribers(mode="prebid")
    default_chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if default_chat_id:
        subscribers.add(default_chat_id)
    return subscribers


def _send_to_subscribers(message: str, subscribers: set[str]) -> tuple[bool, bool]:
    """알림을 전송하고 (최소 1건 성공 여부, 치명적 실패 여부)를 반환합니다."""
    if not subscribers:
        return False, False

    if len(subscribers) == 1:
        success = send_message(message, chat_id=next(iter(subscribers)), mode="prebid")
        return success, not success

    result = broadcast_message(message, subscribers, mode="prebid")
    default_chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    for blocked_id in result.blocked_ids:
        subscribers.discard(blocked_id)
        if blocked_id != default_chat_id:
            remove_subscriber(blocked_id, mode="prebid")

    hard_fail = bool(result.error_ids or result.rate_limited_count) or result.success_count == 0
    return result.success_count > 0, hard_fail


def should_run_prebid() -> bool:
    """스케줄별 사전규격 실행 여부를 반환합니다."""
    value = os.environ.get("RUN_PREBID", "1").strip().lower()
    return value not in {"0", "false", "no", "off"}


def _get_lookback_hours() -> int:
    """선택적 LOOKBACK_HOURS 환경변수를 양의 정수로 파싱합니다."""
    raw = os.environ.get("LOOKBACK_HOURS", "").strip()
    if not raw:
        return 0
    try:
        return max(int(raw), 0)
    except ValueError:
        logger.warning("유효하지 않은 LOOKBACK_HOURS 값 무시: %s", raw)
        return 0


def _apply_lookback_floor(begin_dt: str, lookback_hours: int) -> str:
    """LOOKBACK_HOURS가 지정되면 조회 시작 시각을 최소 해당 시간만큼 소급합니다."""
    if lookback_hours <= 0:
        return begin_dt
    floor_dt = format_api_dt(now_kst() - timedelta(hours=lookback_hours))
    return min(begin_dt, floor_dt) if begin_dt else floor_dt


def process_profile(
    profile,
    settings,
    state,
    query_begin: str,
    query_end: str,
    run_prebid: bool = True,
    prebid_query_begin: str | None = None,
    prebid_query_end: str | None = None,
    defer_reason: str | None = None,
    queue_path: Path | None = None,
) -> ProfileProcessResult:
    """단일 프로필에 대해 사전규격 + 입찰공고를 조회하고 알림을 발송합니다.

    defer_reason이 지정되면(방해금지 시간대) 발송 대신 대기열에 저장합니다.
    """
    result = ProfileProcessResult()

    logger.info("=" * 50)
    logger.info("프로필 처리: %s (업종: %s)",
                profile.name,
                ", ".join(bt.display_name for bt in profile.bid_types))
    logger.info("=" * 50)

    all_prebid_notices = []
    all_bid_notices = []
    or_keywords = profile.keywords.include_or
    pb_begin = prebid_query_begin or query_begin
    pb_end = prebid_query_end or query_end

    # 키워드가 없으면 전체 조회, 포함 관계 키워드는 최소 검색어로 축약
    keywords_to_search = _optimize_search_keywords(or_keywords) if or_keywords else [""]

    for bid_type in profile.bid_types:
        for keyword in keywords_to_search:
            # ── 사전규격 조회 ──
            if run_prebid:
                try:
                    prebid_notices = fetch_prebid_notices(
                        bid_type=bid_type,
                        keyword=keyword,
                        buffer_hours=settings.query_buffer_hours,
                        max_results=settings.max_results_per_page,
                        inqry_bgn_dt=pb_begin,
                        inqry_end_dt=pb_end,
                    )
                    all_prebid_notices.extend(prebid_notices)
                except Exception as e:
                    logger.error("사전규격 조회 실패 (%s/%s): %s", bid_type.display_name, keyword, e)
                    result.prebid_failed = True
                    result.had_failures = True

            # ── 입찰공고 조회 ──
            try:
                bid_notices = fetch_bid_notices(
                    bid_type=bid_type,
                    keyword=keyword,
                    buffer_hours=settings.query_buffer_hours,
                    max_results=settings.max_results_per_page,
                    inqry_bgn_dt=query_begin,
                    inqry_end_dt=query_end,
                )
                all_bid_notices.extend(bid_notices)
            except Exception as e:
                logger.error("입찰공고 조회 실패 (%s/%s): %s", bid_type.display_name, keyword, e)
                result.bid_failed = True
                result.had_failures = True

    # 중복 제거 (같은 공고번호가 여러 키워드에 의해 조회될 수 있음)
    unique_prebid = _dedupe_notices(all_prebid_notices)
    unique_bid = _dedupe_notices(all_bid_notices)

    logger.info("조회 결과: 사전규격 %d건, 입찰공고 %d건 (중복 제거 후)",
                len(unique_prebid), len(unique_bid))

    # ── 프로필 조건 필터링 ──
    filtered_prebid = filter_notices(unique_prebid, profile)
    filtered_bid = filter_notices(unique_bid, profile)

    logger.info("필터링 결과: 사전규격 %d건, 입찰공고 %d건",
                len(filtered_prebid), len(filtered_bid))

    # ── 중복 확인 (이미 알림 보낸 공고 제외) ──
    new_prebid = []
    for notice in filtered_prebid:
        if not is_notified(state, notice.unique_key, "prebid"):
            new_prebid.append(notice)

    new_bid = []
    for notice in filtered_bid:
        if not is_notified(state, notice.unique_key, "bid"):
            new_bid.append(notice)

    logger.info("신규 공고: 사전규격 %d건, 입찰공고 %d건", len(new_prebid), len(new_bid))

    if defer_reason:
        for notice in new_prebid:
            msg = format_prebid_notice(notice, profile.name, getattr(notice, "matched_keyword", ""))
            enqueue("g2b", f"prebid:{notice.unique_key}", msg, reason=defer_reason, path=queue_path)
            mark_notified(state, notice.unique_key, profile.name, "prebid")
            result.prebid_count += 1
        for notice in new_bid:
            msg = format_bid_notice(notice, profile.name, getattr(notice, "matched_keyword", ""))
            enqueue("g2b", f"bid:{notice.unique_key}", msg, reason=defer_reason, path=queue_path)
            mark_notified(state, notice.unique_key, profile.name, "bid")
            result.bid_count += 1
        if new_prebid or new_bid:
            logger.info(
                "방해금지(%s): 사전규격 %d건, 입찰공고 %d건을 대기열에 저장했습니다.",
                defer_reason,
                len(new_prebid),
                len(new_bid),
            )
        return result

    subscribers = _collect_subscribers()

    if not subscribers:
        logger.warning("구독자가 없습니다. 알림을 건너뜁니다.")
        if new_prebid:
            result.prebid_failed = True
            result.had_failures = True
        if new_bid:
            result.bid_failed = True
            result.had_failures = True
        return result

    # 사전규격 알림 발송
    for idx, notice in enumerate(new_prebid):
        matched_kw = getattr(notice, "matched_keyword", "")
        msg = format_prebid_notice(notice, profile.name, matched_kw)
        success, partial_failure = _send_to_subscribers(msg, subscribers)

        if success:
            mark_notified(state, notice.unique_key, profile.name, "prebid")
            result.prebid_count += 1
        if partial_failure:
            result.prebid_failed = True
            result.had_failures = True
        if idx < len(new_prebid) - 1:
            time.sleep(0.2)

    # 입찰공고 알림 발송
    for idx, notice in enumerate(new_bid):
        matched_kw = getattr(notice, "matched_keyword", "")
        msg = format_bid_notice(notice, profile.name, matched_kw)
        success, partial_failure = _send_to_subscribers(msg, subscribers)

        if success:
            mark_notified(state, notice.unique_key, profile.name, "bid")
            result.bid_count += 1
        if partial_failure:
            result.bid_failed = True
            result.had_failures = True
        if idx < len(new_bid) - 1:
            time.sleep(0.2)

    # ── 결과 요약 발송 (신규 공고가 있을 때만) ──
    if result.prebid_count > 0 or result.bid_count > 0:
        check_time = now_kst().strftime("%m/%d %H:%M")
        summary = format_summary(profile.name, result.prebid_count, result.bid_count, check_time)
        summary_ok, summary_failure = _send_to_subscribers(summary, subscribers)
        if not summary_ok or summary_failure:
            logger.warning("체크 결과 요약 메시지 발송 실패")
            if result.prebid_count > 0:
                result.prebid_failed = True
            if result.bid_count > 0:
                result.bid_failed = True
            result.had_failures = True
    else:
        logger.info("신규 공고 없음 — 알림을 건너뜁니다.")

    return result


def main():
    """메인 실행 함수"""
    logger.info("=" * 60)
    logger.info("나라장터 입찰 알림 서비스 시작")
    logger.info("=" * 60)

    # 필수 환경변수 확인
    required_vars = ["TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"]
    missing = [v for v in required_vars if not os.environ.get(v)]
    if missing:
        logger.error("필수 환경변수 누락: %s", ", ".join(missing))
        sys.exit(1)

    # API 키 확인
    has_prebid_key = bool(os.environ.get("G2B_PREBID_API_KEY") or os.environ.get("G2B_API_KEY"))
    has_bid_key = bool(
        os.environ.get("G2B_API_KEY")
        or os.environ.get("G2B_BID_API_KEY")
        or os.environ.get("G2B_PREBID_API_KEY")
    )

    if not has_prebid_key and not has_bid_key:
        logger.error("G2B_PREBID_API_KEY, G2B_API_KEY 또는 G2B_BID_API_KEY가 설정되지 않았습니다.")
        sys.exit(1)

    logger.info("API 키 상태: 사전규격=%s, 입찰공고=%s",
                "✅" if has_prebid_key else "❌",
                "✅" if has_bid_key else "❌")

    defer_reason = get_active_dnd_reason()
    if defer_reason:
        logger.info("방해금지 모드(%s): 신규 공고는 대기열에 저장 후 업무시간에 발송합니다.", defer_reason)

    # 프로필 로드
    try:
        profiles, settings = load_profiles()
    except Exception as e:
        logger.error("프로필 로드 실패: %s", e)
        sys.exit(1)

    if not profiles:
        logger.warning("활성 프로필이 없습니다.")
        return

    logger.info("활성 프로필 %d개 로드", len(profiles))
    run_prebid = should_run_prebid()
    if not run_prebid:
        logger.info("사전규격은 이번 실행에서 건너뜁니다. RUN_PREBID=0")

    had_failures = False

    # 업무시간이면 방해금지 중 쌓인 대기 알림부터 발송
    if not defer_reason:
        subscribers = _collect_subscribers()
        sent, pending_failed = deliver_pending(
            "g2b", lambda message: _send_to_subscribers(message, subscribers)
        )
        if sent:
            logger.info("방해금지 대기 알림 %d건 발송", sent)
        if pending_failed:
            logger.warning("일부 대기 알림 발송 실패 — 다음 실행에서 재시도합니다.")
            had_failures = True

    # 상태 로드
    state = load_state()

    # 오래된 기록 정리
    cleanup_old_records(state)

    run_started_iso = now_kst().isoformat()
    lookback_hours = _get_lookback_hours()
    bid_begin, bid_end = get_incremental_query_range(
        get_last_check(state, "bid"),
        buffer_hours=settings.query_buffer_hours,
        overlap_minutes=QUERY_OVERLAP_MINUTES,
    )
    prebid_begin, prebid_end = get_incremental_query_range(
        get_last_check(state, "prebid"),
        buffer_hours=settings.query_buffer_hours,
        overlap_minutes=QUERY_OVERLAP_MINUTES,
    )
    bid_begin = _apply_lookback_floor(bid_begin, lookback_hours)
    prebid_begin = _apply_lookback_floor(prebid_begin, lookback_hours)
    logger.info("입찰공고 조회 범위: %s ~ %s", bid_begin, bid_end)
    if run_prebid:
        logger.info("사전규격 조회 범위: %s ~ %s", prebid_begin, prebid_end)

    # 프로필별 처리
    total_prebid = 0
    total_bid = 0
    bid_failed = False
    prebid_failed = False

    for profile in profiles:
        try:
            profile_result = process_profile(
                profile,
                settings,
                state,
                bid_begin,
                bid_end,
                run_prebid=run_prebid,
                prebid_query_begin=prebid_begin,
                prebid_query_end=prebid_end,
                defer_reason=defer_reason,
            )
            total_prebid += profile_result.prebid_count
            total_bid += profile_result.bid_count
            if profile_result.bid_failed or (profile_result.had_failures and not profile_result.prebid_failed):
                bid_failed = True
            if profile_result.prebid_failed or (profile_result.had_failures and not profile_result.bid_failed):
                prebid_failed = True
            had_failures = had_failures or profile_result.had_failures
        except Exception as e:
            logger.error("프로필 '%s' 처리 중 오류: %s", profile.name, e, exc_info=True)
            bid_failed = True
            prebid_failed = True
            had_failures = True

    bid_ok = not bid_failed
    prebid_ok = run_prebid and not prebid_failed

    if bid_ok and prebid_ok:
        update_last_check(state)
    elif bid_ok:
        update_last_check_for(state, "bid", timestamp=run_started_iso)
        if run_prebid:
            logger.warning("사전규격 실패가 있어 last_check_prebid를 갱신하지 않습니다.")
    elif prebid_ok:
        update_last_check_for(state, "prebid", timestamp=run_started_iso)
        logger.warning("입찰공고 실패가 있어 last_check_bid를 갱신하지 않습니다.")
    else:
        logger.warning("실패가 있어 체크포인트를 갱신하지 않습니다. 다음 실행에서 재시도합니다.")
    save_state(state)

    logger.info("=" * 60)
    logger.info(
        "실행 완료: 사전규격 %d건, 입찰공고 %d건 %s",
        total_prebid,
        total_bid,
        "대기열 저장" if defer_reason else "알림 발송",
    )
    logger.info("=" * 60)

    if had_failures:
        sys.exit(1)


if __name__ == "__main__":
    main()
