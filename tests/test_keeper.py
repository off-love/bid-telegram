from datetime import datetime, timedelta

from src.utils import keeper
from src.utils.time_utils import KST


class Clock:
    def __init__(self, start):
        self.now = start

    def __call__(self):
        return self.now

    def sleep(self, sec):
        self.now += timedelta(seconds=sec)


def test_keeper_waits_then_dispatches_until_business_end():
    clock = Clock(datetime(2026, 12, 14, 8, 0, tzinfo=KST))  # 월요일
    calls = []
    reason = keeper.run_keeper(
        now_fn=clock, sleep_fn=clock.sleep,
        dispatch_fn=lambda wf, **kw: calls.append((wf, kw["now_dt"])) or True,
        self_dispatch_fn=lambda wf, ref: calls.append(("SELF", None)) or True,
        max_run_seconds=12 * 3600,
    )
    assert reason == "business_end"
    times = [t for wf, t in calls if wf == "check_notices.yml"]
    assert times[0] == datetime(2026, 12, 14, 9, 0, tzinfo=KST)
    assert all(t.hour < 18 for t in times)
    assert len(times) == 54  # 09:00~17:50, 10분 간격
    assert ("SELF", None) not in calls


def test_keeper_hands_off_before_job_timeout():
    clock = Clock(datetime(2026, 12, 14, 9, 0, tzinfo=KST))
    selfs = []
    reason = keeper.run_keeper(
        now_fn=clock, sleep_fn=clock.sleep, dispatch_fn=lambda wf, **kw: True,
        self_dispatch_fn=lambda wf, ref: selfs.append(wf) or True,
    )
    assert reason == "handoff" and selfs == ["keeper.yml"]
    assert clock.now < datetime(2026, 12, 14, 15, 0, tzinfo=KST)


def test_keeper_exits_on_holiday_and_weekend():
    for dt in (datetime(2026, 12, 13, 9, 0, tzinfo=KST), datetime(2026, 12, 25, 9, 0, tzinfo=KST)):
        clock = Clock(dt)
        assert keeper.run_keeper(now_fn=clock, sleep_fn=clock.sleep, dispatch_fn=lambda *a, **k: True) == "non_working"
