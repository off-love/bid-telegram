from datetime import datetime

from src.utils import time_utils


def test_incremental_query_range_uses_last_check_with_overlap(monkeypatch):
    fixed_now = datetime(2026, 4, 30, 12, 0, tzinfo=time_utils.KST)
    monkeypatch.setattr(time_utils, "now_kst", lambda: fixed_now)

    begin, end = time_utils.get_incremental_query_range(
        "2026-04-30T10:30:00+09:00",
        buffer_hours=1,
        overlap_minutes=15,
    )

    assert begin == "202604301015"
    assert end == "202604301200"


def test_incremental_query_range_falls_back_without_last_check(monkeypatch):
    fixed_now = datetime(2026, 4, 30, 12, 0, tzinfo=time_utils.KST)
    monkeypatch.setattr(time_utils, "now_kst", lambda: fixed_now)

    begin, end = time_utils.get_incremental_query_range("", buffer_hours=1)

    assert begin == "202604301100"
    assert end == "202604301200"


def test_is_quiet_hours_boundaries_and_override(monkeypatch):
    assert time_utils.is_quiet_hours(datetime(2026, 12, 3, 21, 59, tzinfo=time_utils.KST)) is False
    assert time_utils.is_quiet_hours(datetime(2026, 12, 3, 22, 0, tzinfo=time_utils.KST)) is True
    assert time_utils.is_quiet_hours(datetime(2026, 12, 3, 3, 0, tzinfo=time_utils.KST)) is True
    assert time_utils.is_quiet_hours(datetime(2026, 12, 3, 7, 59, tzinfo=time_utils.KST)) is True
    assert time_utils.is_quiet_hours(datetime(2026, 12, 3, 8, 0, tzinfo=time_utils.KST)) is False

    monkeypatch.delenv("IGNORE_QUIET_HOURS", raising=False)
    assert time_utils.is_quiet_hours_disabled() is False
    monkeypatch.setenv("IGNORE_QUIET_HOURS", "true")
    assert time_utils.is_quiet_hours_disabled() is True


def test_split_query_range_chunks_long_windows():
    assert time_utils.split_query_range("202612010000", "202612032200", max_days=5) == [
        ("202612010000", "202612032200")
    ]
    assert time_utils.split_query_range("202611260000", "202612032200", max_days=5) == [
        ("202611260000", "202612010000"),
        ("202612010000", "202612032200"),
    ]
