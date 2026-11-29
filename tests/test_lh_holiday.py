from datetime import date

from src.lh.holiday import (
    add_extra_holiday,
    get_non_working_reason,
    is_business_day,
    remove_extra_holiday,
    save_extra_holidays,
)


def test_korean_holidays_and_substitute_holidays(tmp_path):
    extra = tmp_path / "holidays_extra.yaml"

    # 평일
    assert is_business_day(date(2026, 11, 30), extra_path=extra) is True
    # 주말
    assert is_business_day(date(2026, 11, 29), extra_path=extra) is False
    # 설날 연휴
    assert is_business_day(date(2026, 2, 17), extra_path=extra) is False
    # 2026-03-02 삼일절 대체공휴일
    assert is_business_day(date(2026, 3, 2), extra_path=extra) is False
    # 2026-08-17 광복절 대체공휴일
    assert is_business_day(date(2026, 8, 17), extra_path=extra) is False


def test_extra_holidays_and_force_send_override(tmp_path):
    extra = tmp_path / "holidays_extra.yaml"

    # 평일을 임시공휴일로 추가
    assert add_extra_holiday("2026-12-01", "창립기념일", path=extra) is True
    assert is_business_day(date(2026, 12, 1), extra_path=extra) is False
    assert get_non_working_reason(date(2026, 12, 1), extra_path=extra) == "창립기념일"

    assert remove_extra_holiday("2026-12-01", path=extra) is True
    assert is_business_day(date(2026, 12, 1), extra_path=extra) is True

    # 공휴일이지만 force_send로 강제 발송 지정
    save_extra_holidays({"holidays": {}, "force_send": ["2026-05-01"]}, path=extra)
    assert is_business_day(date(2026, 5, 1), extra_path=extra) is True
