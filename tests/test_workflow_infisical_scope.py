#!/usr/bin/env python3
"""Every Infisical fetch in the workflows is scoped (homelab#2552, #2608).

Infisical/secrets-action with no `secret-name` exports every secret under
`secret-path` into the job env. model-sweep.yaml's analyze job fetched
`secret-path: /` that way, so the whole homelab-bz-gt/prod store sat in
the env of a job in a PUBLIC repo, and every secret's name printed in the
step's env dump (run 48244397722). It reads three of them.

Allowed: one named secret per step, or a whole fetch of a folder listed in
homelab policy/infisical-scoped-folders.yaml (only /ci/cicd-app) with
`include-imports: false`.

    python3 -m pytest tests/test_workflow_infisical_scope.py -q
"""
from pathlib import Path

import pytest
import yaml

WF = Path(__file__).resolve().parent.parent / ".github" / "workflows"
SCOPED_FOLDERS = {"/ci/cicd-app"}


def infisical_steps():
    for f in sorted(WF.glob("*.y*ml")):
        doc = yaml.safe_load(f.read_text())
        for job_name, job in (doc.get("jobs") or {}).items():
            for i, step in enumerate(job.get("steps") or []):
                if str(step.get("uses", "")).startswith("Infisical/secrets-action"):
                    yield f"{f.name}:{job_name}:{step.get('name', i)}", step.get("with") or {}


STEPS = list(infisical_steps())


def test_there_are_steps_to_check():
    assert STEPS, "no Infisical steps found: the test would pass vacuously"


@pytest.mark.parametrize("where,w", STEPS, ids=[s[0] for s in STEPS])
def test_each_fetch_is_one_secret_or_a_scoped_folder(where, w):
    assert not w.get("recursive"), f"{where}: recursive fetch"
    if w.get("secret-name"):
        return
    path = str(w.get("secret-path", "/")).rstrip("/") or "/"
    assert path in SCOPED_FOLDERS, f"{where}: fetches all of {path} with no secret-name"
    assert w.get("include-imports") is False, f"{where}: scoped folder needs include-imports: false"
