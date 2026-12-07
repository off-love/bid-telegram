import pytest

from src import main as main_module
from src.core.models import (
    AlertProfile,
    BidNotice,
    BidType,
    GlobalSettings,
    KeywordConfig,
    PreBidNotice,
)
from src.storage.state_manager import is_notified


def _profile() -> AlertProfile:
    return AlertProfile(
        name="지적측량 용역",
        bid_types=[BidType.SERVICE],
        keywords=KeywordConfig(or_keywords=["측량"], exclude=["취소공고"]),
    )


def _settings() -> GlobalSettings:
    return GlobalSettings(query_buffer_hours=1, max_results_per_page=999)


def _prebid_notice() -> PreBidNotice:
    return PreBidNotice(
        prcure_no="R26BD0001",
        prcure_nm="지적측량 사전규격",
        ntce_instt_nm="서울특별시",
        rcpt_dt="2026-04-30 10:00:00",
        opnn_reg_clse_dt="2026-05-07 18:00:00",
        asign_bdgt_amt=100_000_000,
        dtl_url="https://example.com/prebid",
        bid_type=BidType.SERVICE,
    )


def _bid_notice() -> BidNotice:
    return BidNotice(
        bid_ntce_no="R26BK0001",
        bid_ntce_ord="000",
        bid_ntce_nm="지적측량 입찰공고",
        ntce_instt_nm="서울특별시",
        dmin_instt_nm="서울특별시",
        bid_ntce_dt="2026-04-30 10:00:00",
        bid_clse_dt="2026-05-07 18:00:00",
        presmpt_prce=100_000_000,
        dtl_url="https://example.com/bid",
        bid_type=BidType.SERVICE,
    )


def test_process_profile_sends_prebid_and_bid(monkeypatch):
    state = {"notified_bids": {}, "notified_prebids": {}}
    captured = {"prebid": [], "bid": [], "messages": []}

    def fake_fetch_prebid(**kwargs):
        captured["prebid"].append(kwargs)
        return [_prebid_notice()]

    def fake_fetch_bid(**kwargs):
        captured["bid"].append(kwargs)
        return [_bid_notice()]

    def fake_send(message, **kwargs):
        captured["messages"].append(message)
        return True

    monkeypatch.setattr(main_module, "fetch_prebid_notices", fake_fetch_prebid)
    monkeypatch.setattr(main_module, "fetch_bid_notices", fake_fetch_bid)
    monkeypatch.setattr(main_module, "load_subscribers", lambda mode="prebid": {"1001"})
    monkeypatch.setattr(main_module, "send_message", fake_send)

    result = main_module.process_profile(
        _profile(),
        _settings(),
        state,
        "202604301000",
        "202604301100",
    )

    assert result.prebid_count == 1
    assert result.bid_count == 1
    assert result.had_failures is False
    assert captured["prebid"][0]["inqry_bgn_dt"] == "202604301000"
    assert captured["bid"][0]["inqry_end_dt"] == "202604301100"
    assert any("사전규격" in msg for msg in captured["messages"])
    assert any("입찰공고" in msg for msg in captured["messages"])
    assert is_notified(state, "R26BD0001", "prebid") is True
    assert is_notified(state, "R26BK0001-000", "bid") is True


def test_process_profile_skips_prebid_when_disabled(monkeypatch):
    state = {"notified_bids": {}, "notified_prebids": {}}
    captured = {"bid": []}

    def fail_fetch_prebid(**kwargs):
        raise AssertionError("사전규격 API는 호출되면 안 됩니다.")

    def fake_fetch_bid(**kwargs):
        captured["bid"].append(kwargs)
        return [_bid_notice()]

    monkeypatch.setattr(main_module, "fetch_prebid_notices", fail_fetch_prebid)
    monkeypatch.setattr(main_module, "fetch_bid_notices", fake_fetch_bid)
    monkeypatch.setattr(main_module, "load_subscribers", lambda mode="prebid": {"1001"})
    monkeypatch.setattr(main_module, "send_message", lambda *args, **kwargs: True)

    result = main_module.process_profile(
        _profile(),
        _settings(),
        state,
        "202604301000",
        "202604301100",
        run_prebid=False,
    )

    assert result.prebid_count == 0
    assert result.bid_count == 1
    assert captured["bid"][0]["inqry_bgn_dt"] == "202604301000"
    assert is_notified(state, "R26BK0001-000", "bid") is True


def test_process_profile_does_not_mark_failed_delivery(monkeypatch):
    state = {"notified_bids": {}, "notified_prebids": {}}

    monkeypatch.setattr(main_module, "fetch_prebid_notices", lambda **kwargs: [])
    monkeypatch.setattr(main_module, "fetch_bid_notices", lambda **kwargs: [_bid_notice()])
    monkeypatch.setattr(main_module, "load_subscribers", lambda mode="prebid": {"1001"})
    monkeypatch.setattr(main_module, "send_message", lambda *args, **kwargs: False)

    result = main_module.process_profile(
        _profile(),
        _settings(),
        state,
        "202604301000",
        "202604301100",
    )

    assert result.bid_count == 0
    assert result.had_failures is True
    assert is_notified(state, "R26BK0001-000", "bid") is False


def test_should_run_prebid_respects_env(monkeypatch):
    monkeypatch.delenv("RUN_PREBID", raising=False)
    assert main_module.should_run_prebid() is True

    monkeypatch.setenv("RUN_PREBID", "0")
    assert main_module.should_run_prebid() is False

    monkeypatch.setenv("RUN_PREBID", "1")
    assert main_module.should_run_prebid() is True


def test_main_keeps_last_check_when_profile_failed(monkeypatch):
    profile = _profile()
    settings = _settings()
    state = {
        "last_check": "2026-04-30T10:00:00+09:00",
        "notified_bids": {},
        "notified_prebids": {},
    }
    update_called = False
    save_called = False

    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "token")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "1001")
    monkeypatch.setenv("G2B_API_KEY", "api-key")
    monkeypatch.setattr(main_module, "get_active_dnd_reason", lambda *args, **kwargs: None)
    monkeypatch.setattr(main_module, "load_profiles", lambda: ([profile], settings))
    monkeypatch.setattr(main_module, "load_state", lambda: state)
    monkeypatch.setattr(main_module, "cleanup_old_records", lambda current_state: 0)
    monkeypatch.setattr(
        main_module,
        "process_profile",
        lambda *args, **kwargs: main_module.ProfileProcessResult(had_failures=True),
    )

    def fake_update_last_check(current_state):
        nonlocal update_called
        update_called = True
        current_state["last_check"] = "SHOULD_NOT_CHANGE"

    def fake_save_state(current_state):
        nonlocal save_called
        save_called = True

    monkeypatch.setattr(main_module, "update_last_check", fake_update_last_check)
    monkeypatch.setattr(main_module, "save_state", fake_save_state)

    with pytest.raises(SystemExit):
        main_module.main()

    assert update_called is False
    assert save_called is True
    assert state["last_check"] == "2026-04-30T10:00:00+09:00"


def test_optimize_search_keywords_reduces_redundant_superset_queries():
    assert main_module._optimize_search_keywords(
        ["지적측량", "확정측량", "측량", "지적확정측량", "측량"]
    ) == ["측량"]


def test_main_preserves_prebid_checkpoint_when_run_prebid_disabled(monkeypatch):
    profile = _profile()
    settings = _settings()
    state = {
        "last_check": "2026-04-30T10:00:00+09:00",
        "notified_bids": {},
        "notified_prebids": {},
    }

    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "token")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "1001")
    monkeypatch.setenv("G2B_API_KEY", "api-key")
    monkeypatch.setenv("RUN_PREBID", "0")
    monkeypatch.setattr(main_module, "get_active_dnd_reason", lambda *args, **kwargs: None)
    monkeypatch.setattr(main_module, "load_profiles", lambda: ([profile], settings))
    monkeypatch.setattr(main_module, "load_state", lambda: state)
    monkeypatch.setattr(main_module, "cleanup_old_records", lambda current_state: 0)
    monkeypatch.setattr(
        main_module,
        "process_profile",
        lambda *args, **kwargs: main_module.ProfileProcessResult(bid_count=1),
    )
    monkeypatch.setattr(main_module, "save_state", lambda current_state: None)

    main_module.main()

    assert state["last_check_prebid"] == "2026-04-30T10:00:00+09:00"
    assert state["last_check_bid"] != "2026-04-30T10:00:00+09:00"


def test_main_updates_bid_checkpoint_independently_when_only_prebid_fails(monkeypatch):
    profile = _profile()
    settings = _settings()
    state = {
        "last_check": "2026-04-30T10:00:00+09:00",
        "last_check_bid": "2026-04-30T10:00:00+09:00",
        "last_check_prebid": "2026-04-30T09:00:00+09:00",
        "notified_bids": {},
        "notified_prebids": {},
    }

    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "token")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "1001")
    monkeypatch.setenv("G2B_API_KEY", "api-key")
    monkeypatch.delenv("RUN_PREBID", raising=False)
    monkeypatch.setattr(main_module, "get_active_dnd_reason", lambda *args, **kwargs: None)
    monkeypatch.setattr(main_module, "load_profiles", lambda: ([profile], settings))
    monkeypatch.setattr(main_module, "load_state", lambda: state)
    monkeypatch.setattr(main_module, "cleanup_old_records", lambda current_state: 0)
    monkeypatch.setattr(
        main_module,
        "process_profile",
        lambda *args, **kwargs: main_module.ProfileProcessResult(
            bid_count=1,
            had_failures=True,
            prebid_failed=True,
        ),
    )
    monkeypatch.setattr(main_module, "save_state", lambda current_state: None)

    with pytest.raises(SystemExit):
        main_module.main()

    assert state["last_check_prebid"] == "2026-04-30T09:00:00+09:00"
    assert state["last_check_bid"] != "2026-04-30T10:00:00+09:00"


def test_main_defers_during_dnd_and_delivers_in_business_hours(monkeypatch, tmp_path):
    from src.storage import pending_queue

    queue_path = tmp_path / "pending_g2b.json"
    monkeypatch.setitem(pending_queue.DEFAULT_QUEUE_PATHS, "g2b", queue_path)

    profile = _profile()
    settings = _settings()
    state = {
        "last_check": "2026-12-07T17:30:00+09:00",
        "notified_bids": {},
        "notified_prebids": {},
    }
    sent = []

    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "token")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "1001")
    monkeypatch.setenv("G2B_API_KEY", "api-key")
    monkeypatch.delenv("RUN_PREBID", raising=False)
    monkeypatch.setattr(main_module, "load_profiles", lambda: ([profile], settings))
    monkeypatch.setattr(main_module, "load_state", lambda: state)
    monkeypatch.setattr(main_module, "save_state", lambda current_state: None)
    monkeypatch.setattr(main_module, "cleanup_old_records", lambda current_state: 0)
    monkeypatch.setattr(main_module, "_collect_subscribers", lambda: {"1001"})
    monkeypatch.setattr(
        main_module,
        "_send_to_subscribers",
        lambda msg, subs: sent.append(msg) or (True, False),
    )

    bid = BidNotice(
        bid_ntce_no="R26BK99999999",
        bid_ntce_ord="000",
        bid_ntce_nm="야간 등록 지적확정측량 용역",
        ntce_instt_nm="조달청",
        dmin_instt_nm="테스트기관",
        bid_ntce_dt="2026-12-07 22:30:00",
        bid_clse_dt="2026-12-15 10:00:00",
        presmpt_prce=100_000_000,
        dtl_url="https://example.com/bid/1",
        bid_type=BidType.SERVICE,
    )
    monkeypatch.setattr(main_module, "fetch_prebid_notices", lambda **kw: [])
    monkeypatch.setattr(main_module, "fetch_bid_notices", lambda **kw: [bid])

    # 1. 방해금지 시간대: 발송 없이 pending_g2b.json 에 저장
    monkeypatch.setattr(
        main_module,
        "get_active_dnd_reason",
        lambda *args, **kwargs: "업무시간 외(업무시간 09:00~18:00)",
    )
    main_module.main()
    assert sent == []
    assert "R26BK99999999-000" in state["notified_bids"]
    assert len(pending_queue.pending_items("g2b", path=queue_path)) == 1

    # 2. 업무시간 전환: 대기열 발송 후 대기열 비움
    monkeypatch.setattr(main_module, "fetch_bid_notices", lambda **kw: [])
    monkeypatch.setattr(main_module, "get_active_dnd_reason", lambda *args, **kwargs: None)
    main_module.main()
    assert len(sent) == 2
    assert "방해금지 시간 접수 알림" in sent[0]
    assert "야간 등록" in sent[1]
    assert "테스트기관" in sent[1]
    assert pending_queue.pending_items("g2b", path=queue_path) == []


def test_send_to_subscribers_cleans_blocked_ids_without_hard_failure(monkeypatch):
    from src.core.models import BroadcastResult

    removed = []
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "admin")
    monkeypatch.setattr(
        main_module,
        "remove_subscriber",
        lambda chat_id, mode="prebid": removed.append(chat_id) or True,
    )
    monkeypatch.setattr(
        main_module,
        "broadcast_message",
        lambda msg, subs, mode="prebid": BroadcastResult(
            total=2,
            success_count=1,
            fail_count=1,
            blocked_ids=["blocked-user"],
        ),
    )

    subs = {"admin", "blocked-user"}
    ok, hard_fail = main_module._send_to_subscribers("hello", subs)

    assert ok is True
    assert hard_fail is False
    assert removed == ["blocked-user"]
    assert subs == {"admin"}


def test_apply_lookback_floor_extends_begin_range(monkeypatch):
    from datetime import datetime
    from src.utils.time_utils import KST

    monkeypatch.setattr(main_module, "now_kst", lambda: datetime(2026, 12, 4, 18, 0, tzinfo=KST))
    assert main_module._apply_lookback_floor("202612030630", 0) == "202612030630"
    assert main_module._apply_lookback_floor("202612030630", 72) == "202612011800"
    assert main_module._apply_lookback_floor("202612011200", 24) == "202612011200"
