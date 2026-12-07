"""방해금지 시간대 알림 대기열 (출처별 JSON 분리).

업무시간 외(휴일·야간)에 감지된 신규 알림 메시지를 출처별 파일
(data/pending_g2b.json, data/pending_lh.json)에 저장해 두었다가
업무시간이 시작되면 발송한다.
출처별 파일 분리로 나라장터/LH 워크플로우 동시 실행 시 Git 충돌을 방지한다.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from src.utils.time_utils import KST, now_kst

logger = logging.getLogger(__name__)

_ROOT_DIR = Path(__file__).parent.parent.parent
DEFAULT_QUEUE_PATH = _ROOT_DIR / "data" / "pending_queue.json"
DEFAULT_QUEUE_PATHS: dict[str, Path] = {
    "g2b": _ROOT_DIR / "data" / "pending_g2b.json",
    "lh": _ROOT_DIR / "data" / "pending_lh.json",
}

SOURCE_LABELS = {
    "g2b": "나라장터 입찰공고·사전규격",
    "lh": "LH 지적확정측량",
}

# send_fn(message) -> (최소 1명 전달 성공 여부, 심각한 전송 실패 여부)
SendFn = Callable[[str], tuple[bool, bool]]


def _empty_queue() -> dict[str, Any]:
    return {"items": []}


def default_queue_path(source: str) -> Path:
    """출처(source)에 해당하는 기본 대기열 파일 경로를 반환한다."""
    return DEFAULT_QUEUE_PATHS.get(source, _ROOT_DIR / "data" / f"pending_{source}.json")


def _resolve_target(path: Path | None, source: str | None) -> Path:
    if path is not None:
        return path
    if source:
        return default_queue_path(source)
    return DEFAULT_QUEUE_PATH


def load_queue(path: Path | None = None, source: str | None = None) -> dict[str, Any]:
    target = _resolve_target(path, source)
    if not target.exists():
        return _empty_queue()
    try:
        with open(target, "r", encoding="utf-8") as f:
            data = json.load(f) or {}
    except (OSError, json.JSONDecodeError) as exc:
        logger.error("알림 대기열 로드 실패(빈 대기열로 시작): %s", exc)
        return _empty_queue()
    if not isinstance(data.get("items"), list):
        data["items"] = []
    return data


def save_queue(
    queue: dict[str, Any],
    path: Path | None = None,
    source: str | None = None,
) -> None:
    target = _resolve_target(path, source)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(queue, f, ensure_ascii=False, indent=2)
        os.replace(tmp_name, target)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def enqueue(
    source: str,
    key: str,
    message: str,
    reason: str = "",
    queued_at: datetime | None = None,
    path: Path | None = None,
) -> bool:
    """대기열에 메시지를 추가한다. 같은 source+key가 이미 있으면 False."""
    target = _resolve_target(path, source)
    queue = load_queue(path=target)
    for item in queue["items"]:
        if item.get("source") == source and item.get("key") == key:
            return False
    queue["items"].append(
        {
            "source": source,
            "key": key,
            "message": message,
            "reason": reason,
            "queued_at": (queued_at or now_kst()).isoformat(),
        }
    )
    save_queue(queue, path=target)
    logger.info("방해금지 대기열 저장: [%s] %s", source, key)
    return True


def pending_items(source: str | None = None, path: Path | None = None) -> list[dict[str, Any]]:
    """현재 대기 중인 알림 항목 목록을 반환한다."""
    if path is not None:
        items = load_queue(path=path)["items"]
        if source is None:
            return list(items)
        return [item for item in items if item.get("source") == source]

    if source is not None:
        items = load_queue(path=default_queue_path(source))["items"]
        return [item for item in items if item.get("source") == source]

    combined: list[dict[str, Any]] = []
    for src, src_path in DEFAULT_QUEUE_PATHS.items():
        items = load_queue(path=src_path)["items"]
        combined.extend(item for item in items if item.get("source", src) == src)
    return combined


def _format_queued_at(value: str) -> str:
    try:
        return datetime.fromisoformat(value).astimezone(KST).strftime("%m/%d %H:%M")
    except (TypeError, ValueError):
        return "-"


def format_pending_header(source: str, count: int) -> str:
    label = SOURCE_LABELS.get(source, source)
    return (
        "🌙 <b>[방해금지 시간 접수 알림]</b>\n"
        f"업무시간 외에 접수된 <b>{label}</b> 알림 <b>{count}건</b>을 지금 전달합니다."
    )


def deliver_pending(
    source: str,
    send_fn: SendFn,
    path: Path | None = None,
    sleep_seconds: float = 0.2,
) -> tuple[int, bool]:
    """source의 대기 메시지를 발송하고 (발송 성공 건수, 심각한 실패 여부)를 반환한다.

    발송에 성공한 항목만 대기열에서 제거하며, 실패한 항목은 다음 실행에서 재시도한다.
    """
    target = _resolve_target(path, source)
    if not target.exists():
        return 0, False

    queue = load_queue(path=target)
    targets = [item for item in queue["items"] if item.get("source") == source]
    if not targets:
        return 0, False

    header_ok, header_fail = send_fn(format_pending_header(source, len(targets)))
    if not header_ok:
        logger.error("[%s] 대기 알림 안내 메시지 발송 실패 — 대기열 유지", source)
        return 0, True

    had_failure = header_fail
    delivered_ids: set[int] = set()
    for idx, item in enumerate(targets):
        if sleep_seconds > 0 and idx > 0:
            time.sleep(sleep_seconds)
        text = f"🕘 <i>업무시간 외 접수 · {_format_queued_at(item.get('queued_at', ''))}</i>\n" + str(
            item.get("message", "")
        )
        ok, hard_fail = send_fn(text)
        had_failure = had_failure or hard_fail
        if ok:
            delivered_ids.add(id(item))

    queue["items"] = [item for item in queue["items"] if id(item) not in delivered_ids]
    save_queue(queue, path=target)
    logger.info("[%s] 대기 알림 %d/%d건 발송 완료", source, len(delivered_ids), len(targets))
    return len(delivered_ids), had_failure or len(delivered_ids) < len(targets)
