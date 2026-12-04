"""GitHub Actions 워크플로우 상호 누락 보완(cross-dispatch) 유틸리티."""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import logging
import os

import requests

from src.utils.time_utils import is_quiet_hours, now_kst

logger = logging.getLogger("gh_dispatch")

ACTIVE_RUN_STATUSES = frozenset({"queued", "in_progress", "waiting", "requested", "pending"})
DEFAULT_MIN_AGE_MINUTES = 45
QUIET_CUTOFF_HM = (21, 55)


def _is_dispatch_window(dt: datetime) -> bool:
    """KST 08:00 ~ 21:55 사이만 보완 디스패치를 허용합니다."""
    if is_quiet_hours(dt):
        return False
    return (dt.hour, dt.minute) <= QUIET_CUTOFF_HM


def _parse_gh_timestamp(value: str) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def dispatch_if_stale(
    workflow_file: str,
    ref: str = "main",
    min_age_minutes: int = DEFAULT_MIN_AGE_MINUTES,
    inputs: dict[str, str] | None = None,
    allow_quiet: bool = False,
    now_dt: datetime | None = None,
) -> bool:
    """대상 워크플로우가 일정 시간 이상 미실행 상태면 workflow_dispatch를 호출합니다."""
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
    if not token or not repo:
        logger.info("GITHUB_TOKEN 또는 GITHUB_REPOSITORY가 없어 보완 디스패치를 건너뜁니다.")
        return False

    current = now_dt or now_kst()
    if not allow_quiet and not _is_dispatch_window(current):
        logger.info("야간/마감 임박 시간대(%s)이므로 보완 디스패치를 건너뜁니다.", current.strftime("%H:%M"))
        return False

    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    base = f"https://api.github.com/repos/{repo}/actions/workflows/{workflow_file}"

    try:
        runs_resp = requests.get(f"{base}/runs", headers=headers, params={"per_page": 5}, timeout=10)
        runs_resp.raise_for_status()
        runs = runs_resp.json().get("workflow_runs", [])
    except Exception as exc:
        logger.warning("워크플로우(%s) 최근 실행 조회 실패(무시): %s", workflow_file, exc)
        return False

    if any(r.get("status") in ACTIVE_RUN_STATUSES for r in runs):
        logger.info("대상 워크플로우(%s)가 이미 대기/실행 중입니다.", workflow_file)
        return False

    now_utc = current.astimezone(timezone.utc)
    if runs:
        latest_created = _parse_gh_timestamp(str(runs[0].get("created_at", "")))
        if latest_created and (now_utc - latest_created) < timedelta(minutes=min_age_minutes):
            logger.info("대상 워크플로우(%s)가 최근 %d분 이내에 실행되었습니다.", workflow_file, min_age_minutes)
            return False

    payload: dict[str, object] = {"ref": ref}
    if inputs:
        payload["inputs"] = inputs

    try:
        dispatch_resp = requests.post(f"{base}/dispatches", headers=headers, json=payload, timeout=10)
        dispatch_resp.raise_for_status()
        logger.info("미실행 보완 디스패치 전송 완료: %s (ref=%s)", workflow_file, ref)
        return True
    except Exception as exc:
        logger.warning("워크플로우(%s) 디스패치 실패(무시): %s", workflow_file, exc)
        return False


def _parse_inputs(items: list[str]) -> dict[str, str]:
    parsed: dict[str, str] = {}
    for item in items:
        if "=" in item:
            k, v = item.split("=", 1)
            if k.strip():
                parsed[k.strip()] = v.strip()
    return parsed


def main(argv: list[str] | None = None) -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    parser = argparse.ArgumentParser(description="미실행 GitHub Actions 워크플로우 보완 호출")
    parser.add_argument("workflow_file", help="대상 워크플로우 파일명 (예: check_notices.yml)")
    parser.add_argument("--ref", default="main")
    parser.add_argument("--min-age-minutes", type=int, default=DEFAULT_MIN_AGE_MINUTES)
    parser.add_argument("--input", action="append", default=[], dest="inputs")
    parser.add_argument("--allow-quiet", action="store_true")
    args = parser.parse_args(argv)

    dispatch_if_stale(
        workflow_file=args.workflow_file,
        ref=args.ref,
        min_age_minutes=args.min_age_minutes,
        inputs=_parse_inputs(args.inputs),
        allow_quiet=args.allow_quiet,
    )


if __name__ == "__main__":
    main()
