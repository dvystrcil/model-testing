#!/usr/bin/env python3
"""A sweep makes one report, on the local model (homelab#3256).

The second, Claude report went through Open WebUI, which is being shut down.
Left in place, that step fails quietly on every sweep and each delivery
carries a stub instead of a report.

    python3 -m pytest tests/test_sweep_one_report.py -q
"""
import json
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
SWEEP = ROOT / ".github" / "workflows" / "model-sweep.yaml"


def steps():
    doc = yaml.safe_load(SWEEP.read_text())
    return [s for job in doc["jobs"].values() for s in job.get("steps") or []]


def test_the_sweep_does_not_use_open_webui():
    used = [s.get("name") for s in steps()
            if any(w in json.dumps(s).lower() for w in ("owui", "open-webui", "claude"))]
    assert used == []


def test_the_local_report_is_still_made_uploaded_and_sent():
    by = {s.get("name", ""): s for s in steps()}
    assert any(n.startswith("Analyze results (local") for n in by)
    assert "report.md" in by["Upload reports as artifact"]["with"]["path"].split()
    assert "report: $report}" in by["Notify n8n sweep-complete webhook"]["run"]


def test_an_undelivered_sweep_carries_the_one_report(tmp_path):
    (tmp_path / "r.md").write_text("LOCAL " + "x" * 50000)
    p = subprocess.run([sys.executable, ROOT / "benchmarks" / "sweep_delivery.py", "body", "--run-id", "1",
                        "--run-url", "u", "--outcome", "orphan", "--report", tmp_path / "r.md"],
                       capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
    assert "Claude" not in p.stdout
    assert len(p.stdout) > 50000, "one report has the whole issue body to itself"
