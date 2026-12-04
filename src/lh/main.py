"""LH 지적확정측량 시스템 알림 메인 실행 스크립트.

사용법:
    python -m src.lh.main --mode check
    python -m src.lh.main --mode briefing [--slot AM|PM|auto] [--no-wait]
    python -m src.lh.main --mode check --dry-run
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable

from src.lh.client import LhApiError, create_session, fetch_notices, fetch_pans
from src.lh.formatter import (
    format_lh_briefing,
    format_lh_notice,
    format_lh_overflow_summary,
    format_lh_pan,
    format_lh_status_change,
)
from src.lh.holiday import get_non_working_reason
from src.lh.models import LhNotice, LhPan
from src.lh.state import (
    apply_silent_status_updates,
    bootstrap_state,
    cleanup_old_briefings,
    detect_changes,
    get_lh_recipients,
    get_new_keys_since_last_briefing,
    get_weekly_stats,
    load_lh_state,
    mark_notice_seen,
    mark_pan_seen,
    save_lh_state,
    update_snapshot,
)
from src.telegram_bot import broadcast_message, send_message
from src.utils.time_utils import (
    KST,
    is_quiet_hours,
    is_quiet_hours_disabled,
    now_kst,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("lh.main")

OVERFLOW_ALERT_LIMIT = 10
CONSECUTIVE_FAILURE_THRESHOLD = 6
MAX_BRIEFING_WAIT_SECONDS = 35 * 60
BRIEFING_DELAY_MINUTES = 40

BRIEFING_SLOTS: dict[str, tuple[int, int, str]] = {
    "AM": (9, 0, "아침 브리핑"),
    "PM": (17, 55, "오후 브리핑"),
}

BRIEFING_WINDOWS: dict[str, tuple[tuple[int, int], tuple[int, int]]] = {
    "AM": ((8, 20), (12, 59)),
    "PM": ((17, 15), (21, 59)),
}

BRIEFING_CATCHUP_WINDOWS: dict[str, tuple[tuple[int, int], tuple[int, int]]] = {
    "AM": ((9, 0), (12, 59)),
    "PM": ((17, 55), (21, 59)),
}


def _in_hm_window(hm: tuple[int, int], window: tuple[tuple[int, int], tuple[int, int]]) -> bool:
    return window[0] <= hm <= window[1]


def _is_within_briefing_window(slot: str, dt: datetime) -> bool:
    """해당 브리핑 슬롯의 허용 발송 시간 창(KST) 내인지 반환한다."""
    window = BRIEFING_WINDOWS.get(slot)
    if window is None:
        return True
    return _in_hm_window((dt.hour, dt.minute), window)


@dataclass
class CheckResult:
    """LH 수시 체크 결과."""

    pans: list[LhPan]
    notices: list[LhNotice]
    new_pan_count: int = 0
    status_change_count: int = 0
    new_notice_count: int = 0
    bootstrapped: bool = False
    had_delivery_failures: bool = False


def _send_to_recipients(message: str, recipients: set[str]) -> tuple[bool, bool]:
    """수신자 목록에 메시지를 전송하고 (최소 1건 성공 여부, 심각한 전송 실패 여부)를 반환."""
    if not recipients:
        return False, False

    if len(recipients) == 1:
        ok = send_message(message, chat_id=next(iter(recipients)), mode="prebid")
        return ok, not ok

    result = broadcast_message(message, recipients, mode="prebid")
    hard_fail = bool(result.error_ids or result.rate_limited_count) or result.success_count == 0
    return result.success_count > 0, hard_fail


def _notify_super_admin(message: str) -> bool:
    target = os.environ.get("SUPER_ADMIN_CHAT_ID", "").strip() or os.environ.get(
        "TELEGRAM_CHAT_ID", ""
    ).strip()
    if not target:
        logger.warning("관리자 알림 대상 CHAT_ID가 없어 생략합니다.")
        return False
    return send_message(message, chat_id=target, mode="prebid")


def _handle_fetch_failure(
    state: dict,
    exc: Exception,
    dry_run: bool,
    state_path: Path | None,
) -> None:
    failures = int(state.get("consecutive_failures", 0)) + 1
    state["consecutive_failures"] = failures
    logger.error("LH 데이터 조회 실패 (연속 %d회): %s", failures, exc)

    if (
        not dry_run
        and failures >= CONSECUTIVE_FAILURE_THRESHOLD
        and not state.get("failure_alert_sent")
    ):
        alert_msg = (
            "⚠️ <b>[LH 알림 장애 경고]</b>\n"
            f"LH 지적확정측량 시스템 조회가 연속 <b>{failures}회</b> 실패했습니다.\n"
            f"사유: <code>{str(exc)[:300]}</code>"
        )
        if _notify_super_admin(alert_msg):
            state["failure_alert_sent"] = True

    if not dry_run:
        save_lh_state(state, state_path)


def _handle_recovery(state: dict, dry_run: bool) -> None:
    prev_failures = int(state.get("consecutive_failures", 0))
    was_alerted = bool(state.get("failure_alert_sent"))
    state["consecutive_failures"] = 0
    state["failure_alert_sent"] = False

    if not dry_run and was_alerted:
        msg = (
            "✅ <b>[LH 알림 복구]</b>\n"
            f"LH 지적확정측량 시스템 조회가 정상화되었습니다. (이전 연속 실패: {prev_failures}회)"
        )
        _notify_super_admin(msg)


def run_check(
    state: dict,
    now_dt: datetime | None = None,
    dry_run: bool = False,
    state_path: Path | None = None,
    prefs_path: Path | None = None,
    respect_quiet_hours: bool = False,
) -> CheckResult:
    """LH 공고·공지사항을 수집해 신규 및 상태변경을 감지하고 알림을 발송한다."""
    current = now_dt or now_kst()
    if (
        respect_quiet_hours
        and not dry_run
        and not is_quiet_hours_disabled()
        and is_quiet_hours(current)
    ):
        logger.info("방해금지 시간대(22:00~08:00 KST)이므로 LH 수시 알림을 보류합니다.")
        return CheckResult(pans=[], notices=[])

    now_iso_str = current.isoformat()

    session = create_session()
    try:
        pans = fetch_pans(page_no=1, page_unit_cnt=20, session=session)
        notices = fetch_notices(page_no=1, page_unit_cnt=20, session=session)
    finally:
        session.close()

    logger.info("LH 조회 완료: 공고 %d건, 공지 %d건", len(pans), len(notices))
    _handle_recovery(state, dry_run=dry_run)

    # 최초 실행 시 기존 게시물을 조용히 등록만 함
    if not state.get("bootstrapped"):
        bootstrap_state(state, pans, notices, now_iso_str)
        logger.info(
            "초기 부트스트랩 완료: 공고 %d건, 공지 %d건 기록 (초기 알림 생략)",
            len(pans),
            len(notices),
        )
        if not dry_run:
            save_lh_state(state, state_path)
        return CheckResult(pans=pans, notices=notices, bootstrapped=True)

    new_pans, status_changes, new_notices = detect_changes(state, pans, notices)
    apply_silent_status_updates(state, pans, now_iso_str)

    total_events = len(new_pans) + len(status_changes) + len(new_notices)
    logger.info(
        "변경 감지: 신규 공고 %d건, 상태변경 %d건, 신규 공지 %d건",
        len(new_pans),
        len(status_changes),
        len(new_notices),
    )

    result = CheckResult(pans=pans, notices=notices)
    today = current.date()

    if total_events > 0:
        recipients = set() if dry_run else get_lh_recipients("realtime", prefs_path=prefs_path)
        if not dry_run and not recipients:
            logger.warning("LH 실시간 알림 수신자가 없어 상태 기록을 보류합니다.")
            state["last_success"] = now_iso_str
            update_snapshot(state, pans, notices, now_iso_str)
            save_lh_state(state, state_path)
            return result

        if total_events > OVERFLOW_ALERT_LIMIT:
            summary_msg = format_lh_overflow_summary(
                len(new_pans), len(status_changes), len(new_notices)
            )
            if dry_run:
                logger.info("[DRY-RUN] 폭주 가드 요약 메시지:\n%s", summary_msg)
                delivered = True
            else:
                delivered, hard_fail = _send_to_recipients(summary_msg, recipients)
                result.had_delivery_failures = result.had_delivery_failures or hard_fail

            if delivered:
                for pan in new_pans:
                    mark_pan_seen(state, pan, now_iso_str)
                    result.new_pan_count += 1
                for pan, _, _ in status_changes:
                    mark_pan_seen(state, pan, now_iso_str)
                    result.status_change_count += 1
                for notice in new_notices:
                    mark_notice_seen(state, notice, now_iso_str)
                    result.new_notice_count += 1
        else:
            for pan in new_pans:
                msg = format_lh_pan(pan, today=today)
                if dry_run:
                    logger.info("[DRY-RUN] 신규 공고:\n%s", msg)
                    ok = True
                else:
                    ok, hard_fail = _send_to_recipients(msg, recipients)
                    result.had_delivery_failures = result.had_delivery_failures or hard_fail
                if ok:
                    mark_pan_seen(state, pan, now_iso_str)
                    result.new_pan_count += 1

            for pan, _, old_nm in status_changes:
                msg = format_lh_status_change(pan, old_nm, today=today)
                if dry_run:
                    logger.info("[DRY-RUN] 상태변경:\n%s", msg)
                    ok = True
                else:
                    ok, hard_fail = _send_to_recipients(msg, recipients)
                    result.had_delivery_failures = result.had_delivery_failures or hard_fail
                if ok:
                    mark_pan_seen(state, pan, now_iso_str)
                    result.status_change_count += 1

            for notice in new_notices:
                msg = format_lh_notice(notice)
                if dry_run:
                    logger.info("[DRY-RUN] 신규 공지:\n%s", msg)
                    ok = True
                else:
                    ok, hard_fail = _send_to_recipients(msg, recipients)
                    result.had_delivery_failures = result.had_delivery_failures or hard_fail
                if ok:
                    mark_notice_seen(state, notice, now_iso_str)
                    result.new_notice_count += 1

    state["last_success"] = now_iso_str
    update_snapshot(state, pans, notices, now_iso_str)
    if not dry_run:
        save_lh_state(state, state_path)

    return result


def resolve_briefing_slot(slot_arg: str, now_dt: datetime) -> str:
    """auto 또는 명시된 슬롯 인자로 AM/PM을 결정한다."""
    normalized = slot_arg.strip().upper()
    if normalized in BRIEFING_SLOTS:
        return normalized
    return "AM" if now_dt.hour < 13 else "PM"


def _deliver_briefing(
    state: dict,
    pans: list[LhPan],
    notices: list[LhNotice],
    slot: str,
    current: datetime,
    dry_run: bool = False,
    state_path: Path | None = None,
    prefs_path: Path | None = None,
    is_delayed: bool = False,
) -> bool:
    """정기 브리핑 메시지를 생성·발송하고 슬롯 발송 이력을 기록한다."""
    _, _, slot_label = BRIEFING_SLOTS[slot]
    slot_key = f"{current.date().isoformat()}_{slot}"
    new_pan_keys, new_notice_keys = get_new_keys_since_last_briefing(state)
    weekly_stats = (
        get_weekly_stats(state, current)
        if current.weekday() == 4 and slot == "PM"
        else None
    )

    msg = format_lh_briefing(
        pans=pans,
        notices=notices,
        slot_label=slot_label,
        now_dt=current,
        new_pan_keys=new_pan_keys,
        new_notice_keys=new_notice_keys,
        is_delayed=is_delayed,
        weekly_stats=weekly_stats,
        limit=3,
    )

    if dry_run:
        logger.info("[DRY-RUN] 정기 브리핑(%s):\n%s", slot_key, msg)
        return True

    recipients = get_lh_recipients("briefing", prefs_path=prefs_path)
    if not recipients:
        logger.warning("정기 브리핑 수신자가 없어 발송을 건너뜁니다.")
        return False

    delivered, hard_fail = _send_to_recipients(msg, recipients)
    if not delivered:
        logger.error("정기 브리핑 발송에 실패했습니다 (%s).", slot_key)
        raise RuntimeError(f"정기 브리핑 발송 실패: {slot_key}")

    sent_at = current.isoformat()
    state.setdefault("briefings_sent", {})[slot_key] = sent_at
    state["last_briefing_at"] = sent_at
    save_lh_state(state, state_path)

    if hard_fail:
        logger.error("일부 수신자에게 정기 브리핑 발송 실패 (%s).", slot_key)
        raise RuntimeError(f"정기 브리핑 발송 실패: {slot_key}")

    logger.info("정기 브리핑 발송 완료: %s (수신 %d명)", slot_key, len(recipients))
    return True


def maybe_send_due_briefing(
    state: dict,
    check_res: CheckResult,
    now_dt: datetime | None = None,
    dry_run: bool = False,
    state_path: Path | None = None,
    prefs_path: Path | None = None,
    extra_holidays_path: Path | None = None,
    force_send: bool = False,
) -> bool:
    """수시 체크 시 허용 창 내 미발송 정기 브리핑이 있으면 보완 발송한다."""
    if dry_run or check_res.bootstrapped:
        return False

    current = now_dt or now_kst()
    if not force_send and not is_quiet_hours_disabled() and is_quiet_hours(current):
        return False
    if get_non_working_reason(current.date(), extra_path=extra_holidays_path) is not None:
        return False

    hm = (current.hour, current.minute)
    due_slot = next(
        (slot for slot, window in BRIEFING_CATCHUP_WINDOWS.items() if _in_hm_window(hm, window)),
        None,
    )
    if due_slot is None:
        return False

    slot_key = f"{current.date().isoformat()}_{due_slot}"
    if slot_key in state.get("briefings_sent", {}):
        return False

    hour, minute, _ = BRIEFING_SLOTS[due_slot]
    target_dt = current.replace(hour=hour, minute=minute, second=0, microsecond=0)
    is_delayed = (current - target_dt) > timedelta(minutes=BRIEFING_DELAY_MINUTES)
    logger.info("미발송 LH 정기 브리핑 보완 발송 시도: %s", slot_key)
    return _deliver_briefing(
        state=state,
        pans=check_res.pans,
        notices=check_res.notices,
        slot=due_slot,
        current=current,
        dry_run=dry_run,
        state_path=state_path,
        prefs_path=prefs_path,
        is_delayed=is_delayed,
    )


def run_briefing(
    slot_arg: str = "auto",
    no_wait: bool = False,
    dry_run: bool = False,
    now_fn: Callable[[], datetime] = now_kst,
    sleep_fn: Callable[[float], None] = time.sleep,
    state_path: Path | None = None,
    prefs_path: Path | None = None,
    extra_holidays_path: Path | None = None,
) -> bool:
    """평일(공휴일 제외) 09:00 / 17:55 정기 브리핑을 발송한다.

    Returns:
        브리핑을 실제로 발송했으면 True, 휴일·중복 등으로 건너뛰었으면 False.
    """
    current = now_fn()
    non_working = get_non_working_reason(current.date(), extra_path=extra_holidays_path)
    if non_working is not None:
        logger.info("영업일이 아니므로 브리핑을 건너뜁니다 (%s: %s)", current.date(), non_working)
        return False

    slot = resolve_briefing_slot(slot_arg, current)
    hour, minute, _ = BRIEFING_SLOTS[slot]
    slot_key = f"{current.date().isoformat()}_{slot}"

    if not no_wait:
        if not is_quiet_hours_disabled() and is_quiet_hours(current):
            logger.info("방해금지 시간대(22:00~08:00 KST)이므로 브리핑(%s)을 건너뜁니다.", slot_key)
            return False
        if not _is_within_briefing_window(slot, current):
            logger.info(
                "브리핑 허용 시간 창 밖(%s, 현재 %s)이므로 지연/조기 실행을 건너뜁니다.",
                slot,
                current.strftime("%H:%M"),
            )
            return False

    state = load_lh_state(state_path)
    cleanup_old_briefings(state, now_dt=current)

    if slot_key in state.get("briefings_sent", {}):
        logger.info("이미 발송 완료된 브리핑 슬롯입니다: %s", slot_key)
        return False

    target_dt = current.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if not no_wait and current < target_dt:
        wait_sec = (target_dt - current).total_seconds()
        if wait_sec <= MAX_BRIEFING_WAIT_SECONDS:
            logger.info("브리핑 목표 시각(%s)까지 %.0f초 대기합니다.", target_dt.strftime("%H:%M"), wait_sec)
            sleep_fn(wait_sec)
            current = now_fn()
            if not is_quiet_hours_disabled() and is_quiet_hours(current):
                logger.info("대기 후 방해금지 시간대로 진입하여 브리핑(%s)을 건너뜁니다.", slot_key)
                return False
        else:
            logger.info(
                "목표 시각까지 %.0f초(> %d초) 남아 조기 발송을 건너뜁니다.",
                wait_sec,
                MAX_BRIEFING_WAIT_SECONDS,
            )
            return False

    is_delayed = (current - target_dt) > timedelta(minutes=BRIEFING_DELAY_MINUTES)

    # 브리핑 직전 최신 데이터 수집 (신규 건은 실시간 알림과 함께 브리핑 🆕 표시에 반영)
    try:
        check_res = run_check(
            state,
            now_dt=current,
            dry_run=dry_run,
            state_path=state_path,
            prefs_path=prefs_path,
        )
    except LhApiError as exc:
        _handle_fetch_failure(state, exc, dry_run=dry_run, state_path=state_path)
        raise

    return _deliver_briefing(
        state=state,
        pans=check_res.pans,
        notices=check_res.notices,
        slot=slot,
        current=current,
        dry_run=dry_run,
        state_path=state_path,
        prefs_path=prefs_path,
        is_delayed=is_delayed,
    )


def _validate_env(dry_run: bool) -> None:
    if dry_run:
        return
    if not os.environ.get("TELEGRAM_BOT_TOKEN"):
        logger.error("TELEGRAM_BOT_TOKEN 환경변수가 설정되지 않았습니다.")
        sys.exit(1)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="LH 지적확정측량 알림 서비스")
    parser.add_argument("--mode", choices=("check", "briefing"), default="check")
    parser.add_argument("--slot", choices=("auto", "AM", "PM"), default="auto")
    parser.add_argument("--no-wait", action="store_true", help="브리핑 목표 시각 대기를 건너뜁니다.")
    parser.add_argument("--dry-run", action="store_true", help="텔레그램 발송 및 상태 저장 없이 출력만 수행합니다.")
    parser.add_argument("--force-send", action="store_true", help="방해금지 시간대에도 즉시 발송합니다.")
    parser.add_argument(
        "--with-briefing-catchup",
        action="store_true",
        help="수시 체크 시 허용 창 내 미발송 정기 브리핑이 있으면 보완 발송합니다.",
    )
    args = parser.parse_args(argv)

    _validate_env(args.dry_run)

    if args.mode == "check":
        state = load_lh_state()
        cleanup_old_briefings(state)
        try:
            res = run_check(
                state,
                dry_run=args.dry_run,
                respect_quiet_hours=not args.force_send,
            )
            if args.with_briefing_catchup:
                maybe_send_due_briefing(
                    state,
                    res,
                    dry_run=args.dry_run,
                    force_send=args.force_send,
                )
        except LhApiError as exc:
            _handle_fetch_failure(state, exc, dry_run=args.dry_run, state_path=None)
            sys.exit(1)
        except Exception as exc:
            logger.error("LH 보완 브리핑 실행 실패: %s", exc, exc_info=True)
            sys.exit(1)
        if res.had_delivery_failures:
            logger.error("일부 LH 알림 발송에 실패했습니다.")
            sys.exit(1)
    else:
        try:
            run_briefing(
                slot_arg=args.slot,
                no_wait=args.no_wait,
                dry_run=args.dry_run,
            )
        except Exception as exc:
            logger.error("LH 정기 브리핑 실행 실패: %s", exc, exc_info=True)
            sys.exit(1)


if __name__ == "__main__":
    main()
