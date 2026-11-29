"""LH 알림 상태(data/lh_state.json) 및 수신 설정(data/lh_prefs.json) 관리."""

from __future__ import annotations

import json
import logging
import os
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from src.lh.models import NOTIFY_STATUS_CODES, PAN_STATUS_NAMES, LhNotice, LhPan
from src.storage.subscriber_manager import load_subscribers
from src.utils.time_utils import KST, now_kst

logger = logging.getLogger(__name__)

_ROOT_DIR = Path(__file__).parent.parent.parent
DEFAULT_LH_STATE_PATH = _ROOT_DIR / "data" / "lh_state.json"
DEFAULT_LH_PREFS_PATH = _ROOT_DIR / "data" / "lh_prefs.json"

BRIEFING_RETENTION_DAYS = 30
SNAPSHOT_LIMIT = 20


def _empty_state() -> dict[str, Any]:
    return {
        "schema_version": 1,
        "bootstrapped": False,
        "bootstrapped_at": "",
        "last_success": "",
        "consecutive_failures": 0,
        "failure_alert_sent": False,
        "pans": {},
        "notices": {},
        "snapshot": {
            "captured_at": "",
            "pans": [],
            "notices": [],
        },
        "briefings_sent": {},
        "last_briefing_at": "",
    }


def _empty_prefs() -> dict[str, list[str]]:
    return {
        "disabled_realtime": [],
        "disabled_briefing": [],
    }


def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp_name, path)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def load_lh_state(path: Path | None = None) -> dict[str, Any]:
    """LH 상태 파일을 로드한다. 없으면 초기 구조를 반환한다."""
    target = path or DEFAULT_LH_STATE_PATH
    if not target.exists():
        return _empty_state()

    with open(target, "r", encoding="utf-8") as f:
        state = json.load(f)

    defaults = _empty_state()
    for key, default_val in defaults.items():
        if key not in state or state[key] is None:
            state[key] = default_val
    if not isinstance(state["snapshot"], dict):
        state["snapshot"] = defaults["snapshot"]
    state["snapshot"].setdefault("captured_at", "")
    state["snapshot"].setdefault("pans", [])
    state["snapshot"].setdefault("notices", [])
    return state


def save_lh_state(state: dict[str, Any], path: Path | None = None) -> None:
    """LH 상태 파일을 원자적으로 저장한다."""
    target = path or DEFAULT_LH_STATE_PATH
    _atomic_write_json(target, state)


def load_lh_prefs(path: Path | None = None) -> dict[str, list[str]]:
    """개인별 LH 알림 수신 설정을 로드한다."""
    target = path or DEFAULT_LH_PREFS_PATH
    if not target.exists():
        return _empty_prefs()

    try:
        with open(target, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (json.JSONDecodeError, OSError) as exc:
        logger.error("LH 수신 설정 로드 실패: %s", exc)
        return _empty_prefs()

    return {
        "disabled_realtime": [str(x) for x in data.get("disabled_realtime", [])],
        "disabled_briefing": [str(x) for x in data.get("disabled_briefing", [])],
    }


def save_lh_prefs(prefs: dict[str, list[str]], path: Path | None = None) -> None:
    """개인별 LH 알림 수신 설정을 저장한다."""
    target = path or DEFAULT_LH_PREFS_PATH
    normalized = {
        "disabled_realtime": sorted({str(x) for x in prefs.get("disabled_realtime", [])}),
        "disabled_briefing": sorted({str(x) for x in prefs.get("disabled_briefing", [])}),
    }
    _atomic_write_json(target, normalized)


def set_lh_pref(
    chat_id: str,
    kind: str,
    enabled: bool,
    path: Path | None = None,
) -> bool:
    """특정 사용자의 LH 실시간/브리핑 알림 수신 여부를 변경한다.

    Returns:
        설정이 실제로 변경되었으면 True, 이미 해당 상태였으면 False.
    """
    if kind not in {"realtime", "briefing"}:
        raise ValueError(f"지원하지 않는 설정 종류: {kind}")

    key = "disabled_realtime" if kind == "realtime" else "disabled_briefing"
    cid = str(chat_id).strip()
    prefs = load_lh_prefs(path)
    disabled = set(prefs[key])

    if enabled:
        if cid not in disabled:
            return False
        disabled.discard(cid)
    else:
        if cid in disabled:
            return False
        disabled.add(cid)

    prefs[key] = sorted(disabled)
    save_lh_prefs(prefs, path)
    return True


def is_lh_pref_enabled(
    chat_id: str,
    kind: str,
    path: Path | None = None,
) -> bool:
    """특정 사용자의 LH 알림 수신 활성화 여부를 반환한다."""
    key = "disabled_realtime" if kind == "realtime" else "disabled_briefing"
    prefs = load_lh_prefs(path)
    return str(chat_id).strip() not in set(prefs[key])


def get_lh_recipients(
    kind: str = "realtime",
    prefs_path: Path | None = None,
) -> set[str]:
    """기존 구독자 전체(opt-out 제외)를 반환한다."""
    subscribers = set(load_subscribers(mode="prebid"))
    default_chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if default_chat_id:
        subscribers.add(default_chat_id)

    key = "disabled_realtime" if kind == "realtime" else "disabled_briefing"
    prefs = load_lh_prefs(prefs_path)
    disabled = set(prefs.get(key, []))
    return subscribers - disabled


def mark_pan_seen(
    state: dict[str, Any],
    pan: LhPan,
    now_iso_str: str,
    from_bootstrap: bool = False,
) -> None:
    """공고 상태를 기록한다."""
    pans_map = state.setdefault("pans", {})
    existing = pans_map.get(pan.lre_pan_no)
    if existing is None:
        record: dict[str, Any] = {
            "name": pan.pan_nm,
            "status": pan.status_cd,
            "status_nm": pan.status_nm,
            "st_dt": pan.pan_st_dt,
            "ed_dt": pan.pan_ed_dt,
            "hdq": pan.ara_hdq_nm,
            "first_seen": now_iso_str,
            "status_changed_at": now_iso_str,
        }
        if from_bootstrap:
            record["from_bootstrap"] = True
        pans_map[pan.lre_pan_no] = record
    else:
        existing["name"] = pan.pan_nm or existing.get("name", "")
        existing["st_dt"] = pan.pan_st_dt or existing.get("st_dt", "")
        existing["ed_dt"] = pan.pan_ed_dt or existing.get("ed_dt", "")
        existing["hdq"] = pan.ara_hdq_nm or existing.get("hdq", "")
        if existing.get("status") != pan.status_cd:
            existing["status"] = pan.status_cd
            existing["status_nm"] = pan.status_nm
            existing["status_changed_at"] = now_iso_str


def mark_notice_seen(
    state: dict[str, Any],
    notice: LhNotice,
    now_iso_str: str,
    from_bootstrap: bool = False,
) -> None:
    """공지사항을 기록한다."""
    notices_map = state.setdefault("notices", {})
    if notice.annc_fcts_sn in notices_map:
        return

    record: dict[str, Any] = {
        "title": notice.annc_fcts_tl,
        "date": notice.annc_upd_dttm,
        "first_seen": now_iso_str,
    }
    if from_bootstrap:
        record["from_bootstrap"] = True
    notices_map[notice.annc_fcts_sn] = record


def bootstrap_state(
    state: dict[str, Any],
    pans: list[LhPan],
    notices: list[LhNotice],
    now_iso_str: str,
) -> None:
    """최초 실행 시 기존 게시물을 알림 없이 기준 상태로 기록한다."""
    for pan in pans:
        mark_pan_seen(state, pan, now_iso_str, from_bootstrap=True)
    for notice in notices:
        mark_notice_seen(state, notice, now_iso_str, from_bootstrap=True)

    state["bootstrapped"] = True
    state["bootstrapped_at"] = now_iso_str
    state["last_briefing_at"] = now_iso_str
    state["last_success"] = now_iso_str
    state["consecutive_failures"] = 0
    state["failure_alert_sent"] = False
    update_snapshot(state, pans, notices, now_iso_str)


def detect_changes(
    state: dict[str, Any],
    pans: list[LhPan],
    notices: list[LhNotice],
    notify_statuses: frozenset[str] = NOTIFY_STATUS_CODES,
) -> tuple[list[LhPan], list[tuple[LhPan, str, str]], list[LhNotice]]:
    """신규 공고, 진행상태 변경 공고, 신규 공지를 판별한다.

    내부 중간단계 등 알림 대상 외 상태 변경은 상태 맵에 조용히 반영한다.
    """
    pans_map = state.get("pans", {})
    notices_map = state.get("notices", {})

    new_pans: list[LhPan] = []
    status_changes: list[tuple[LhPan, str, str]] = []
    new_notices: list[LhNotice] = []

    for pan in pans:
        existing = pans_map.get(pan.lre_pan_no)
        if existing is None:
            new_pans.append(pan)
            continue

        old_cd = str(existing.get("status", ""))
        if pan.status_cd and old_cd and pan.status_cd != old_cd:
            old_nm = str(existing.get("status_nm") or PAN_STATUS_NAMES.get(old_cd, old_cd))
            if pan.status_cd in notify_statuses:
                status_changes.append((pan, old_cd, old_nm))

    for notice in notices:
        if notice.annc_fcts_sn not in notices_map:
            new_notices.append(notice)

    return new_pans, status_changes, new_notices


def apply_silent_status_updates(
    state: dict[str, Any],
    pans: list[LhPan],
    now_iso_str: str,
    notify_statuses: frozenset[str] = NOTIFY_STATUS_CODES,
) -> None:
    """알림 대상이 아닌 중간단계 상태 변경은 알림 없이 기록만 갱신한다."""
    pans_map = state.get("pans", {})
    for pan in pans:
        existing = pans_map.get(pan.lre_pan_no)
        if existing is None:
            continue
        old_cd = str(existing.get("status", ""))
        if pan.status_cd and old_cd and pan.status_cd != old_cd:
            if pan.status_cd not in notify_statuses:
                mark_pan_seen(state, pan, now_iso_str)


def update_snapshot(
    state: dict[str, Any],
    pans: list[LhPan],
    notices: list[LhNotice],
    captured_at: str,
) -> None:
    """명령어 응답 및 오프라인 참고용 최신 스냅샷을 갱신한다."""
    state["snapshot"] = {
        "captured_at": captured_at,
        "pans": [p.to_dict() for p in pans[:SNAPSHOT_LIMIT]],
        "notices": [n.to_dict() for n in notices[:SNAPSHOT_LIMIT]],
    }


def get_snapshot_items(state: dict[str, Any]) -> tuple[list[LhPan], list[LhNotice], str]:
    """스냅샷에서 (공고 목록, 공지 목록, 수집시각)을 복원한다."""
    snap = state.get("snapshot", {})
    pans = [LhPan.from_api(row) for row in snap.get("pans", []) if isinstance(row, dict)]
    notices = [LhNotice.from_api(row) for row in snap.get("notices", []) if isinstance(row, dict)]
    captured_at = str(snap.get("captured_at") or "")
    return pans, notices, captured_at


def get_new_keys_since_last_briefing(state: dict[str, Any]) -> tuple[set[str], set[str]]:
    """직전 브리핑(또는 부트스트랩) 이후 새로 발견된 공고·공지 키 집합을 반환한다."""
    cutoff_str = str(state.get("last_briefing_at") or "")
    if not cutoff_str:
        return set(), set()

    try:
        cutoff = datetime.fromisoformat(cutoff_str)
    except ValueError:
        return set(), set()

    new_pans: set[str] = set()
    for key, rec in state.get("pans", {}).items():
        if rec.get("from_bootstrap"):
            continue
        first_seen_str = rec.get("first_seen", "")
        try:
            if first_seen_str and datetime.fromisoformat(first_seen_str) > cutoff:
                new_pans.add(key)
        except ValueError:
            continue

    new_notices: set[str] = set()
    for key, rec in state.get("notices", {}).items():
        if rec.get("from_bootstrap"):
            continue
        first_seen_str = rec.get("first_seen", "")
        try:
            if first_seen_str and datetime.fromisoformat(first_seen_str) > cutoff:
                new_notices.add(key)
        except ValueError:
            continue

    return new_pans, new_notices


def get_weekly_stats(state: dict[str, Any], now_dt: datetime) -> dict[str, int]:
    """이번 주(월요일 00:00~현재) 동안의 LH 신규 공고·공지·상태변경 건수를 집계한다."""
    week_start = (now_dt - timedelta(days=now_dt.weekday())).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    if week_start.tzinfo is None:
        week_start = week_start.replace(tzinfo=KST)

    pan_count = 0
    status_change_count = 0
    for rec in state.get("pans", {}).values():
        raw_first_seen = _parse_iso(rec.get("first_seen"))
        if not rec.get("from_bootstrap") and raw_first_seen and raw_first_seen >= week_start:
            pan_count += 1

        changed_dt = _parse_iso(rec.get("status_changed_at"))
        if changed_dt and changed_dt >= week_start:
            if raw_first_seen is None or changed_dt > raw_first_seen:
                status_change_count += 1

    notice_count = 0
    for rec in state.get("notices", {}).values():
        if rec.get("from_bootstrap"):
            continue
        first_seen_dt = _parse_iso(rec.get("first_seen"))
        if first_seen_dt and first_seen_dt >= week_start:
            notice_count += 1

    return {
        "new_pans": pan_count,
        "new_notices": notice_count,
        "status_changes": status_change_count,
    }


def _parse_iso(value: Any) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value)
        return dt if dt.tzinfo else dt.replace(tzinfo=KST)
    except ValueError:
        return None


def cleanup_old_briefings(
    state: dict[str, Any],
    days: int = BRIEFING_RETENTION_DAYS,
    now_dt: datetime | None = None,
) -> int:
    """오래된 브리핑 발송 키를 정리한다."""
    current = now_dt or now_kst()
    cutoff = current - timedelta(days=days)
    sent = state.get("briefings_sent", {})
    to_remove: list[str] = []

    for slot_key, ts_str in sent.items():
        dt = _parse_iso(ts_str)
        if dt is None:
            # YYYY-MM-DD_AM 형식에서 날짜 파싱 폴백
            date_part = slot_key.split("_", 1)[0]
            try:
                dt = datetime.strptime(date_part, "%Y-%m-%d").replace(tzinfo=KST)
            except ValueError:
                to_remove.append(slot_key)
                continue
        if dt < cutoff:
            to_remove.append(slot_key)

    for key in to_remove:
        del sent[key]

    return len(to_remove)
