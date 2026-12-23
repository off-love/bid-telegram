from datetime import date, datetime

from src.lh.formatter import (
    format_lh_briefing,
    format_lh_notice,
    format_lh_pan,
    format_lh_status_change,
)
from src.lh.models import LhNotice, LhPan
from src.utils.time_utils import KST


def test_format_lh_pan_escapes_html_and_shows_dday():
    pan = LhPan(
        lre_pan_no="LR261101",
        pan_nm="<테스트> & 공고",
        pan_st_dt="2026-11-28",
        pan_ed_dt="2026-12-01",
        ara_hdq_nm="경기남부지역본부",
        dep_nm="단지팀",
        rpsb_empnm="김철수",
        status_cd="02",
        status_nm="접수중",
    )
    msg = format_lh_pan(pan, today=date(2026, 11, 30))

    assert "&lt;테스트&gt; &amp; 공고" in msg
    assert "D-1" in msg
    assert "selectPanListView.do" in msg


def test_format_lh_notice_truncates_body_and_selects_icon():
    long_body = "가" * 700
    notice = LhNotice(
        annc_fcts_sn="35",
        annc_fcts_tl="구리갈매 업체 선정 결과 공지",
        annc_fcts_cts=long_body,
        annc_upd_dttm="2026.10.26",
    )
    msg = format_lh_notice(notice)

    assert msg.startswith("🏆")
    assert "…(전문은 링크 참조)" in msg
    assert "anncFctsSn=35" in msg
    assert len(msg) < 1200


def test_format_lh_status_change():
    pan = LhPan(
        lre_pan_no="LR26101501",
        pan_nm="시흥하중 공공주택지구",
        pan_ed_dt="2026-11-02",
        ara_hdq_nm="경기남부지역본부",
        status_cd="05",
        status_nm="예비선정",
    )
    msg = format_lh_status_change(pan, "접수마감", today=date(2026, 11, 30))
    assert "접수마감 → <b>예비선정</b>" in msg


def test_format_lh_briefing_limits_to_three_and_marks_new_and_urgent():
    pans = [
        LhPan(
            lre_pan_no=f"LR{i}",
            pan_nm=f"공고{i}",
            pan_st_dt="2026-11-29",
            pan_ed_dt="2026-11-30" if i == 1 else "2026-12-10",
            status_cd="02",
            status_nm="접수중",
        )
        for i in range(1, 6)
    ]
    notices = [
        LhNotice(annc_fcts_sn=str(i), annc_fcts_tl=f"공지{i}", annc_upd_dttm="2026.11.29")
        for i in range(1, 6)
    ]
    now_dt = datetime(2026, 11, 30, 9, 0, tzinfo=KST)
    msg = format_lh_briefing(
        pans=pans,
        notices=notices,
        slot_label="브리핑",
        now_dt=now_dt,
        new_pan_keys={"LR1"},
        new_notice_keys={"1"},
        is_delayed=True,
        weekly_stats={"new_pans": 2, "new_notices": 1, "status_changes": 3},
        limit=3,
    )

    assert "(지연 발송)" in msg
    assert "마감 임박 접수 공고" in msg
    assert "1. 🔴 <b>[NEW]</b> <b><u>공고1</u></b>" in msg
    assert "공고3" in msg
    assert "공고4" not in msg
    assert "1. 🔴 <b>[NEW]</b> <b><u><a" in msg
    assert "공지3" in msg
    assert "공지4" not in msg
    assert "이번 주 요약" in msg
