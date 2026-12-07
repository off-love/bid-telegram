from datetime import datetime, timezone

from src.utils import gh_dispatch
from src.utils.time_utils import KST


class _Resp:
    def __init__(self, payload, status_code: int = 200):
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self._payload


def test_dispatch_if_stale_triggers_only_when_stale_and_in_window(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "gh-token")
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")

    posts = []
    # 1. 방해금지 시간대(07:30, 18:05 평일 업무외, 토요일)에는 보완 디스패치 생략
    for non_biz_dt in (
        datetime(2026, 12, 4, 7, 30, tzinfo=KST),
        datetime(2026, 12, 4, 18, 5, tzinfo=KST),
        datetime(2026, 12, 5, 11, 0, tzinfo=KST),
    ):
        assert (
            gh_dispatch.dispatch_if_stale(
                "check_notices.yml",
                now_dt=non_biz_dt,
            )
            is False
        )

    # 2. 이미 실행 중/대기 중이면 생략
    monkeypatch.setattr(
        gh_dispatch.requests,
        "get",
        lambda *a, **kw: _Resp({"workflow_runs": [{"status": "in_progress", "created_at": "2026-12-04T00:00:00Z"}]}),
    )
    monkeypatch.setattr(
        gh_dispatch.requests,
        "post",
        lambda url, **kw: posts.append((url, kw)) or _Resp({}, 204),
    )
    assert (
        gh_dispatch.dispatch_if_stale(
            "check_notices.yml",
            now_dt=datetime(2026, 12, 4, 10, 15, tzinfo=KST),
        )
        is False
    )
    assert posts == []

    # 3. 45분 이내 최근 실행이 있으면 생략 (10:15 KST = 01:15 UTC, 직전 00:45 UTC = 30분 전)
    monkeypatch.setattr(
        gh_dispatch.requests,
        "get",
        lambda *a, **kw: _Resp({"workflow_runs": [{"status": "completed", "created_at": "2026-12-04T00:45:00Z"}]}),
    )
    assert (
        gh_dispatch.dispatch_if_stale(
            "check_notices.yml",
            now_dt=datetime(2026, 12, 4, 10, 15, tzinfo=KST),
        )
        is False
    )
    assert posts == []

    # 4. 45분 이상 미실행이면 workflow_dispatch 호출
    monkeypatch.setattr(
        gh_dispatch.requests,
        "get",
        lambda *a, **kw: _Resp({"workflow_runs": [{"status": "completed", "created_at": "2026-12-03T21:59:34Z"}]}),
    )
    ok = gh_dispatch.dispatch_if_stale(
        "check_notices.yml",
        ref="main",
        inputs={"ignore_quiet_hours": "false"},
        now_dt=datetime(2026, 12, 4, 10, 15, tzinfo=KST),
    )
    assert ok is True
    assert len(posts) == 1
    assert posts[0][0].endswith("/workflows/check_notices.yml/dispatches")
    assert posts[0][1]["json"] == {"ref": "main", "inputs": {"ignore_quiet_hours": "false"}}


def test_dispatch_if_stale_handles_api_error_safely(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "gh-token")
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")

    def fail_get(*args, **kwargs):
        raise RuntimeError("network error")

    monkeypatch.setattr(gh_dispatch.requests, "get", fail_get)
    assert (
        gh_dispatch.dispatch_if_stale(
            "lh_check.yml",
            now_dt=datetime(2026, 12, 4, 12, 0, tzinfo=KST),
        )
        is False
    )
