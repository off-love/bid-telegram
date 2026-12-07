from datetime import datetime

from src.lh.holiday import add_extra_holiday
from src.utils import business_hours
from src.utils.time_utils import KST


def test_business_hours_boundaries_and_non_working_days(tmp_path):
    cfg = tmp_path / "business_hours.yaml"
    cfg.write_text('start: "09:00"\nend: "18:00"\n', encoding="utf-8")
    extra = tmp_path / "holidays_extra.yaml"

    # 평일 업무시간 (2026-12-07 월 09:00 ~ 17:59)
    assert business_hours.get_dnd_reason(datetime(2026, 12, 7, 9, 0, tzinfo=KST), extra, cfg) is None
    assert business_hours.get_dnd_reason(datetime(2026, 12, 7, 17, 59, tzinfo=KST), extra, cfg) is None
    assert business_hours.is_business_time(datetime(2026, 12, 7, 12, 30, tzinfo=KST), extra, cfg) is True

    # 평일 업무시간 외 (08:59, 18:00, 23:00)
    assert "업무시간 외" in business_hours.get_dnd_reason(datetime(2026, 12, 7, 8, 59, tzinfo=KST), extra, cfg)
    assert "업무시간 외" in business_hours.get_dnd_reason(datetime(2026, 12, 7, 18, 0, tzinfo=KST), extra, cfg)
    assert "업무시간 외" in business_hours.get_dnd_reason(datetime(2026, 12, 7, 23, 0, tzinfo=KST), extra, cfg)

    # 주말 (토/일)
    assert "휴무일" in business_hours.get_dnd_reason(datetime(2026, 12, 5, 12, 0, tzinfo=KST), extra, cfg)
    assert "휴무일" in business_hours.get_dnd_reason(datetime(2026, 12, 6, 12, 0, tzinfo=KST), extra, cfg)

    # 대한민국 법정 공휴일 (신정, 성탄절)
    assert "휴무일" in business_hours.get_dnd_reason(datetime(2026, 1, 1, 10, 0, tzinfo=KST), extra, cfg)
    assert "휴무일" in business_hours.get_dnd_reason(datetime(2026, 12, 25, 10, 0, tzinfo=KST), extra, cfg)

    # 임시공휴일 추가 시 휴무일 판정
    add_extra_holiday("2026-12-08", reason="창립기념일", path=extra)
    reason = business_hours.get_dnd_reason(datetime(2026, 12, 8, 10, 0, tzinfo=KST), extra, cfg)
    assert reason is not None and "창립기념일" in reason

    # force_send 지정 시 공휴일도 업무시간으로 허용
    extra.write_text('holidays: {}\nforce_send:\n  - "2026-12-25"\n', encoding="utf-8")
    assert business_hours.get_dnd_reason(datetime(2026, 12, 25, 10, 0, tzinfo=KST), extra, cfg) is None


def test_custom_business_hours_and_override_envs(monkeypatch, tmp_path):
    cfg = tmp_path / "business_hours.yaml"
    cfg.write_text('start: "08:30"\nend: "17:30"\n', encoding="utf-8")
    extra = tmp_path / "holidays_extra.yaml"

    loaded = business_hours.load_business_hours(cfg)
    assert loaded.label == "08:30~17:30"
    assert business_hours.is_business_time(datetime(2026, 12, 7, 8, 30, tzinfo=KST), extra, cfg) is True
    assert business_hours.is_business_time(datetime(2026, 12, 7, 17, 30, tzinfo=KST), extra, cfg) is False

    night = datetime(2026, 12, 7, 23, 0, tzinfo=KST)
    monkeypatch.delenv("IGNORE_DND", raising=False)
    monkeypatch.delenv("IGNORE_QUIET_HOURS", raising=False)
    assert business_hours.is_dnd_active(night, extra, cfg) is True
    assert business_hours.get_active_dnd_reason(night, extra, cfg) is not None

    monkeypatch.setenv("IGNORE_DND", "1")
    assert business_hours.is_dnd_active(night, extra, cfg) is False
    assert business_hours.get_active_dnd_reason(night, extra, cfg) is None

    monkeypatch.delenv("IGNORE_DND", raising=False)
    monkeypatch.setenv("IGNORE_QUIET_HOURS", "true")
    assert business_hours.is_dnd_active(night, extra, cfg) is False
    assert business_hours.is_dnd_active(night, extra, cfg, respect_override=False) is True
