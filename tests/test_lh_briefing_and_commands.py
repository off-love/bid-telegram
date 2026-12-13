from datetime import datetime

from src import update_handler
from src.lh import main as lh_main
from src.lh.commands import handle_lh_command
from src.lh.models import LhNotice, LhPan
from src.lh.state import bootstrap_state, load_lh_state, save_lh_state
from src.utils.time_utils import KST


def _sample_pans():
    return [
        LhPan("LR3", "인천계양3 공고", "2026-11-30", "2026-12-10", "인천지역본부", "단지1팀", "홍길동", "02", "접수중"),
        LhPan("LR2", "구리갈매2 공고", "2026-11-20", "2026-11-28", "경기북부지역본부", "갈매팀", "김철수", "05", "예비선정"),
        LhPan("LR1", "시흥하중1 공고", "2026-11-01", "2026-11-10", "경기남부지역본부", "단지2팀", "이영희", "09", "결과게시"),
    ]


def _sample_notices():
    return [
        LhNotice("35", "인천계양 업체 선정 결과 공지", "1. [주관업체] 한양(60%)", "2026.11.30"),
        LhNotice("34", "구리갈매 업체선정일 변경", "(변경) 2026.11.29", "2026.11.25"),
        LhNotice("33", "시흥하중 업체 선정 결과 공지", "1. [주관업체] 국토정보공사", "2026.11.15"),
    ]


def test_briefing_skips_holiday_and_enforces_slot_idempotency(monkeypatch, tmp_path):
    state_path = tmp_path / "lh_state.json"
    prefs_path = tmp_path / "lh_prefs.json"
    extra_path = tmp_path / "holidays_extra.yaml"
    sent = []
    slept = []

    monkeypatch.setenv("TELEGRAM_CHAT_ID", "1001")
    monkeypatch.setattr("src.lh.state.load_subscribers", lambda mode="prebid": {"1001"})
    monkeypatch.setattr(lh_main, "fetch_pans", lambda **kw: _sample_pans())
    monkeypatch.setattr(lh_main, "fetch_notices", lambda **kw: _sample_notices())
    monkeypatch.setattr(lh_main, "send_message", lambda msg, **kw: sent.append(msg) or True)

    # 1. 일요일 -> API 호출 없이 건너뜀
    ok_sun = lh_main.run_briefing(
        now_fn=lambda: datetime(2026, 11, 29, 9, 0, tzinfo=KST),
        state_path=state_path,
        prefs_path=prefs_path,
        extra_holidays_path=extra_path,
    )
    assert ok_sun is False
    assert sent == []

    # 2. 월요일 08:43 호출 -> 09:00까지 1020초 대기 후 아침 브리핑 1회 발송
    times = [
        datetime(2026, 11, 30, 8, 43, tzinfo=KST),
        datetime(2026, 11, 30, 9, 0, tzinfo=KST),
    ]
    ok_am = lh_main.run_briefing(
        slot_arg="auto",
        now_fn=lambda: times.pop(0),
        sleep_fn=slept.append,
        state_path=state_path,
        prefs_path=prefs_path,
        extra_holidays_path=extra_path,
    )
    assert ok_am is True
    assert slept == [1020.0]
    assert len(sent) == 1
    assert "LH 지적확정측량 브리핑" in sent[0]
    assert "인천계양3 공고" in sent[0]
    assert "인천계양 업체 선정 결과 공지" in sent[0]

    # 3. 같은 날 08:52 백업 트리거가 뒤이어 실행되어도 중복 발송 안 함
    ok_dup = lh_main.run_briefing(
        slot_arg="auto",
        now_fn=lambda: datetime(2026, 11, 30, 9, 1, tzinfo=KST),
        sleep_fn=slept.append,
        state_path=state_path,
        prefs_path=prefs_path,
        extra_holidays_path=extra_path,
    )
    assert ok_dup is False
    assert len(sent) == 1


def test_briefing_skips_delayed_and_early_out_of_window_runs(monkeypatch, tmp_path):
    state_path = tmp_path / "lh_state.json"
    prefs_path = tmp_path / "lh_prefs.json"
    extra_path = tmp_path / "holidays_extra.yaml"
    sent = []

    monkeypatch.setenv("TELEGRAM_CHAT_ID", "1001")
    monkeypatch.setattr("src.lh.state.load_subscribers", lambda mode="prebid": {"1001"})
    monkeypatch.setattr(lh_main, "fetch_pans", lambda **kw: _sample_pans())
    monkeypatch.setattr(lh_main, "fetch_notices", lambda **kw: _sample_notices())
    monkeypatch.setattr(lh_main, "send_message", lambda msg, **kw: sent.append(msg) or True)

    # 최대 대기(5.5h) 초과 조기 실행 (AM 03:00, PM 11:30), PM 유예(~19:00) 이후 지연(19:05) 모두 건너뜀
    for slot, dt in [
        ("AM", datetime(2026, 12, 3, 3, 0, tzinfo=KST)),
        ("PM", datetime(2026, 11, 30, 11, 30, tzinfo=KST)),
        ("PM", datetime(2026, 12, 7, 19, 5, tzinfo=KST)),
    ]:
        ok = lh_main.run_briefing(
            slot_arg=slot,
            now_fn=lambda current=dt: current,
            sleep_fn=lambda sec: None,
            state_path=state_path,
            prefs_path=prefs_path,
            extra_holidays_path=extra_path,
        )
        assert ok is False

    assert sent == []


def test_briefing_friday_pm_includes_weekly_stats(monkeypatch, tmp_path):
    state_path = tmp_path / "lh_state.json"
    prefs_path = tmp_path / "lh_prefs.json"
    extra_path = tmp_path / "holidays_extra.yaml"
    sent = []

    monkeypatch.setenv("TELEGRAM_CHAT_ID", "1001")
    monkeypatch.setattr("src.lh.state.load_subscribers", lambda mode="prebid": {"1001"})
    monkeypatch.setattr(lh_main, "fetch_pans", lambda **kw: _sample_pans())
    monkeypatch.setattr(lh_main, "fetch_notices", lambda **kw: _sample_notices())
    monkeypatch.setattr(lh_main, "send_message", lambda msg, **kw: sent.append(msg) or True)

    # 수요일 부트스트랩 상태 (부트스트랩 건은 주간 요약에 포함되지 않아야 함)
    state = load_lh_state(state_path)
    bootstrap_state(state, _sample_pans()[1:], _sample_notices()[1:], "2026-12-02T10:00:00+09:00")
    save_lh_state(state, state_path)

    # 금요일 17:30 PM 브리핑 실행 시 LR3(신규1), 35(신규1) 반영
    ok_pm = lh_main.run_briefing(
        slot_arg="PM",
        no_wait=True,
        now_fn=lambda: datetime(2026, 12, 4, 17, 30, tzinfo=KST),
        state_path=state_path,
        prefs_path=prefs_path,
        extra_holidays_path=extra_path,
    )
    assert ok_pm is True
    # 실시간 신규 공고1 + 신규 공지1 + 브리핑1 = 3건 발송
    briefing_msg = sent[-1]
    assert "LH 지적확정측량 브리핑" in briefing_msg
    assert "<b>이번 주 요약</b>: 신규 공고 1건 · 공지 1건 · 상태변경 0건" in briefing_msg


def test_maybe_send_due_briefing_catches_up_missed_slot_idempotently(monkeypatch, tmp_path):
    state_path = tmp_path / "lh_state.json"
    prefs_path = tmp_path / "lh_prefs.json"
    extra_path = tmp_path / "holidays_extra.yaml"
    sent = []

    monkeypatch.setenv("TELEGRAM_CHAT_ID", "1001")
    monkeypatch.setattr("src.lh.state.load_subscribers", lambda mode="prebid": {"1001"})
    monkeypatch.setattr(lh_main, "send_message", lambda msg, **kw: sent.append(msg) or True)

    state = load_lh_state(state_path)
    bootstrap_state(state, _sample_pans(), _sample_notices(), "2026-12-03T10:00:00+09:00")
    check_res = lh_main.CheckResult(pans=_sample_pans(), notices=_sample_notices())

    # 08:53 아직 목표시각(09:00) 전이면 보완 발송 안 함
    assert (
        lh_main.maybe_send_due_briefing(
            state,
            check_res,
            now_dt=datetime(2026, 12, 4, 8, 53, tzinfo=KST),
            state_path=state_path,
            prefs_path=prefs_path,
            extra_holidays_path=extra_path,
        )
        is False
    )

    # 10:15 오전 창 내 미발송 AM 브리핑 자동 보완 발송
    assert (
        lh_main.maybe_send_due_briefing(
            state,
            check_res,
            now_dt=datetime(2026, 12, 4, 10, 15, tzinfo=KST),
            state_path=state_path,
            prefs_path=prefs_path,
            extra_holidays_path=extra_path,
        )
        is True
    )
    assert len(sent) == 1
    assert "LH 지적확정측량 브리핑" in sent[0]
    assert "2026-12-04_AM" in state["briefings_sent"]

    # 같은 창 내 재호출 시 중복 발송 없음
    assert (
        lh_main.maybe_send_due_briefing(
            state,
            check_res,
            now_dt=datetime(2026, 12, 4, 10, 45, tzinfo=KST),
            state_path=state_path,
            prefs_path=prefs_path,
            extra_holidays_path=extra_path,
        )
        is False
    )
    assert len(sent) == 1


def test_briefing_long_wait_only_and_2026_12_07_recovery_scenarios(monkeypatch, tmp_path):
    state_path = tmp_path / "lh_state.json"
    prefs_path = tmp_path / "lh_prefs.json"
    extra_path = tmp_path / "holidays_extra.yaml"
    sent = []
    slept = []

    monkeypatch.setenv("TELEGRAM_CHAT_ID", "1001")
    monkeypatch.delenv("IGNORE_DND", raising=False)
    monkeypatch.delenv("IGNORE_QUIET_HOURS", raising=False)
    monkeypatch.setattr("src.lh.state.load_subscribers", lambda mode="prebid": {"1001"})
    monkeypatch.setattr(lh_main, "fetch_pans", lambda **kw: _sample_pans())
    monkeypatch.setattr(lh_main, "fetch_notices", lambda **kw: _sample_notices())
    monkeypatch.setattr(lh_main, "send_message", lambda msg, **kw: sent.append(msg) or True)

    state = load_lh_state(state_path)
    bootstrap_state(state, _sample_pans(), _sample_notices(), "2026-12-06T10:00:00+09:00")
    save_lh_state(state, state_path)

    # 1. 07:38 조기 트리거 + wait_only=True -> 82분(4920초) 대기만 하고 발송 안 함
    wait_times = [
        datetime(2026, 12, 7, 7, 38, tzinfo=KST),
        datetime(2026, 12, 7, 9, 0, tzinfo=KST),
    ]
    ok_wait = lh_main.run_briefing(
        slot_arg="AM",
        wait_only=True,
        now_fn=lambda: wait_times.pop(0),
        sleep_fn=slept.append,
        state_path=state_path,
        prefs_path=prefs_path,
        extra_holidays_path=extra_path,
    )
    assert ok_wait is False
    assert slept == [4920.0]
    assert sent == []

    # 2. 13:38 지연 실행 시 AM 브리핑 정상 보완 발송 ('지연 발송' 표시 포함)
    ok_delayed_am = lh_main.run_briefing(
        slot_arg="AM",
        now_fn=lambda: datetime(2026, 12, 7, 13, 38, tzinfo=KST),
        sleep_fn=slept.append,
        state_path=state_path,
        prefs_path=prefs_path,
        extra_holidays_path=extra_path,
    )
    assert ok_delayed_am is True
    assert "LH 지적확정측량 브리핑" in sent[-1]
    assert "지연 발송" in sent[-1]
    assert "2026-12-07_AM" in load_lh_state(state_path)["briefings_sent"]

    # 3. 17:40에 AM 슬롯 실행 시 이미 PM 시각이므로 건너뜀
    assert (
        lh_main.run_briefing(
            slot_arg="AM",
            now_fn=lambda: datetime(2026, 12, 7, 17, 40, tzinfo=KST),
            state_path=state_path,
            prefs_path=prefs_path,
            extra_holidays_path=extra_path,
        )
        is False
    )

    # 4. 17:39 수시 체크 보완 발송으로 PM 브리핑 발송
    state_pm = load_lh_state(state_path)
    check_res = lh_main.CheckResult(pans=_sample_pans(), notices=_sample_notices())
    assert (
        lh_main.maybe_send_due_briefing(
            state_pm,
            check_res,
            now_dt=datetime(2026, 12, 7, 17, 39, tzinfo=KST),
            state_path=state_path,
            prefs_path=prefs_path,
            extra_holidays_path=extra_path,
        )
        is True
    )
    assert "LH 지적확정측량 브리핑" in sent[-1]
    assert "2026-12-07_PM" in state_pm["briefings_sent"]

    # 5. 18:05 PM 유예 구간에는 보완 발송 허용, 19:05 이후 방해금지로 차단
    state_grace = load_lh_state(state_path)
    state_grace["briefings_sent"].pop("2026-12-07_PM", None)
    assert (
        lh_main.maybe_send_due_briefing(
            state_grace,
            check_res,
            now_dt=datetime(2026, 12, 7, 18, 5, tzinfo=KST),
            state_path=state_path,
            prefs_path=prefs_path,
            extra_holidays_path=extra_path,
        )
        is True
    )
    state_dnd = load_lh_state(state_path)
    state_dnd["briefings_sent"].pop("2026-12-07_PM", None)
    assert (
        lh_main.maybe_send_due_briefing(
            state_dnd,
            check_res,
            now_dt=datetime(2026, 12, 7, 19, 5, tzinfo=KST),
            state_path=state_path,
            prefs_path=prefs_path,
            extra_holidays_path=extra_path,
        )
        is False
    )


def test_lh_commands_and_admin_guard(tmp_path):
    state_path = tmp_path / "lh_state.json"
    prefs_path = tmp_path / "lh_prefs.json"
    extra_path = tmp_path / "holidays_extra.yaml"
    replies = []

    state = load_lh_state(state_path)
    bootstrap_state(state, _sample_pans(), _sample_notices(), "2026-11-30T09:00:00+09:00")
    save_lh_state(state, state_path)

    def send(cid, text):
        replies.append((cid, text))
        return True

    def is_admin(cid):
        return cid == "100"

    now_dt = datetime(2026, 11, 30, 10, 0, tzinfo=KST)
    kwargs = {
        "send_reply": send,
        "admin_checker": is_admin,
        "state_path": state_path,
        "prefs_path": prefs_path,
        "extra_holidays_path": extra_path,
        "now_dt": now_dt,
    }

    handle_lh_command("200", "/lh", "", **kwargs)
    assert "인천계양3 공고" in replies[-1][1]

    handle_lh_command("200", "/lh_open", "", **kwargs)
    assert "접수대기·접수중 공고 (1건)" in replies[-1][1]
    assert "LR3" in replies[-1][1]

    handle_lh_command("200", "/lh_notice", "2", **kwargs)
    assert "최근 공지사항 (2건)" in replies[-1][1]
    assert "시흥하중" not in replies[-1][1]

    handle_lh_command("200", "/lh_result", "계양", **kwargs)
    assert "한양(60%)" in replies[-1][1]

    handle_lh_command("200", "/lh_off", "", **kwargs)
    assert "실시간 알림을 껐습니다" in replies[-1][1]

    handle_lh_command("200", "/briefing_off", "", **kwargs)
    assert "정기 브리핑을 껐습니다" in replies[-1][1]

    # 일반 사용자는 관리자 명령 차단
    handle_lh_command("200", "/lh_status", "", **kwargs)
    assert "관리자 전용" in replies[-1][1]

    handle_lh_command("100", "/lh_status", "", **kwargs)
    assert "LH 지적확정측량 수집 상태" in replies[-1][1]

    handle_lh_command("100", "/lh_preview", "", **kwargs)
    assert "[미리보기]" in replies[-1][1]

    handle_lh_command("100", "/holiday", "add 2027-06-03 임시공휴일", **kwargs)
    assert "공휴일 추가 완료" in replies[-1][1]


def test_update_handler_routes_lh_commands_safely(monkeypatch):
    replies = []
    monkeypatch.setattr(update_handler, "_send_reply", lambda cid, text: replies.append(text) or True)
    monkeypatch.setattr(update_handler, "is_admin", lambda cid: False)

    # 예외가 발생해도 update_handler 전체 루프가 깨지지 않아야 함
    monkeypatch.setattr(
        update_handler,
        "handle_lh_command",
        lambda **kw: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    update_handler._handle_command("200", "/lh")
    assert "오류가 발생했습니다" in replies[-1]

    # /help 에 LH 명령 포함 확인
    update_handler._handle_command("200", "/help")
    assert "/lh_open" in replies[-1]
    assert "/briefing_off" in replies[-1]
