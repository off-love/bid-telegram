"""LH 지적확정측량 텔레그램 봇 명령어 처리기.

update_handler.py에서 위임받아 실행되며, 외부 API를 호출하지 않고
lh_state.json 스냅샷과 lh_prefs.json / holidays_extra.yaml 만 참조합니다.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Callable

from src.lh.formatter import (
    escape_html,
    format_lh_briefing,
)
from src.lh.holiday import (
    add_extra_holiday,
    is_business_day,
    load_extra_holidays,
    remove_extra_holiday,
)
from src.lh.models import (
    PAN_LIST_VIEW_URL,
)
from src.lh.state import (
    get_lh_recipients,
    get_new_keys_since_last_briefing,
    get_snapshot_items,
    load_lh_state,
)
from src.storage.pending_queue import pending_items
from src.utils.business_hours import get_dnd_reason, load_business_hours
from src.utils.time_utils import KST, now_kst

LH_USER_COMMANDS: frozenset[str] = frozenset({
    "/lh",
})

LH_ADMIN_COMMANDS: frozenset[str] = frozenset({
    "/lh_status",
    "/lh_preview",
    "/holiday",
})

ALL_LH_COMMANDS: frozenset[str] = LH_USER_COMMANDS | LH_ADMIN_COMMANDS


def is_lh_command(cmd: str) -> bool:
    """LH 관련 명령어인지 여부를 반환한다."""
    return cmd.lower() in ALL_LH_COMMANDS


def _format_snapshot_time(captured_at: str) -> str:
    if not captured_at:
        return "-"
    try:
        dt = datetime.fromisoformat(captured_at)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=KST)
        return dt.astimezone(KST).strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return captured_at


def _cmd_lh_recent(state: dict, now_dt: datetime, is_preview: bool = False) -> str:
    pans, notices, captured_at = get_snapshot_items(state)
    if not pans and not notices:
        return (
            "ℹ️ 아직 수집된 LH 지적확정측량 데이터가 없습니다.\n"
            f"🔗 <a href='{PAN_LIST_VIEW_URL}'>공고목록 바로가기</a>"
        )

    new_pans, new_notices = get_new_keys_since_last_briefing(state)
    slot_label = "최근 현황" if not is_preview else "브리핑"
    body = format_lh_briefing(
        pans=pans,
        notices=notices,
        slot_label=slot_label,
        now_dt=now_dt,
        new_pan_keys=new_pans,
        new_notice_keys=new_notices,
        is_preview=is_preview,
        limit=3,
    )
    return f"{body}\n🕒 기준 시각: {_format_snapshot_time(captured_at)}"


def _cmd_lh_status(
    state: dict,
    now_dt: datetime,
    prefs_path: Path | None = None,
    extra_holidays_path: Path | None = None,
) -> str:
    realtime_cnt = len(get_lh_recipients("realtime", prefs_path=prefs_path))
    briefing_cnt = len(get_lh_recipients("briefing", prefs_path=prefs_path))
    today_biz = "영업일" if is_business_day(now_dt.date(), extra_path=extra_holidays_path) else "휴무일"
    biz_hours = load_business_hours()
    dnd_reason = get_dnd_reason(now_dt, extra_holidays_path=extra_holidays_path)
    dnd_status = f"방해금지 ({dnd_reason})" if dnd_reason else f"업무시간 ({biz_hours.label})"
    lh_pending = len(pending_items("lh"))

    return "\n".join([
        "🏛️ <b>LH 지적확정측량 수집 상태</b>",
        f"부트스트랩: <b>{'완료' if state.get('bootstrapped') else '대기'}</b>",
        f"마지막 성공: <code>{escape_html(_format_snapshot_time(state.get('last_success', '')))}</code>",
        f"연속 실패: <b>{int(state.get('consecutive_failures', 0))}회</b>",
        f"추적 중: 공고 <b>{len(state.get('pans', {}))}건</b> / 공지 <b>{len(state.get('notices', {}))}건</b>",
        f"수신 대상: 실시간 <b>{realtime_cnt}명</b> / 브리핑 <b>{briefing_cnt}명</b>",
        f"마지막 브리핑: <code>{escape_html(_format_snapshot_time(state.get('last_briefing_at', '')))}</code>",
        f"오늘({now_dt.strftime('%Y-%m-%d')}): <b>{today_biz}</b> · {escape_html(dnd_status)}",
        f"대기 알림: <b>{lh_pending}건</b>",
    ])


def _cmd_holiday(argument: str, extra_holidays_path: Path | None = None) -> str:
    parts = argument.strip().split(maxsplit=2)
    if not parts or parts[0].lower() == "list":
        data = load_extra_holidays(extra_holidays_path)
        holidays_map = data.get("holidays") or {}
        force_list = data.get("force_send") or []
        lines = ["📅 <b>수동 공휴일 설정</b>"]
        if holidays_map:
            for d_str, reason in sorted(holidays_map.items()):
                lines.append(f"  • <code>{escape_html(d_str)}</code>: {escape_html(reason)}")
        else:
            lines.append("  • 추가된 임시공휴일 없음")
        if force_list:
            lines.append("강제 발송일: " + ", ".join(f"<code>{escape_html(d)}</code>" for d in force_list))
        lines.append("\n사용법: <code>/holiday add YYYY-MM-DD [사유]</code> / <code>/holiday del YYYY-MM-DD</code>")
        return "\n".join(lines)

    action = parts[0].lower()
    if action == "add" and len(parts) >= 2:
        date_str = parts[1]
        reason = parts[2] if len(parts) >= 3 else "임시공휴일"
        try:
            added = add_extra_holiday(date_str, reason=reason, path=extra_holidays_path)
        except ValueError:
            return "날짜 형식이 올바르지 않습니다. (예: /holiday add 2027-06-03 임시공휴일)"
        if added:
            return f"✅ 공휴일 추가 완료: <code>{escape_html(date_str)}</code> ({escape_html(reason)})"
        return f"이미 동일하게 등록된 날짜입니다: <code>{escape_html(date_str)}</code>"

    if action in {"del", "delete", "rm", "remove"} and len(parts) >= 2:
        date_str = parts[1]
        try:
            removed = remove_extra_holiday(date_str, path=extra_holidays_path)
        except ValueError:
            return "날짜 형식이 올바르지 않습니다. (예: /holiday del 2027-06-03)"
        if removed:
            return f"✅ 공휴일 삭제 완료: <code>{escape_html(date_str)}</code>"
        return f"수동 목록에 없는 날짜입니다: <code>{escape_html(date_str)}</code>"

    return "사용법:\n/holiday list\n/holiday add YYYY-MM-DD [사유]\n/holiday del YYYY-MM-DD"


def format_lh_report_lines(state_path: Path | None = None) -> list[str]:
    """기존 /report 출력 하단에 붙일 LH 요약 줄."""
    state = load_lh_state(state_path)
    lh_pending = len(pending_items("lh"))
    return [
        "",
        "<b>LH 지적확정측량</b>",
        f"마지막 성공: <code>{escape_html(_format_snapshot_time(state.get('last_success', '')))}</code>",
        f"추적 중: 공고 <b>{len(state.get('pans', {}))}건</b> / 공지 <b>{len(state.get('notices', {}))}건</b>"
        f" (연속실패 {int(state.get('consecutive_failures', 0))}회, 대기 {lh_pending}건)",
    ]


def handle_lh_command(
    chat_id: str,
    cmd: str,
    argument: str,
    send_reply: Callable[[str, str], bool],
    admin_checker: Callable[[str], bool],
    state_path: Path | None = None,
    prefs_path: Path | None = None,
    extra_holidays_path: Path | None = None,
    now_dt: datetime | None = None,
) -> bool:
    """LH 명령어를 처리하고 텔레그램 응답을 전송한다."""
    normalized = cmd.lower()
    current = now_dt or now_kst()

    if normalized in LH_ADMIN_COMMANDS and not admin_checker(chat_id):
        send_reply(chat_id, "⛔ 관리자 전용 명령어입니다.")
        return True

    if normalized == "/lh":
        state = load_lh_state(state_path)
        send_reply(chat_id, _cmd_lh_recent(state, current, is_preview=False))
        return True

    if normalized == "/lh_status":
        state = load_lh_state(state_path)
        send_reply(chat_id, _cmd_lh_status(state, current, prefs_path, extra_holidays_path))
        return True

    if normalized == "/lh_preview":
        state = load_lh_state(state_path)
        send_reply(chat_id, _cmd_lh_recent(state, current, is_preview=True))
        return True

    if normalized == "/holiday":
        send_reply(chat_id, _cmd_holiday(argument, extra_holidays_path=extra_holidays_path))
        return True

    return False
