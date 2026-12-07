from datetime import datetime

from src.lh.client import LhApiError
from src.lh import main as lh_main
from src.lh.models import LhNotice, LhPan
from src.lh.state import (
    get_lh_recipients,
    load_lh_state,
    set_lh_pref,
)
from src.utils.time_utils import KST


def _pan(no="LR26102601", status_cd="02", status_nm="접수중", ed_dt="2026-12-05"):
    return LhPan(
        lre_pan_no=no,
        pan_nm=f"{no} 지구 지적확정측량",
        pan_st_dt="2026-11-29",
        pan_ed_dt=ed_dt,
        ara_hdq_nm="경기남부지역본부",
        dep_nm="단지조성1팀",
        rpsb_empnm="홍길동",
        status_cd=status_cd,
        status_nm=status_nm,
    )


def _notice(sn="35", title="구리갈매 선정 결과 공지"):
    return LhNotice(
        annc_fcts_sn=sn,
        annc_fcts_tl=title,
        annc_fcts_cts="1. [주관업체] 테스트(60%)",
        annc_upd_dttm="2026.11.29",
    )


def test_bootstrap_records_without_sending_alerts(monkeypatch, tmp_path):
    state_path = tmp_path / "lh_state.json"
    prefs_path = tmp_path / "lh_prefs.json"
    sent = []

    monkeypatch.setattr(lh_main, "fetch_pans", lambda **kw: [_pan()])
    monkeypatch.setattr(lh_main, "fetch_notices", lambda **kw: [_notice()])
    monkeypatch.setattr(lh_main, "send_message", lambda msg, **kw: sent.append(msg) or True)

    state = load_lh_state(state_path)
    res = lh_main.run_check(
        state,
        now_dt=datetime(2026, 11, 29, 10, 0, tzinfo=KST),
        state_path=state_path,
        prefs_path=prefs_path,
    )

    assert res.bootstrapped is True
    assert sent == []
    reloaded = load_lh_state(state_path)
    assert reloaded["bootstrapped"] is True
    assert reloaded["pans"]["LR26102601"]["from_bootstrap"] is True
    assert reloaded["notices"]["35"]["from_bootstrap"] is True
    assert len(reloaded["snapshot"]["pans"]) == 1
    assert len(reloaded["snapshot"]["notices"]) == 1


def test_detects_new_items_and_status_changes_and_retries_failed_delivery(monkeypatch, tmp_path):
    state_path = tmp_path / "lh_state.json"
    prefs_path = tmp_path / "lh_prefs.json"
    sent = []

    monkeypatch.setenv("TELEGRAM_CHAT_ID", "1001")
    monkeypatch.setattr(lh_main, "load_subscribers", lambda mode="prebid": {"1001"}, raising=False)
    monkeypatch.setattr("src.lh.state.load_subscribers", lambda mode="prebid": {"1001"})

    # 1. Bootstrap with LR1 (status 02) and notice 35
    monkeypatch.setattr(lh_main, "fetch_pans", lambda **kw: [_pan("LR1", "02", "접수중")])
    monkeypatch.setattr(lh_main, "fetch_notices", lambda **kw: [_notice("35")])
    state = load_lh_state(state_path)
    lh_main.run_check(state, now_dt=datetime(2026, 11, 29, 10, 0, tzinfo=KST), state_path=state_path, prefs_path=prefs_path)

    # 2. Silent transition 02 -> 04 (계량 평가중) sends no alert, updates stored status
    monkeypatch.setattr(lh_main, "fetch_pans", lambda **kw: [_pan("LR1", "04", "계량 평가중")])
    monkeypatch.setattr(lh_main, "send_message", lambda msg, **kw: sent.append(msg) or True)
    res2 = lh_main.run_check(state, now_dt=datetime(2026, 11, 29, 10, 30, tzinfo=KST), state_path=state_path, prefs_path=prefs_path)
    assert sent == []
    assert res2.status_change_count == 0
    assert state["pans"]["LR1"]["status"] == "04"

    # 3. Notified transition 04 -> 05 + new pan LR2 + new notice 36, but delivery fails for notice 36
    monkeypatch.setattr(
        lh_main,
        "fetch_pans",
        lambda **kw: [_pan("LR2", "02", "접수중"), _pan("LR1", "05", "예비선정")],
    )
    monkeypatch.setattr(lh_main, "fetch_notices", lambda **kw: [_notice("36", "새 공지"), _notice("35")])

    def selective_send(msg, **kw):
        sent.append(msg)
        return "새 공지" not in msg

    monkeypatch.setattr(lh_main, "send_message", selective_send)
    res3 = lh_main.run_check(state, now_dt=datetime(2026, 11, 29, 11, 0, tzinfo=KST), state_path=state_path, prefs_path=prefs_path)

    assert res3.new_pan_count == 1
    assert res3.status_change_count == 1
    assert res3.new_notice_count == 0
    assert res3.had_delivery_failures is True
    assert "LR2" in state["pans"]
    assert state["pans"]["LR1"]["status"] == "05"
    assert "36" not in state["notices"]  # 실패한 공지는 재시도를 위해 기록하지 않음
    assert any("계량 평가중" in m and "예비선정" in m for m in sent)


def test_overflow_burst_guard(monkeypatch, tmp_path):
    state_path = tmp_path / "lh_state.json"
    prefs_path = tmp_path / "lh_prefs.json"
    sent = []

    monkeypatch.setenv("TELEGRAM_CHAT_ID", "1001")
    monkeypatch.setattr("src.lh.state.load_subscribers", lambda mode="prebid": {"1001"})
    monkeypatch.setattr(lh_main, "send_message", lambda msg, **kw: sent.append(msg) or True)

    state = load_lh_state(state_path)
    state["bootstrapped"] = True

    many_pans = [_pan(f"LR{i}", "02", "접수중") for i in range(12)]
    monkeypatch.setattr(lh_main, "fetch_pans", lambda **kw: many_pans)
    monkeypatch.setattr(lh_main, "fetch_notices", lambda **kw: [])

    res = lh_main.run_check(state, now_dt=datetime(2026, 11, 29, 12, 0, tzinfo=KST), state_path=state_path, prefs_path=prefs_path)
    assert res.new_pan_count == 12
    assert len(sent) == 1
    assert "대량 변동 요약" in sent[0]


def test_consecutive_failure_and_recovery_alerts(monkeypatch, tmp_path):
    state_path = tmp_path / "lh_state.json"
    admin_msgs = []

    monkeypatch.setenv("SUPER_ADMIN_CHAT_ID", "999")
    monkeypatch.setattr(lh_main, "send_message", lambda msg, **kw: admin_msgs.append((kw.get("chat_id"), msg)) or True)

    state = load_lh_state(state_path)
    state["bootstrapped"] = True

    for _ in range(5):
        lh_main._handle_fetch_failure(state, LhApiError("timeout"), dry_run=False, state_path=state_path)
    assert admin_msgs == []

    # 6회 연속 실패 시 슈퍼관리자에게 1회 알림
    lh_main._handle_fetch_failure(state, LhApiError("timeout"), dry_run=False, state_path=state_path)
    assert len(admin_msgs) == 1
    assert admin_msgs[0][0] == "999"
    assert "장애 경고" in admin_msgs[0][1]

    # 7회째는 중복 알림 없음
    lh_main._handle_fetch_failure(state, LhApiError("timeout"), dry_run=False, state_path=state_path)
    assert len(admin_msgs) == 1

    # 복구 시 1회 복구 알림
    lh_main._handle_recovery(state, dry_run=False)
    assert len(admin_msgs) == 2
    assert "복구" in admin_msgs[1][1]
    assert state["consecutive_failures"] == 0
    assert state["failure_alert_sent"] is False


def test_recipients_default_to_all_subscribers_and_support_opt_out(monkeypatch, tmp_path):
    prefs_path = tmp_path / "lh_prefs.json"
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "1001")
    monkeypatch.setattr("src.lh.state.load_subscribers", lambda mode="prebid": {"1001", "1002", "1003"})

    assert get_lh_recipients("realtime", prefs_path) == {"1001", "1002", "1003"}
    assert get_lh_recipients("briefing", prefs_path) == {"1001", "1002", "1003"}

    assert set_lh_pref("1002", "realtime", False, prefs_path) is True
    assert set_lh_pref("1002", "realtime", False, prefs_path) is False
    assert get_lh_recipients("realtime", prefs_path) == {"1001", "1003"}
    assert get_lh_recipients("briefing", prefs_path) == {"1001", "1002", "1003"}

    assert set_lh_pref("1003", "briefing", False, prefs_path) is True
    assert get_lh_recipients("briefing", prefs_path) == {"1001", "1002"}

    assert set_lh_pref("1002", "realtime", True, prefs_path) is True
    assert get_lh_recipients("realtime", prefs_path) == {"1001", "1002", "1003"}


def test_run_check_respects_dnd_and_delivers_in_business_hours(monkeypatch, tmp_path):
    from src.storage.pending_queue import pending_items

    state_path = tmp_path / "lh_state.json"
    prefs_path = tmp_path / "lh_prefs.json"
    queue_path = tmp_path / "pending_lh.json"
    sent = []

    monkeypatch.setenv("TELEGRAM_CHAT_ID", "1001")
    monkeypatch.delenv("IGNORE_QUIET_HOURS", raising=False)
    monkeypatch.delenv("IGNORE_DND", raising=False)
    monkeypatch.setattr("src.lh.state.load_subscribers", lambda mode="prebid": {"1001"})
    monkeypatch.setattr(lh_main, "fetch_pans", lambda **kw: [_pan("LR1", "02", "접수중")])
    monkeypatch.setattr(lh_main, "fetch_notices", lambda **kw: [_notice("35")])
    monkeypatch.setattr(lh_main, "send_message", lambda msg, **kw: sent.append(msg) or True)

    state = load_lh_state(state_path)
    state["bootstrapped"] = True

    # 1. 방해금지(새벽 02:00 / 평일 업무시간 외 08:30 / 일요일) -> 발송 안 하고 대기열 저장
    res_night = lh_main.run_check(
        state,
        now_dt=datetime(2026, 12, 3, 2, 0, tzinfo=KST),
        state_path=state_path,
        prefs_path=prefs_path,
        respect_dnd=True,
        queue_path=queue_path,
    )
    assert res_night.new_pan_count == 1
    assert res_night.new_notice_count == 1
    assert sent == []
    assert "LR1" in state["pans"]
    assert "35" in state["notices"]
    assert len(pending_items("lh", path=queue_path)) == 2

    # 2. 업무 시작 전(08:30) 재체크해도 여전히 방해금지이므로 대기열 유지·미발송
    res_early = lh_main.run_check(
        state,
        now_dt=datetime(2026, 12, 3, 8, 30, tzinfo=KST),
        state_path=state_path,
        prefs_path=prefs_path,
        respect_dnd=True,
        queue_path=queue_path,
    )
    assert res_early.new_pan_count == 0
    assert sent == []
    assert len(pending_items("lh", path=queue_path)) == 2

    # 3. 업무시간(09:05) 도래 시 대기열 2건(+안내 헤더 1건) 즉시 발송 후 대기열 비움
    res_morning = lh_main.run_check(
        state,
        now_dt=datetime(2026, 12, 3, 9, 5, tzinfo=KST),
        state_path=state_path,
        prefs_path=prefs_path,
        respect_dnd=True,
        queue_path=queue_path,
    )
    assert res_morning.had_delivery_failures is False
    assert len(sent) == 3
    assert "방해금지 시간 접수 알림" in sent[0]
    assert "LR1" in sent[1]
    assert "구리갈매" in sent[2]
    assert pending_items("lh", path=queue_path) == []
