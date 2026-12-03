"""
시간 관련 유틸리티

KST(한국 표준시) 기준 변환, 포맷팅, D-day 계산 등
"""

from datetime import datetime, timedelta, timezone
import os

# 한국 표준시 (UTC+9)
KST = timezone(timedelta(hours=9))
DEFAULT_QUIET_START_HOUR = 22
DEFAULT_QUIET_END_HOUR = 8


def now_kst() -> datetime:
    """현재 KST 시각"""
    return datetime.now(KST)


def is_quiet_hours(
    dt: datetime | None = None,
    start_hour: int = DEFAULT_QUIET_START_HOUR,
    end_hour: int = DEFAULT_QUIET_END_HOUR,
) -> bool:
    """방해금지 시간대(기본 KST 22:00 ~ 08:00) 여부를 반환합니다."""
    current = dt or now_kst()
    if current.tzinfo is None:
        current = current.replace(tzinfo=KST)
    else:
        current = current.astimezone(KST)

    if start_hour == end_hour:
        return False

    hour = current.hour
    if start_hour > end_hour:
        return hour >= start_hour or hour < end_hour
    return start_hour <= hour < end_hour


def is_quiet_hours_disabled() -> bool:
    """환경변수 IGNORE_QUIET_HOURS 설정 시 방해금지 시간대를 우회합니다."""
    value = os.environ.get("IGNORE_QUIET_HOURS", "").strip().lower()
    return value in {"1", "true", "yes", "on"}


def format_api_dt(dt: datetime) -> str:
    """API 요청 파라미터 형식: yyyyMMddHHmm"""
    return dt.strftime("%Y%m%d%H%M")


def parse_api_dt(dt_str: str) -> datetime | None:
    """API 응답의 날짜 문자열을 datetime 으로 파싱"""
    if not dt_str or not dt_str.strip():
        return None

    dt_str = dt_str.strip()

    formats = [
        "%Y/%m/%d %H:%M:%S",
        "%Y-%m-%d %H:%M:%S",
        "%Y/%m/%d %H:%M",
        "%Y-%m-%d %H:%M",
        "%Y%m%d%H%M%S",
        "%Y%m%d%H%M",
        "%Y%m%d",
    ]

    for fmt in formats:
        try:
            dt = datetime.strptime(dt_str, fmt)
            return dt.replace(tzinfo=KST)
        except ValueError:
            continue

    return None


def get_query_range(buffer_hours: int = 1) -> tuple[str, str]:
    """조회 시간 범위를 반환 (시작일시, 종료일시)"""
    now = now_kst()
    begin = now - timedelta(hours=buffer_hours)
    return format_api_dt(begin), format_api_dt(now)


def get_incremental_query_range(
    last_check_iso: str = "",
    buffer_hours: int = 1,
    overlap_minutes: int = 15,
    max_lookback_days: int = 30,
) -> tuple[str, str]:
    """마지막 성공 체크 시각 기준 조회 범위를 반환합니다."""
    now = now_kst()
    fallback_begin = now - timedelta(hours=buffer_hours)

    if not last_check_iso:
        return format_api_dt(fallback_begin), format_api_dt(now)

    try:
        last_check = datetime.fromisoformat(last_check_iso)
    except (TypeError, ValueError):
        return format_api_dt(fallback_begin), format_api_dt(now)

    if last_check.tzinfo is None:
        last_check = last_check.replace(tzinfo=KST)
    else:
        last_check = last_check.astimezone(KST)

    begin = last_check - timedelta(minutes=max(overlap_minutes, 0))
    earliest_begin = now - timedelta(days=max(max_lookback_days, 1))
    if begin < earliest_begin:
        begin = earliest_begin
    if begin > now:
        begin = fallback_begin

    return format_api_dt(begin), format_api_dt(now)


def split_query_range(
    bgn_dt: str,
    end_dt: str,
    max_days: int = 5,
) -> list[tuple[str, str]]:
    """긴 조회 기간을 API 허용 범위 내(max_days)의 연속 구간으로 분할합니다."""
    start = parse_api_dt(bgn_dt)
    end = parse_api_dt(end_dt)
    if not start or not end or end <= start or max_days <= 0:
        return [(bgn_dt, end_dt)]

    window = timedelta(days=max_days)
    if (end - start) <= window:
        return [(bgn_dt, end_dt)]

    chunks: list[tuple[str, str]] = []
    chunk_start = start
    while chunk_start < end:
        chunk_end = min(chunk_start + window, end)
        chunks.append((format_api_dt(chunk_start), format_api_dt(chunk_end)))
        chunk_start = chunk_end

    return chunks


def calc_d_day(close_dt_str: str) -> str:
    """마감일까지 남은 일수 계산"""
    close_dt = parse_api_dt(close_dt_str)
    if not close_dt:
        return ""

    now = now_kst()
    delta = (close_dt.date() - now.date()).days

    if delta < 0:
        return "마감"
    elif delta == 0:
        return "D-0(오늘)"
    else:
        return f"D-{delta}"


def format_display_dt(dt_str: str) -> str:
    """날짜를 사람이 읽기 쉬운 형식으로 변환"""
    dt = parse_api_dt(dt_str)
    if not dt:
        return dt_str if dt_str else "-"
    return dt.strftime("%Y-%m-%d %H:%M")


def now_iso() -> str:
    """현재 KST 시각의 ISO 형식 문자열"""
    return now_kst().isoformat()
