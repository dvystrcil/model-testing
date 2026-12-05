#!/usr/bin/env python3
"""Tests for cad_replay_score.py's lane mode (homelab#2815).

`--lane submit` hands every unscored script to the cluster batch lane
(homelab bin/gpu-batch-submit.py cad-replay) and returns; `--lane collect`
scores the finished job dirs on the work share with the same parsers as the
docker path, and leaves the unfinished ones for the next collect. No cluster,
no FreeCAD: the submitter is a fake script and the job dirs are canned.

    python3 -m pytest tests/test_cad_replay_lane.py -q
"""

import hashlib
import json
import os
import stat
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "benchmarks"))
import cad_replay_score  # noqa: E402

PAYLOAD = "cad_replay_cyd_media_remote_channel_fit"
SPEC = json.loads((ROOT / "benchmarks" / "payloads" / f"{PAYLOAD}.json").read_text())
REPORT = SPEC["expected"]["report"]
STLS = SPEC["expected"]["stls"]

FAKE_SUBMIT = """#!/usr/bin/env python3
import json, os, sys
calls = os.environ["FAKE_CALLS"]
with open(calls, "a") as f:
    f.write(json.dumps(sys.argv[1:]) + "\\n")
if os.environ.get("FAKE_FAIL"):
    sys.stderr.write("gpu-batch-submit: --vt350-sha nope is not a commit\\n")
    sys.exit(1)
n = sum(1 for _ in open(calls))
print(f"submitted kbmount-fc-20261205t120000-{n:04x}  (cad-replay: ...)")
print("  job dir     /mnt/x")
"""


def row(*scripts, model="m1"):
    runs = [{"outcome": "edited", "script": s, "script_sha256": hashlib.sha256(s.encode()).hexdigest(), "diff": None}
            for s in scripts]
    return {"type": "cad_replay", "payload": PAYLOAD, "model": model, "mode": "single_shot",
            "ts": "2026-12-05T10:00:00Z", "cad_replay": {"runs": runs}}


@pytest.fixture
def lane(tmp_path):
    sub = tmp_path / "gpu-batch-submit.py"
    sub.write_text(FAKE_SUBMIT)
    sub.chmod(sub.stat().st_mode | stat.S_IEXEC)
    work = tmp_path / "work"
    work.mkdir()
    jsonl = tmp_path / "sweep.jsonl"
    os.environ["FAKE_CALLS"] = str(tmp_path / "calls.jsonl")
    os.environ.pop("FAKE_FAIL", None)

    def args(mode, **kw):
        base = dict(jsonl=[str(jsonl)], reference=None, out=str(tmp_path / "out"), vt350="~/Code/vt350",
                    cyd="~/Code/cyd-media-remote", freecad_image="x", orca_image="y", memory="10g", timeout=1800,
                    no_slice=False, lane=mode, submit=str(sub), work_root=str(work), lane_memory="10Gi")
        base.update(kw)
        return SimpleNamespace(**base)

    def calls():
        p = tmp_path / "calls.jsonl"
        return [json.loads(l) for l in p.read_text().splitlines()] if p.exists() else []

    return SimpleNamespace(tmp=tmp_path, work=work, jsonl=jsonl, args=args, calls=calls)


def finish(work: Path, job: str, report=None, slice_text="slice-check: OK\nslice-check exit 0\n", stls=STLS,
           state="succeeded", fc_state="succeeded", fc_rc=0):
    jd = work / job
    (jd / "out").mkdir(parents=True, exist_ok=True)
    (jd / "freecad").mkdir(exist_ok=True)
    (jd / "freecad" / "status.json").write_text(json.dumps({
        "state": fc_state, "steps": [{"name": "freecad", "returncode": fc_rc,
                                      "started": "2026-12-05T10:00:00+00:00",
                                      "finished": "2026-12-05T10:01:17+00:00"}]}))
    if report is not None:
        (jd / "out" / REPORT).write_text(report)
    for s in stls:
        (jd / "out" / s).write_text("solid\n")
    if slice_text is not None:
        (jd / "slice.log").write_text(slice_text)
    (jd / "status.json").write_text(json.dumps({"id": job, "state": state}))


OK_REPORT = "ok    a\nok    b\nRESULT OK 2\n"


def ledger(lane) -> dict:
    return json.loads((lane.tmp / "out" / "lane-jobs.json").read_text())


def test_submit_hands_each_unscored_script_to_the_lane(lane):
    lane.jsonl.write_text(json.dumps(row("print(1)\n", "print(2)\n")) + "\n")
    assert cad_replay_score.cmd_score(lane.args("submit")) == 0
    c = lane.calls()
    assert len(c) == 2
    a = c[0]
    assert a[0] == "cad-replay"
    for flag, want in (("--payload-script", "cad/kbmount_fc.py"), ("--report", REPORT),
                       ("--src-sha", SPEC["repos"]["cyd-media-remote"]["commit"]),
                       ("--vt350-sha", SPEC["repos"]["vt350"]["commit"]), ("--memory", "10Gi")):
        assert a[a.index(flag) + 1] == want, flag
    assert [a[i + 1] for i, x in enumerate(a) if x == "--stl"] == STLS
    overlay = Path(a[a.index("--overlay-file") + 1])
    assert overlay.read_text() == "print(1)\n"
    assert len(ledger(lane)) == 2


def test_submit_twice_does_not_resubmit(lane):
    lane.jsonl.write_text(json.dumps(row("print(1)\n")) + "\n")
    cad_replay_score.cmd_score(lane.args("submit"))
    cad_replay_score.cmd_score(lane.args("submit"))
    assert len(lane.calls()) == 1


def test_same_script_twice_is_one_job(lane):
    lane.jsonl.write_text(json.dumps(row("print(1)\n", "print(1)\n")) + "\n")
    cad_replay_score.cmd_score(lane.args("submit"))
    assert len(lane.calls()) == 1


def test_no_slice_submits_without_stls(lane):
    lane.jsonl.write_text(json.dumps(row("print(1)\n")) + "\n")
    cad_replay_score.cmd_score(lane.args("submit", no_slice=True))
    assert "--stl" not in lane.calls()[0]


def test_a_failed_submit_stops_and_says_so(lane, capsys):
    lane.jsonl.write_text(json.dumps(row("print(1)\n")) + "\n")
    os.environ["FAKE_FAIL"] = "1"
    assert cad_replay_score.cmd_score(lane.args("submit")) == 1
    assert "not a commit" in capsys.readouterr().err


def test_collect_scores_a_finished_job_like_the_docker_path(lane):
    lane.jsonl.write_text(json.dumps(row("print(1)\n")) + "\n")
    cad_replay_score.cmd_score(lane.args("submit"))
    job, = ledger(lane).values()
    finish(lane.work, job, report=OK_REPORT)
    assert cad_replay_score.cmd_score(lane.args("collect")) == 0
    s = json.loads((lane.tmp / "out" / "scores.jsonl").read_text().splitlines()[0])
    assert (s["result"], s["checks_ok"], s["checks_fail"], s["slice_ok"]) == ("OK", 2, 0, True)
    assert s["freecad_rc"] == 0 and s["freecad_seconds"] == 77.0
    assert s["checks_ok_ref"] == SPEC["expected"]["checks_ok"]
    assert s["lane_job"] == job
    assert (lane.tmp / "out" / "summary.md").exists()


def test_collect_caches_so_a_rerun_needs_no_job_dir(lane):
    lane.jsonl.write_text(json.dumps(row("print(1)\n")) + "\n")
    cad_replay_score.cmd_score(lane.args("submit"))
    job, = ledger(lane).values()
    finish(lane.work, job, report=OK_REPORT)
    cad_replay_score.cmd_score(lane.args("collect"))
    import shutil
    shutil.rmtree(lane.work / job)
    assert cad_replay_score.cmd_score(lane.args("collect")) == 0


def test_collect_with_unfinished_jobs_reports_pending_and_writes_no_summary(lane, capsys):
    lane.jsonl.write_text(json.dumps(row("print(1)\n", "print(2)\n")) + "\n")
    cad_replay_score.cmd_score(lane.args("submit"))
    first = list(ledger(lane).values())[0]
    finish(lane.work, first, report=OK_REPORT)
    assert cad_replay_score.cmd_score(lane.args("collect")) == 2
    assert "1 still running" in capsys.readouterr().err
    assert not (lane.tmp / "out" / "summary.md").exists()


def test_collect_a_failed_check(lane):
    lane.jsonl.write_text(json.dumps(row("print(1)\n")) + "\n")
    cad_replay_score.cmd_score(lane.args("submit"))
    job, = ledger(lane).values()
    finish(lane.work, job, report="ok    a\nFAIL  b: short\nRESULT FAIL 1\n", state="failed", fc_state="failed",
           fc_rc=1)
    cad_replay_score.cmd_score(lane.args("collect"))
    s = json.loads((lane.tmp / "out" / "scores.jsonl").read_text())
    assert (s["result"], s["checks_ok"], s["failed"]) == ("FAIL", 1, ["b: short"])


def test_collect_missing_stls(lane):
    lane.jsonl.write_text(json.dumps(row("print(1)\n")) + "\n")
    cad_replay_score.cmd_score(lane.args("submit"))
    job, = ledger(lane).values()
    finish(lane.work, job, report=OK_REPORT, stls=STLS[:1],
           slice_text=f"slice-check: SKIPPED: FreeCAD wrote no {STLS[1]}\n", state="failed")
    cad_replay_score.cmd_score(lane.args("collect"))
    s = json.loads((lane.tmp / "out" / "scores.jsonl").read_text())
    assert s["slice_ok"] is False
    assert s["slice_note"] == f"missing {STLS[1]}"


def test_collect_a_crash_that_left_no_report_and_no_rc(lane):
    lane.jsonl.write_text(json.dumps(row("print(1)\n")) + "\n")
    cad_replay_score.cmd_score(lane.args("submit"))
    job, = ledger(lane).values()
    finish(lane.work, job, report=None, stls=(), slice_text=None, state="failed", fc_state="failed", fc_rc=1)
    cad_replay_score.cmd_score(lane.args("collect"))
    s = json.loads((lane.tmp / "out" / "scores.jsonl").read_text())
    assert s["result"] == "CRASH"


def test_not_run_rows_need_no_lane(lane):
    r = row("print(1)\n")
    r["cad_replay"]["runs"][0]["outcome"] = "syntax_error"
    lane.jsonl.write_text(json.dumps(r) + "\n")
    assert cad_replay_score.cmd_score(lane.args("submit")) == 0
    assert lane.calls() == []
    assert cad_replay_score.cmd_score(lane.args("collect")) == 0
