from pathlib import Path
import yaml


WORKFLOW = Path(".github/workflows/check_notices.yml")


def test_workflow_avoids_bidtalk_minutes_peak_minutes_and_quiet_hours():
    content = WORKFLOW.read_text(encoding="utf-8")
    data = yaml.safe_load(content)
    on_block = data.get("on") or data.get(True)

    assert "*/30" not in content
    assert "cron: '7 " not in content
    assert "cron: '37 " not in content

    # KST 22:00~07:59 (UTC 13:00~22:59) 야간 cron이 없어야 함
    for entry in on_block["schedule"]:
        parts = entry["cron"].split()
        minute_tokens = parts[0].split(",")
        hour_field = parts[1]
        assert set(minute_tokens).issubset({"11", "41"})
        assert "13" not in hour_field.split("-")
        assert "15-21" not in hour_field
        assert "1-13" not in hour_field


def test_workflow_runs_prebid_on_every_run_and_retries_push():
    content = WORKFLOW.read_text(encoding="utf-8")

    assert "RUN_PREBID=1" in content
    assert "RUN_PREBID=0" not in content
    assert "ignore_quiet_hours" in content
    assert "lookback_hours" in content
    assert "actions: write" in content
    assert "src.utils.gh_dispatch" in content
    assert "git pull --rebase" in content
    assert "for i in 1 2 3" in content
