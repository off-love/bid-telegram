"""업무시간 및 방해금지(DND) 판정 유틸리티.

- 업무시간: 영업일(평일, 법정/임시 공휴일 제외)의 config/business_hours.yaml 지정 시간대 (기본 09:00~18:00 KST)
- 방해금지: 업무시간이 아닌 모든 시간(휴일 전체 + 평일 업무시간 외)
- 방해금지 중 감지된 신규 알림은 출처별 대기열(data/pending_g2b.json, data/pending_lh.json)에 저장했다가 업무시간에 발송한다.
- IGNORE_DND / IGNORE_QUIET_HOURS 환경변수로 수동 실행 시 우회할 수 있다.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path

import yaml

from src.lh.holiday import get_non_working_reason
from src.utils.time_utils import KST, now_kst

logger = logging.getLogger(__name__)

_ROOT_DIR = Path(__file__).parent.parent.parent
DEFAULT_BUSINESS_HOURS_PATH = _ROOT_DIR / "config" / "business_hours.yaml"

DEFAULT_START = time(9, 0)
DEFAULT_END = time(18, 0)
_TRUTHY = {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class BusinessHours:
    """업무시간 설정 (KST, start 포함 ~ end 미포함)."""

    start: time = DEFAULT_START
    end: time = DEFAULT_END

    @property
    def label(self) -> str:
        return f"{self.start.strftime('%H:%M')}~{self.end.strftime('%H:%M')}"


def _parse_hm(value: object, fallback: time) -> time:
    text = str(value or "").strip()
    try:
        hh, mm = text.split(":", 1)
        return time(int(hh), int(mm))
    except (ValueError, TypeError):
        if text:
            logger.warning("업무시간 형식 오류(%s) — 기본값 %s 사용", text, fallback.strftime("%H:%M"))
        return fallback


def load_business_hours(path: Path | None = None) -> BusinessHours:
    """업무시간 설정 파일을 로드한다. 없거나 잘못되면 기본값(09:00~18:00)."""
    target = path or DEFAULT_BUSINESS_HOURS_PATH
    data: dict = {}
    if target.exists():
        try:
            with open(target, "r", encoding="utf-8") as f:
                data = yaml.safe_load(f) or {}
        except (yaml.YAMLError, OSError) as exc:
            logger.error("business_hours.yaml 로드 실패: %s", exc)
            data = {}

    start = _parse_hm(data.get("start"), DEFAULT_START)
    end = _parse_hm(data.get("end"), DEFAULT_END)
    if end <= start:
        logger.warning("업무 종료(%s)가 시작(%s)보다 빠릅니다 — 기본값 사용", end, start)
        return BusinessHours()
    return BusinessHours(start=start, end=end)


def _to_kst(dt: datetime | None) -> datetime:
    current = dt or now_kst()
    if current.tzinfo is None:
        return current.replace(tzinfo=KST)
    return current.astimezone(KST)


def is_dnd_override() -> bool:
    """수동 실행 등에서 방해금지를 우회하도록 설정되었는지 반환한다."""
    for name in ("IGNORE_DND", "IGNORE_QUIET_HOURS"):
        if os.environ.get(name, "").strip().lower() in _TRUTHY:
            return True
    return False


def get_dnd_reason(
    dt: datetime | None = None,
    extra_holidays_path: Path | None = None,
    config_path: Path | None = None,
) -> str | None:
    """방해금지 사유를 반환한다. 업무시간이면 None."""
    current = _to_kst(dt)
    non_working = get_non_working_reason(current.date(), extra_path=extra_holidays_path)
    if non_working is not None:
        return f"휴무일({non_working})"

    hours = load_business_hours(config_path)
    if not (hours.start <= current.time() < hours.end):
        return f"업무시간 외(업무시간 {hours.label})"
    return None


def is_business_time(
    dt: datetime | None = None,
    extra_holidays_path: Path | None = None,
    config_path: Path | None = None,
) -> bool:
    return get_dnd_reason(dt, extra_holidays_path, config_path) is None


def get_active_dnd_reason(
    dt: datetime | None = None,
    extra_holidays_path: Path | None = None,
    config_path: Path | None = None,
    respect_override: bool = True,
) -> str | None:
    """우회 설정이 없고 방해금지 상태이면 사유 문자열을, 알림 가능 상태이면 None을 반환한다."""
    if respect_override and is_dnd_override():
        return None
    return get_dnd_reason(dt, extra_holidays_path, config_path)


def is_dnd_active(
    dt: datetime | None = None,
    extra_holidays_path: Path | None = None,
    config_path: Path | None = None,
    respect_override: bool = True,
) -> bool:
    """방해금지(알림 보류) 상태인지 반환한다. 우회 환경변수가 있으면 False."""
    return (
        get_active_dnd_reason(
            dt,
            extra_holidays_path=extra_holidays_path,
            config_path=config_path,
            respect_override=respect_override,
        )
        is not None
    )


def business_window_of(
    day: date,
    config_path: Path | None = None,
) -> tuple[datetime, datetime]:
    """해당 날짜의 업무 시작/종료 시각(KST)."""
    hours = load_business_hours(config_path)
    start = datetime.combine(day, hours.start, tzinfo=KST)
    end = datetime.combine(day, hours.end, tzinfo=KST)
    return start, end


def next_business_start(
    dt: datetime | None = None,
    extra_holidays_path: Path | None = None,
    config_path: Path | None = None,
    max_days: int = 30,
) -> datetime | None:
    """dt 이후(초과) 가장 가까운 업무 시작 시각. 이미 업무시간 중이면 다음 영업일 시작."""
    current = _to_kst(dt)
    for offset in range(max_days + 1):
        day = current.date() + timedelta(days=offset)
        if get_non_working_reason(day, extra_path=extra_holidays_path) is not None:
            continue
        start, _ = business_window_of(day, config_path)
        if start > current:
            return start
    return None
