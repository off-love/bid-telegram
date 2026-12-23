"""LH 지적확정측량 텔레그램 HTML 메시지 포매터."""

from __future__ import annotations

import html
import re
from datetime import date, datetime

from src.lh.models import (
    NOTICE_LIST_VIEW_URL,
    OPEN_STATUS_CODES,
    PAN_LIST_VIEW_URL,
    LhNotice,
    LhPan,
)
from src.utils.time_utils import now_kst

MAX_NOTICE_BODY_LEN = 600
_WEEKDAY_KO = ("월", "화", "수", "목", "금", "토", "일")


def escape_html(value: object) -> str:
    """텔레그램 HTML 이스케이프."""
    return html.escape(str(value or ""), quote=True)


def parse_lh_date(date_str: str) -> date | None:
    """YYYY-MM-DD 또는 YYYY.MM.DD 날짜 문자열을 date로 변환한다."""
    cleaned = (date_str or "").strip()
    if not cleaned:
        return None
    for fmt in ("%Y-%m-%d", "%Y.%m.%d"):
        try:
            return datetime.strptime(cleaned[:10], fmt).date()
        except ValueError:
            continue
    return None


def calc_lh_d_day(close_dt_str: str, today: date | None = None) -> tuple[str, int | None]:
    """마감일 D-day 문자열과 남은 일수를 반환한다."""
    close_date = parse_lh_date(close_dt_str)
    if close_date is None:
        return "", None
    ref = today or now_kst().date()
    delta = (close_date - ref).days
    if delta < 0:
        return "마감", delta
    if delta == 0:
        return "D-0(오늘)", 0
    return f"D-{delta}", delta


def _short_date(date_str: str) -> str:
    parsed = parse_lh_date(date_str)
    if parsed is None:
        return escape_html(date_str or "-")
    return parsed.strftime("%m/%d")


def _truncate_body(body: str, limit: int = MAX_NOTICE_BODY_LEN) -> str:
    normalized = (body or "").replace("\r\n", "\n").replace("\r", "\n")
    normalized = re.sub(r"\n{3,}", "\n\n", normalized).strip()
    if len(normalized) <= limit:
        return normalized
    return normalized[:limit].rstrip() + "\n…(전문은 링크 참조)"


def _notice_icon(title: str) -> str:
    compact = title.replace(" ", "")
    if "선정결과" in compact:
        return "🏆"
    if "변경" in compact or "수정" in compact:
        return "📢"
    return "📌"


def format_lh_pan(pan: LhPan, today: date | None = None) -> str:
    """신규 LH 공고 메시지."""
    d_day_label, _ = calc_lh_d_day(pan.pan_ed_dt, today=today)
    d_day_suffix = f" ({d_day_label})" if d_day_label else ""

    org_parts = [p for p in (pan.ara_hdq_nm, pan.dep_nm) if p]
    org_line = " · ".join(escape_html(p) for p in org_parts) or "-"
    if pan.rpsb_empnm:
        org_line += f" (담당 {escape_html(pan.rpsb_empnm)})"

    lines = [
        "🏛️ <b>[LH 지적확정측량] 신규 공고</b>",
        f"📌 <b>{escape_html(pan.pan_nm)}</b>",
        f"🔢 공고번호: <code>{escape_html(pan.lre_pan_no)}</code>",
        f"🏢 {org_line}",
        f"📅 공고: {escape_html(pan.pan_st_dt or '-')} → 마감: {escape_html(pan.pan_ed_dt or '-')}{d_day_suffix}",
        f"🚦 상태: <b>{escape_html(pan.status_nm or '-')}</b>",
        f"🔗 <a href='{PAN_LIST_VIEW_URL}'>공고목록 바로가기</a>",
        "━" * 20,
    ]
    return "\n".join(lines)


def format_lh_notice(notice: LhNotice) -> str:
    """신규 LH 공지사항 메시지."""
    icon = _notice_icon(notice.annc_fcts_tl)
    lines = [
        f"{icon} <b>[LH 공지] {escape_html(notice.annc_fcts_tl)}</b>",
        f"📅 등록일: {escape_html(notice.annc_upd_dttm or '-')}",
    ]

    body = _truncate_body(notice.annc_fcts_cts)
    if body:
        lines.append("────────")
        lines.append(escape_html(body))

    lines.extend([
        f"🔗 <a href='{notice.detail_url}'>공지 원문 보기</a>",
        "━" * 20,
    ])
    return "\n".join(lines)


def format_lh_status_change(
    pan: LhPan,
    old_status_nm: str,
    today: date | None = None,
) -> str:
    """기존 LH 공고 진행상태 변경 메시지."""
    d_day_label, _ = calc_lh_d_day(pan.pan_ed_dt, today=today)
    d_day_suffix = f" ({d_day_label})" if d_day_label and pan.status_cd in OPEN_STATUS_CODES else ""

    lines = [
        f"🔄 <b>[LH 상태변경]</b> {escape_html(pan.pan_nm)}",
        f"🔢 <code>{escape_html(pan.lre_pan_no)}</code> | "
        f"{escape_html(old_status_nm)} → <b>{escape_html(pan.status_nm)}</b>{d_day_suffix}",
    ]
    if pan.ara_hdq_nm:
        lines.append(f"🏢 {escape_html(pan.ara_hdq_nm)}")
    lines.append(f"🔗 <a href='{PAN_LIST_VIEW_URL}'>공고목록 바로가기</a>")
    return "\n".join(lines)


def format_lh_overflow_summary(
    new_pan_count: int,
    status_change_count: int,
    new_notice_count: int,
) -> str:
    """폭주 방지 가드 발동 시 요약 메시지."""
    return "\n".join([
        "🏛️ <b>[LH 지적확정측량] 대량 변동 요약</b>",
        f"• 신규 공고: <b>{new_pan_count}건</b>",
        f"• 상태 변경: <b>{status_change_count}건</b>",
        f"• 신규 공지: <b>{new_notice_count}건</b>",
        "변동 건수가 많아 개별 알림 대신 요약으로 안내합니다.",
        f"🔗 <a href='{PAN_LIST_VIEW_URL}'>공고목록</a> | <a href='{NOTICE_LIST_VIEW_URL}'>공지사항</a>",
    ])


NEW_BADGE = "🔴 <b>[NEW]</b> "


def _highlight_new(text_html: str, is_new: bool) -> str:
    """신규 게시물은 [NEW] 배지 + 굵게 + 밑줄로 강조한다."""
    if not is_new:
        return text_html
    return f"{NEW_BADGE}<b><u>{text_html}</u></b>"


def format_lh_briefing(
    pans: list[LhPan],
    notices: list[LhNotice],
    slot_label: str,
    now_dt: datetime,
    new_pan_keys: set[str] | None = None,
    new_notice_keys: set[str] | None = None,
    is_delayed: bool = False,
    weekly_stats: dict[str, int] | None = None,
    is_preview: bool = False,
    limit: int = 3,
) -> str:
    """정기 브리핑 및 /lh 즉시 조회 메시지 (공고 3건 + 공지 3건)."""
    new_pan_keys = new_pan_keys or set()
    new_notice_keys = new_notice_keys or set()
    today = now_dt.date()
    weekday = _WEEKDAY_KO[today.weekday()]
    date_label = f"{now_dt.strftime('%m/%d')} {weekday} {now_dt.strftime('%H:%M')}"

    if is_preview:
        header = f"🔍 <b>[미리보기] LH 지적확정측량 {escape_html(slot_label)}</b> ({date_label})"
    else:
        icon = "☀️" if now_dt.hour < 13 else "🌆"
        delay_tag = " (지연 발송)" if is_delayed else ""
        header = f"{icon} <b>LH 지적확정측량 {escape_html(slot_label)}</b> ({date_label}){delay_tag}"

    lines = [header]

    # 접수 중인 마감 임박 공고 리마인더 (D-0, D-1)
    urgent_pans: list[tuple[LhPan, str]] = []
    for pan in pans:
        if pan.status_cd in OPEN_STATUS_CODES:
            d_label, delta = calc_lh_d_day(pan.pan_ed_dt, today=today)
            if delta is not None and delta in (0, 1):
                urgent_pans.append((pan, d_label))

    if urgent_pans:
        lines.append("")
        lines.append("⏰ <b>마감 임박 접수 공고</b>")
        for pan, d_label in urgent_pans:
            lines.append(
                f"  • <b>{escape_html(d_label)}</b> {escape_html(pan.pan_nm)} ({escape_html(pan.status_nm)})"
            )

    lines.append("")
    lines.append(f"📋 <b>최근 공고 (최신 {limit}건)</b>")
    top_pans = pans[:limit]
    if not top_pans:
        lines.append("  • 조회된 공고가 없습니다.")
    else:
        for idx, pan in enumerate(top_pans, start=1):
            is_new = pan.lre_pan_no in new_pan_keys
            title = _highlight_new(escape_html(pan.pan_nm), is_new)
            d_label, delta = calc_lh_d_day(pan.pan_ed_dt, today=today)
            d_part = f" ({d_label})" if d_label and delta is not None and delta >= 0 and pan.status_cd in OPEN_STATUS_CODES else ""
            lines.append(
                f"{idx}. {title} | "
                f"<b>{escape_html(pan.status_nm)}</b> | ~{_short_date(pan.pan_ed_dt)}{d_part}"
            )

    lines.append("")
    lines.append(f"📢 <b>최근 공지 (최신 {limit}건)</b>")
    top_notices = notices[:limit]
    if not top_notices:
        lines.append("  • 조회된 공지사항이 없습니다.")
    else:
        for idx, notice in enumerate(top_notices, start=1):
            is_new = notice.annc_fcts_sn in new_notice_keys
            link = f"<a href='{notice.detail_url}'>{escape_html(notice.annc_fcts_tl)}</a>"
            lines.append(
                f"{idx}. {_highlight_new(link, is_new)} "
                f"({_short_date(notice.annc_upd_dttm)})"
            )

    if not new_pan_keys and not new_notice_keys and (top_pans or top_notices):
        lines.append("")
        lines.append("ℹ️ 직전 브리핑 이후 신규 게시물 변동 없음")

    if weekly_stats is not None:
        lines.append("")
        lines.append(
            f"📊 <b>이번 주 요약</b>: 신규 공고 {weekly_stats.get('new_pans', 0)}건 · "
            f"공지 {weekly_stats.get('new_notices', 0)}건 · 상태변경 {weekly_stats.get('status_changes', 0)}건"
        )

    lines.append("")
    lines.append(f"🔗 <a href='{PAN_LIST_VIEW_URL}'>공고목록</a> | <a href='{NOTICE_LIST_VIEW_URL}'>공지사항</a>")
    return "\n".join(lines)
