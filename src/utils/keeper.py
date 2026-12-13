"""업무시간 하트비트(keeper): GitHub cron 누락 보완용 상주 디스패처.

GitHub Actions 예약(cron) 실행은 실측상 하루 25회 이상 예약해도 2~3회만 실행되는 등
누락·지연이 심하다. 반면 workflow_dispatch 는 즉시 실행된다.
keeper 잡은 영업일 업무시간 동안 상주하며 일정 주기로 나라장터/LH 체크 워크플로우가
오래(stale) 실행되지 않았으면 workflow_dispatch 로 직접 실행시킨다.
잡 최대 실행시간(6시간) 전에 자기 자신을 다시 디스패치해 업무 종료까지 이어간다.
"""

from __future__ import annotations

import argparse
import logging
import os
import time
from datetime import datetime, timedelta
from typing import Callable

import requests

from src.lh.holiday import get_non_working_reason
from src.utils.business_hours import business_window_of
from src.utils.gh_dispatch import dispatch_if_stale
from src.utils.time_utils import now_kst

logger = logging.getLogger("keeper")

TARGETS: tuple[tuple[str, dict[str, str]], ...] = (
    ("check_notices.yml", {"ignore_quiet_hours": "false"}),
    ("lh_check.yml", {}),
)
INTERVAL_SECONDS = 10 * 60
STALE_MINUTES = 28
MAX_RUN_SECONDS = 5 * 60 * 60 + 40 * 60  # 잡 timeout(355분) 이전에 자기 재디스패치


def dispatch_self(workflow_file: str, ref: str) -> bool:
    """keeper 워크플로우를 강제로 재디스패치한다 (stale 판정 없이)."""
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
    if not token or not repo:
        logger.info("GITHUB_TOKEN/GITHUB_REPOSITORY 없음: 자기 재디스패치 생략")
        return False
    url = f"https://api.github.com/repos/{repo}/actions/workflows/{workflow_file}/dispatches"
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    for attempt in range(3):
        try:
            resp = requests.post(url, headers=headers, json={"ref": ref}, timeout=10)
            resp.raise_for_status()
            logger.info("keeper 자기 재디스패치 완료 (ref=%s)", ref)
            return True
        except Exception as exc:  # noqa: BLE001
            logger.warning("keeper 재디스패치 실패(%d/3): %s", attempt + 1, exc)
            time.sleep(5 * (attempt + 1))
    return False


def run_keeper(
    ref: str = "main",
    self_workflow: str = "keeper.yml",
    now_fn: Callable[[], datetime] = now_kst,
    sleep_fn: Callable[[float], None] = time.sleep,
    dispatch_fn: Callable[..., bool] = dispatch_if_stale,
    self_dispatch_fn: Callable[[str, str], bool] = dispatch_self,
    max_run_seconds: int = MAX_RUN_SECONDS,
) -> str:
    """keeper 루프. 종료 사유 문자열을 반환한다."""
    started = now_fn()
    today = started.date()
    if get_non_working_reason(today) is not None:
        logger.info("영업일이 아니므로 keeper를 종료합니다 (%s).", today)
        return "non_working"

    biz_start, biz_end = business_window_of(today)
    deadline = started + timedelta(seconds=max_run_seconds)

    while True:
        current = now_fn()
        if current >= biz_end:
            logger.info("업무 종료(%s) — keeper 종료", biz_end.strftime("%H:%M"))
            return "business_end"
        if current >= deadline:
            self_dispatch_fn(self_workflow, ref)
            return "handoff"
        if current < biz_start:
            wait = min((biz_start - current).total_seconds(), (deadline - current).total_seconds())
            logger.info("업무 시작(%s)까지 %.0f초 대기", biz_start.strftime("%H:%M"), wait)
            sleep_fn(max(wait, 1))
            continue

        for wf, inputs in TARGETS:
            try:
                dispatch_fn(wf, ref=ref, min_age_minutes=STALE_MINUTES, inputs=inputs or None, now_dt=current)
            except Exception as exc:  # noqa: BLE001
                logger.warning("디스패치 오류(무시) %s: %s", wf, exc)

        remain = min((biz_end - current).total_seconds(), (deadline - current).total_seconds())
        sleep_fn(max(min(INTERVAL_SECONDS, remain), 1))


def main(argv: list[str] | None = None) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    parser = argparse.ArgumentParser(description="업무시간 하트비트 디스패처")
    parser.add_argument("--ref", default="main")
    parser.add_argument("--self-workflow", default="keeper.yml")
    args = parser.parse_args(argv)
    reason = run_keeper(ref=args.ref, self_workflow=args.self_workflow)
    logger.info("keeper 종료 사유: %s", reason)


if __name__ == "__main__":
    main()
