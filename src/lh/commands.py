"""LH 지적확정측량 텔레그램 봇 명령어 처리기.

update_handler.py에서 위임받아 실행되며, 외부 API를 호출하지 않고
lh_state.json 스냅샷과 lh_prefs.json / holidays_extra.yaml 만 참조합니다.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Callable

from src.lh.formatter import (
    calc_lh_d_day,
    escape_html,
    format_lh_briefing,
    _truncate_body,
)
from src.lh.holiday import (
    add_extra_holiday,
    is_business_day,
    load_extra_holidays,
    remove_extra_holiday,
)
from src.lh.models import (
    NOTICE_LIST_VIEW_URL,
    OPEN_STATUS_CODES,
    PAN_LIST_VIEW_URL,
)
from src.lh.state import (
    get_lh_recipients,
    get_new_keys_since_last_briefing,
    get_snapshot_items,
    load_lh_state,
    set_lh_pref,
)
from src.storage.pending_queue import pending_items
from src.utils.business_hours import get_dnd_reason, load_business_hours
from src.utils.time_utils import KST, now_kst

LH_USER_COMMANDS: frozenset[str] = frozenset({
    "/lh",
    "/lh_open",
    "/lh_notice",
    "/lh_result",
    "/lh_on",
    "/lh_off",
    "/briefing_on",
    "/briefing_off",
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
    slot_label = "최근 현황" if not is_preview else ("아침 브리핑" if now_dt.hour < 13 else "오후 브리핑")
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


def _cmd_lh_open(state: dict, now_dt: datetime) -> str:
    pans, _, captured_at = get_snapshot_items(state)
    if not pans:
        return "ℹ️ 아직 수집된 LH 공고 데이터가 없습니다."

    open_pans = [p for p in pans if p.status_cd in OPEN_STATUS_CODES]
    if not open_pans:
        latest = pans[0]
        return "\n".join([
            "📋 <b>[LH] 현재 접수 중인 공고가 없습니다.</b>",
            f"가장 최근 공고: {escape_html(latest.pan_nm)} (<b>{escape_html(latest.status_nm)}</b>)",
            f"🕒 기준 시각: {_format_snapshot_time(captured_at)}",
            f"🔗 <a href='{PAN_LIST_VIEW_URL}'>공고목록 바로가기</a>",
        ])

    today = now_dt.date()
    lines = [f"📋 <b>[LH] 접수대기·접수중 공고 ({len(open_pans)}건)</b>"]
    for idx, pan in enumerate(open_pans, start=1):
        d_label, _ = calc_lh_d_day(pan.pan_ed_dt, today=today)
        d_part = f" ({d_label})" if d_label else ""
        lines.append(
            f"\n{idx}. <b>{escape_html(pan.pan_nm)}</b>\n"
            f"   🔢 <code>{escape_html(pan.lre_pan_no)}</code> | "
            f"{escape_html(pan.status_nm)} | 마감 {escape_html(pan.pan_ed_dt or '-')}{d_part}"
        )
    lines.append(f"\n🕒 기준 시각: {_format_snapshot_time(captured_at)}")
    lines.append(f"🔗 <a href='{PAN_LIST_VIEW_URL}'>공고목록 바로가기</a>")
    return "\n".join(lines)


def _cmd_lh_notice(state: dict, argument: str) -> str:
    _, notices, captured_at = get_snapshot_items(state)
    if not notices:
        return "ℹ️ 아직 수집된 LH 공지사항이 없습니다."

    limit = 5
    if argument:
        try:
            parsed = int(argument.split()[0])
            limit = max(1, min(parsed, 10))
        except ValueError:
            return "사용법: /lh_notice [건수(1~10)]"

    target = notices[:limit]
    lines = [f"📢 <b>[LH] 최근 공지사항 ({len(target)}건)</b>"]
    for idx, notice in enumerate(target, start=1):
        lines.append(
            f"{idx}. <a href='{notice.detail_url}'>{escape_html(notice.annc_fcts_tl)}</a> "
            f"({escape_html(notice.annc_upd_dttm or '-')})"
        )
    lines.append(f"\n🕒 기준 시각: {_format_snapshot_time(captured_at)}")
    lines.append(f"🔗 <a href='{NOTICE_LIST_VIEW_URL}'>공지사항 전체보기</a>")
    return "\n".join(lines)


def _cmd_lh_result(state: dict, argument: str) -> str:
    _, notices, captured_at = get_snapshot_items(state)
    if not notices:
        return "ℹ️ 아직 수집된 LH 공지사항이 없습니다."

    query = argument.strip()
    if query:
        q_lower = query.lower()
        matched = [
            n for n in notices
            if q_lower in n.annc_fcts_tl.lower() or q_lower in n.annc_fcts_cts.lower()
        ]
        header = f"🔎 <b>[LH] '{escape_html(query)}' 공지 검색 결과</b>"
    else:
        matched = [
            n for n in notices
            if "선정결과" in n.annc_fcts_tl.replace(" ", "")
        ]
        header = "🏆 <b>[LH] 최근 선정 결과 공지</b>"

    if not matched:
        return (
            f"{header}\n"
            "일치하는 공지가 최근 20건 내에 없습니다.\n"
            f"🔗 <a href='{NOTICE_LIST_VIEW_URL}'>공지사항 전체보기</a>"
        )

    lines = [header]
    for notice in matched[:3]:
        body = _truncate_body(notice.annc_fcts_cts, limit=350)
        lines.append("")
        lines.append(
            f"• <b><a href='{notice.detail_url}'>{escape_html(notice.annc_fcts_tl)}</a></b> "
            f"({escape_html(notice.annc_upd_dttm or '-')})"
        )
        if body:
            lines.append(escape_html(body))

    lines.append(f"\n🕒 기준 시각: {_format_snapshot_time(captured_at)}")
    return "\n".join(lines)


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

    if normalized == "/lh_open":
        state = load_lh_state(state_path)
        send_reply(chat_id, _cmd_lh_open(state, current))
        return True

    if normalized == "/lh_notice":
        state = load_lh_state(state_path)
        send_reply(chat_id, _cmd_lh_notice(state, argument))
        return True

    if normalized == "/lh_result":
        state = load_lh_state(state_path)
        send_reply(chat_id, _cmd_lh_result(state, argument))
        return True

    if normalized == "/lh_on":
        changed = set_lh_pref(chat_id, "realtime", True, path=prefs_path)
        msg = "✅ LH 실시간 공고·공지 알림을 켰습니다." if changed else "이미 LH 실시간 알림을 받고 있습니다."
        send_reply(chat_id, msg)
        return True

    if normalized == "/lh_off":
        changed = set_lh_pref(chat_id, "realtime", False, path=prefs_path)
        msg = "🔕 LH 실시간 알림을 껐습니다. (나라장터 알림과 정기 브리핑은 유지됩니다)" if changed else "이미 LH 실시간 알림이 꺼져 있습니다."
        send_reply(chat_id, msg)
        return True

    if normalized == "/briefing_on":
        changed = set_lh_pref(chat_id, "briefing", True, path=prefs_path)
        msg = "✅ 평일(09:00 / 17:30) LH 정기 브리핑을 켰습니다." if changed else "이미 LH 정기 브리핑을 받고 있습니다."
        send_reply(chat_id, msg)
        return True

    if normalized == "/briefing_off":
        changed = set_lh_pref(chat_id, "briefing", False, path=prefs_path)
        msg = "🔕 LH 정기 브리핑을 껐습니다. (/lh 로 언제든 조회할 수 있습니다)" if changed else "이미 LH 정기 브리핑이 꺼져 있습니다."
        send_reply(chat_id, msg)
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
