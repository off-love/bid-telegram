from pathlib import Path
import yaml


LH_CHECK_WORKFLOW = Path(".github/workflows/lh_check.yml")
LH_BRIEFING_WORKFLOW = Path(".github/workflows/lh_briefing.yml")
EXTRA_HOLIDAYS = Path("config/holidays_extra.yaml")
BUSINESS_HOURS = Path("config/business_hours.yaml")


def _load_yaml(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def test_lh_workflows_valid_yaml_and_isolated_concurrency():
    check_wf = _load_yaml(LH_CHECK_WORKFLOW)
    brief_wf = _load_yaml(LH_BRIEFING_WORKFLOW)
    g2b_wf = _load_yaml(Path(".github/workflows/check_notices.yml"))

    assert check_wf["concurrency"]["group"] == "lh-notice-check"
    assert brief_wf["concurrency"]["group"] == "lh-notice-briefing"
    assert check_wf["concurrency"]["group"] != g2b_wf["concurrency"]["group"]
    assert brief_wf["concurrency"]["group"] != g2b_wf["concurrency"]["group"]


def test_lh_workflows_avoid_g2b_and_peak_minutes():
    check_wf = _load_yaml(LH_CHECK_WORKFLOW)
    brief_wf = _load_yaml(LH_BRIEFING_WORKFLOW)

    # PyYAML parses `on` as boolean True
    check_on = check_wf.get("on") or check_wf.get(True)
    brief_on = brief_wf.get("on") or brief_wf.get(True)

    forbidden_minutes = {"0", "00", "7", "07", "11", "15", "30", "37", "41", "45"}
    for entry in check_on["schedule"] + brief_on["schedule"]:
        minute_field = entry["cron"].split()[0]
        for token in minute_field.split(","):
            assert token not in forbidden_minutes


def test_lh_workflows_sync_before_run_and_only_commit_lh_files():
    for path in (LH_CHECK_WORKFLOW, LH_BRIEFING_WORKFLOW):
        content = path.read_text(encoding="utf-8")
        assert "git pull --rebase" in content
        assert "git add data/lh_state.json" in content
        assert "git add data/pending_lh.json" in content
        assert "data/state.json" not in content
        assert "data/pending_g2b.json" not in content


def test_extra_holidays_and_business_hours_yaml_load():
    extra = _load_yaml(EXTRA_HOLIDAYS)
    assert isinstance(extra["holidays"], dict)
    assert isinstance(extra["force_send"], list)

    biz = _load_yaml(BUSINESS_HOURS)
    assert biz["start"] == "09:00"
    assert biz["end"] == "18:00"


def test_lh_check_and_briefing_schedule_and_two_phase_wait():
    check_wf = _load_yaml(LH_CHECK_WORKFLOW)
    check_on = check_wf.get("on") or check_wf.get(True)
    check_crons = [entry["cron"] for entry in check_on["schedule"]]
    assert "23,53 0-8 * * 1-5" in check_crons
    assert "4 0 * * 1-5" in check_crons
    assert "8,38,48 8 * * 1-5" in check_crons
    assert "4,38 7 * * 1-5" in check_crons
    assert "23 11,14,17,20,23 * * *" in check_crons
    assert "23 2,5,8 * * 0,6" in check_crons

    brief_content = LH_BRIEFING_WORKFLOW.read_text(encoding="utf-8")
    assert "--slot AM" in brief_content
    assert "--slot PM" in brief_content
    assert "--wait-only" in brief_content
    assert "--force-send" in brief_content
    assert "--with-briefing-catchup" in LH_CHECK_WORKFLOW.read_text(encoding="utf-8")


def test_lh_briefing_early_triggers_cover_cron_delay():
    brief_wf = _load_yaml(LH_BRIEFING_WORKFLOW)
    brief_on = brief_wf.get("on") or brief_wf.get(True)
    crons = [entry["cron"] for entry in brief_on["schedule"]]
    assert "22 19,20,21,22,23 * * 0-4" in crons
    assert "22 2,3,4,5,6,7,8 * * 1-5" in crons
    assert "52 1 * * 1-5" in crons
    assert brief_wf["jobs"]["send-lh-briefing"]["timeout-minutes"] >= 340


def test_telegram_retries_on_server_error(monkeypatch):
    import src.telegram_bot as tb

    calls = []

    class R:
        def __init__(self, code, body):
            self.status_code, self._b = code, body

        def json(self):
            return self._b

    seq = [R(502, {"ok": False}), R(200, {"ok": True, "result": {}})]
    monkeypatch.setattr(tb.requests, "post", lambda *a, **k: calls.append(1) or seq.pop(0))
    monkeypatch.setattr(tb.time, "sleep", lambda s: None)
    data, err = tb._send_with_retry("u", {})
    assert err is None and len(calls) == 2


def test_telegram_html_parse_error_falls_back_to_plain(monkeypatch):
    import src.telegram_bot as tb

    payloads = []

    class R:
        def __init__(self, code, body):
            self.status_code, self._b = code, body

        def json(self):
            return self._b

    seq = [R(400, {"ok": False, "description": "Bad Request: can't parse entities"}), R(200, {"ok": True})]
    monkeypatch.setattr(tb.requests, "post", lambda url, json=None, **k: payloads.append(json) or seq.pop(0))
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "x")
    assert tb.send_message("<b>A &amp; B</b>", chat_id="1") is True
    assert payloads[-1]["text"] == "A & B" and "parse_mode" not in payloads[-1]
