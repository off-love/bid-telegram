from pathlib import Path
import yaml


LH_CHECK_WORKFLOW = Path(".github/workflows/lh_check.yml")
LH_BRIEFING_WORKFLOW = Path(".github/workflows/lh_briefing.yml")
EXTRA_HOLIDAYS = Path("config/holidays_extra.yaml")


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


def test_lh_workflows_sync_before_run_and_only_commit_lh_state():
    for path in (LH_CHECK_WORKFLOW, LH_BRIEFING_WORKFLOW):
        content = path.read_text(encoding="utf-8")
        assert "git pull --rebase" in content
        assert "git add data/lh_state.json" in content
        assert "data/state.json" not in content


def test_extra_holidays_yaml_loads():
    data = _load_yaml(EXTRA_HOLIDAYS)
    assert isinstance(data["holidays"], dict)
    assert isinstance(data["force_send"], list)


def test_lh_check_excludes_night_cron_and_briefing_passes_explicit_slots():
    check_wf = _load_yaml(LH_CHECK_WORKFLOW)
    check_on = check_wf.get("on") or check_wf.get(True)
    for entry in check_on["schedule"]:
        hour_field = entry["cron"].split()[1]
        assert "12-21" not in hour_field

    brief_content = LH_BRIEFING_WORKFLOW.read_text(encoding="utf-8")
    assert "--slot AM" in brief_content
    assert "--slot PM" in brief_content
    assert "--with-briefing-catchup" in Path(".github/workflows/lh_check.yml").read_text(encoding="utf-8")
