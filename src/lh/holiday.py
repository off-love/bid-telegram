"""대한민국 영업일 및 공휴일(대체공휴일·임시공휴일 포함) 판정."""

from __future__ import annotations

import logging
from datetime import date, datetime
from pathlib import Path
from typing import Any

import holidays
import yaml

logger = logging.getLogger(__name__)

_ROOT_DIR = Path(__file__).parent.parent.parent
DEFAULT_EXTRA_HOLIDAYS_PATH = _ROOT_DIR / "config" / "holidays_extra.yaml"

_WEEKDAY_KO = ("월요일", "화요일", "수요일", "목요일", "금요일", "토요일", "일요일")


def _parse_ymd(date_str: str) -> date:
    return datetime.strptime(date_str.strip(), "%Y-%m-%d").date()


def load_extra_holidays(path: Path | None = None) -> dict[str, Any]:
    """수동 추가 공휴일 및 강제 발송일 YAML을 로드한다."""
    target = path or DEFAULT_EXTRA_HOLIDAYS_PATH
    if not target.exists():
        return {"holidays": {}, "force_send": []}

    try:
        with open(target, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
    except (yaml.YAMLError, OSError) as exc:
        logger.error("holidays_extra.yaml 로드 실패: %s", exc)
        return {"holidays": {}, "force_send": []}

    raw_holidays = data.get("holidays") or {}
    normalized_holidays: dict[str, str] = {}
    if isinstance(raw_holidays, dict):
        for k, v in raw_holidays.items():
            normalized_holidays[str(k).strip()] = str(v or "지정 공휴일").strip()
    elif isinstance(raw_holidays, list):
        for item in raw_holidays:
            normalized_holidays[str(item).strip()] = "지정 공휴일"

    raw_force = data.get("force_send") or []
    force_send = [str(x).strip() for x in raw_force if str(x).strip()]

    return {
        "holidays": normalized_holidays,
        "force_send": force_send,
    }


def save_extra_holidays(data: dict[str, Any], path: Path | None = None) -> None:
    """수동 공휴일 설정을 YAML로 저장한다."""
    target = path or DEFAULT_EXTRA_HOLIDAYS_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "holidays": dict(sorted((data.get("holidays") or {}).items())),
        "force_send": sorted({str(x).strip() for x in (data.get("force_send") or []) if str(x).strip()}),
    }
    with open(target, "w", encoding="utf-8") as f:
        yaml.safe_dump(payload, f, allow_unicode=True, sort_keys=False)


def add_extra_holiday(
    date_str: str,
    reason: str = "임시공휴일",
    path: Path | None = None,
) -> bool:
    """임시공휴일을 추가한다. 유효하지 않은 날짜면 ValueError를 발생시킨다."""
    parsed = _parse_ymd(date_str)
    ymd = parsed.isoformat()
    data = load_extra_holidays(path)
    if ymd in data["holidays"] and data["holidays"][ymd] == (reason.strip() or "임시공휴일"):
        return False
    data["holidays"][ymd] = reason.strip() or "임시공휴일"
    if ymd in data["force_send"]:
        data["force_send"].remove(ymd)
    save_extra_holidays(data, path)
    return True


def remove_extra_holiday(date_str: str, path: Path | None = None) -> bool:
    """수동 등록된 공휴일을 삭제한다."""
    parsed = _parse_ymd(date_str)
    ymd = parsed.isoformat()
    data = load_extra_holidays(path)
    if ymd not in data["holidays"]:
        return False
    del data["holidays"][ymd]
    save_extra_holidays(data, path)
    return True


def get_non_working_reason(
    target_date: date,
    extra_path: Path | None = None,
) -> str | None:
    """휴무일이면 사유 문자열을 반환하고, 영업일이면 None을 반환한다."""
    ymd = target_date.isoformat()
    extra = load_extra_holidays(extra_path)

    if ymd in set(extra["force_send"]):
        return None

    if ymd in extra["holidays"]:
        return extra["holidays"][ymd]

    if target_date.weekday() >= 5:
        return _WEEKDAY_KO[target_date.weekday()]

    kr_holidays = holidays.KR(years=[target_date.year], language="ko")
    if target_date in kr_holidays:
        return str(kr_holidays.get(target_date))

    return None


def is_business_day(target_date: date, extra_path: Path | None = None) -> bool:
    """평일(월~금)이면서 대한민국 공휴일이 아니면 True."""
    return get_non_working_reason(target_date, extra_path=extra_path) is None
