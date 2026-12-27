#!/usr/bin/env python3
"""No scheduled lane here reads Open WebUI (homelab#3256).

Open WebUI is being shut down. A daily check of its chat export would then
open an alert issue every day about a service that is gone on purpose.

    python3 -m pytest tests/test_no_open_webui_lane.py -q
"""
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent


def test_no_scheduled_workflow_reads_open_webui():
    scheduled = {}
    for f in (ROOT / ".github" / "workflows").glob("*.y*ml"):
        text = f.read_text()
        # PyYAML reads the key `on` as True
        if "schedule" in (yaml.safe_load(text).get(True) or {}):
            scheduled[f.name] = "owui" in text.lower() or "open-webui" in text.lower()
    assert scheduled, "no scheduled workflow found: the test would pass vacuously"
    assert [n for n, reads in scheduled.items() if reads] == []


def test_the_upgrade_probe_that_shares_the_issue_tool_is_kept():
    probe = (ROOT / ".github" / "workflows" / "toolcall-probe-on-upgrade.yaml").read_text()
    assert "bin/rolling-issue.py" in probe and (ROOT / "bin" / "rolling-issue.py").exists()
