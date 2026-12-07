from pathlib import Path
import yaml


WORKFLOW = Path(".github/workflows/check_notices.yml")


def test_workflow_avoids_bidtalk_minutes_peak_minutes_and_uses_dnd_schedule():
    content = WORKFLOW.read_text(encoding="utf-8")
    data = yaml.safe_load(content)
    on_block = data.get("on") or data.get(True)

    assert "*/30" not in content
    assert "cron: '7 " not in content
    assert "cron: '37 " not in content

    crons = [entry["cron"] for entry in on_block["schedule"]]
    assert "11,41 0-8 * * 1-5" in crons
    assert "11 11,14,17,20,23 * * *" in crons
    assert "11 2,5,8 * * 0,6" in crons

    for cron_expr in crons:
        minute_tokens = cron_expr.split()[0].split(",")
        assert set(minute_tokens).issubset({"11", "41"})


def test_workflow_runs_prebid_on_every_run_and_isolates_g2b_commits():
    content = WORKFLOW.read_text(encoding="utf-8")

    assert "RUN_PREBID=1" in content
    assert "RUN_PREBID=0" not in content
    assert "ignore_quiet_hours" in content
    assert "IGNORE_DND=1" in content
    assert "lookback_hours" in content
    assert "actions: write" in content
    assert "src.utils.gh_dispatch" in content
    assert "data/pending_g2b.json" in content
    assert "data/lh_state.json" not in content
    assert "data/pending_lh.json" not in content
    assert "git pull --rebase" in content
    assert "for i in 1 2 3" in content
