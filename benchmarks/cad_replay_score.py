#!/usr/bin/env python3
"""Score cad_replay scripts in the gpu-batch FreeCAD and Orca images (model-testing#193).

run_benchmark.py records each model's edited script in its JSONL row; the
sweep runner has no FreeCAD. This runs every recorded script headless in the
same image the cluster batch lane uses (gpu-batch-freecad), slices the STLs it
writes in gpu-batch-orcaslicer with vt350's slice-check.py, and scores each
run on the four AC2 criteria:

  ends OK     the script's RESULT line is OK (every check() passed)
  checks      check() passes, against the reference change's count
  slice       slice-check.py says OK for every STL the payload expects
  diff scope  lines changed away from the reference's changes (from the row)

    # measure a payload's reference (the expected block in its JSON)
    ~/.claude/scripts/heavy-run.sh python3 benchmarks/cad_replay_score.py \\
        --reference cad_replay_cyd_media_remote_channel_fit --out /tmp/cadref
    # score a sweep's rows
    ~/.claude/scripts/heavy-run.sh python3 benchmarks/cad_replay_score.py \\
        benchmarks/results/sweep_*.jsonl --out /tmp/cadscore

FreeCAD's own stdout swallows the scripts' print(): the check lines are read
from the report file each script writes (expected.report), not from the log.
Each run gets its own directory under --out (script, log, out/, slice/) and a
result cached by the script's sha256, so a rerun skips what it has scored.
The containers run with --network=none and a memory cap; the toolkit tree is
mounted read-only.

On the cluster batch lane instead (homelab#2815): the same two images, one Job
per script on max-01 (homelab bin/gpu-batch-submit.py cad-replay). Submit
returns at once; collect scores what has finished, from the job dirs on the
work share, and exits 2 while any job is still running:

    python3 benchmarks/cad_replay_score.py benchmarks/results/sweep_*.jsonl --out /tmp/cadscore --lane submit
    python3 benchmarks/cad_replay_score.py benchmarks/results/sweep_*.jsonl --out /tmp/cadscore --lane collect
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tarfile
import io
import re
import time
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
import cad_replay  # noqa: E402

PAYLOADS_DIR = HERE / "payloads"
FREECAD_IMAGE = "harbor.sirddail.net/ai/gpu-batch-freecad:0.0.42"
ORCA_IMAGE = "harbor.sirddail.net/ai/gpu-batch-orcaslicer:0.0.42"
# the trees a cyd script and slice-check.py read from vt350
VT350_TREES = ("platform", "cad", "parts")


def info(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def git_tree(clone: Path, commit: str, trees, dest: Path) -> Path:
    """Extract trees of clone at commit into dest once; reuse it after."""
    if (dest / ".complete").exists():
        return dest
    if subprocess.run(["git", "-C", str(clone), "cat-file", "-e", f"{commit}^{{commit}}"]).returncode != 0:
        subprocess.run(["git", "-C", str(clone), "fetch", "--quiet", "origin", commit], check=True)
    present = [t for t in trees if subprocess.run(["git", "-C", str(clone), "cat-file", "-e", f"{commit}:{t}"],
                                                  capture_output=True).returncode == 0]
    tar = subprocess.run(["git", "-C", str(clone), "archive", "--format=tar", commit, *present],
                         capture_output=True, check=True).stdout
    dest.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(tar)) as t:
        t.extractall(dest, filter="data")
    (dest / ".complete").write_text(commit + "\n")
    return dest


def docker(image: str, entry: str, args: list[str], mounts: list[tuple[Path, str, bool]], env: dict,
           memory: str, timeout: int, log: Path) -> int:
    cmd = ["docker", "run", "--rm", "--network=none", f"--memory={memory}", f"--memory-swap={memory}",
           "--user", f"{os.getuid()}:{os.getgid()}", "--entrypoint", entry]
    for src, dst, ro in mounts:
        cmd += ["-v", f"{src}:{dst}{':ro' if ro else ''}"]
    for k, v in env.items():
        cmd += ["-e", f"{k}={v}"]
    cmd += [image, *args]
    with open(log, "wb") as f:
        try:
            return subprocess.run(cmd, stdout=f, stderr=subprocess.STDOUT, timeout=timeout).returncode
        except subprocess.TimeoutExpired:
            f.write(f"\ncad_replay_score: timed out after {timeout}s\n".encode())
            return 124


def score_script(spec: dict, script: str, run_dir: Path, a) -> dict:
    """Run one script in the FreeCAD image, slice its STLs, return the scores."""
    target = spec["target"]
    repo, rel = target.split("/", 1)
    vt350 = git_tree(Path(a.vt350).expanduser(), spec["repos"]["vt350"]["commit"], VT350_TREES,
                     Path(a.out) / "trees" / f"vt350-{spec['repos']['vt350']['commit'][:12]}")
    start = git_tree(Path(a.cyd).expanduser(), spec["repos"][repo]["commit"], (rel.split("/", 1)[0],),
                     Path(a.out) / "trees" / f"{repo}-{spec['repos'][repo]['commit'][:12]}")
    if run_dir.exists():
        shutil.rmtree(run_dir)
    src = run_dir / "src"
    shutil.copytree(start, src, ignore=shutil.ignore_patterns(".complete"))
    (src / rel).write_text(script)
    (run_dir / "out").mkdir()
    exp = spec["expected"]
    t0 = time.monotonic()
    rc = docker(a.freecad_image, "freecadcmd", [f"/w/src/{rel}"],
                [(vt350.resolve(), "/vt350", True), (run_dir.resolve(), "/w", False)],
                {"VT350_REPO": "/vt350", "STAND_OUT": "/w/out", "HOME": "/tmp"},
                a.memory, a.timeout, run_dir / "freecad.log")
    secs = round(time.monotonic() - t0, 1)
    report = run_dir / "out" / exp["report"]
    fc = cad_replay.parse_freecad_log(report.read_text(errors="replace") if report.exists() else "")
    if fc["result"] == "CRASH" and rc == 0:
        fc["result"] = "NO_REPORT"
    stls = [run_dir / "out" / s for s in exp["stls"]]
    slice_ok, slice_note = False, "no STL"
    if a.no_slice:
        slice_ok, slice_note = None, "skipped"
    elif all(s.exists() for s in stls):
        (run_dir / "slice").mkdir()
        src_rc = docker(a.orca_image, "python3",
                        ["/vt350/platform/parts/slice-check.py", *[f"/w/out/{s.name}" for s in stls],
                         "--out", "/w/slice"],
                        [(vt350.resolve(), "/vt350", True), (run_dir.resolve(), "/w", False)],
                        {"ORCA_SLICER": "orca-slicer", "HOME": "/tmp"}, a.memory, a.timeout,
                        run_dir / "slice.log")
        slice_ok = cad_replay.parse_slice_log((run_dir / "slice.log").read_text(errors="replace"))
        slice_note = "OK" if slice_ok else f"slice-check exit {src_rc}"
    else:
        slice_note = "missing " + ", ".join(s.name for s in stls if not s.exists())
    return {"freecad_rc": rc, "freecad_seconds": secs, **fc,
            "checks_ok_ref": exp["checks_ok"], "slice_ok": slice_ok, "slice_note": slice_note}


# ------------------------------------------------------------------ the lane (homelab#2815)

SUBMIT = "~/Code/homelab/bin/gpu-batch-submit.py"
WORK_ROOT = os.environ.get("GPU_BATCH_WORK_ROOT", "/mnt/nfs/media/gpu-batch")
LEDGER = "lane-jobs.json"      # {cache key: job id}, in --out
FINAL = ("succeeded", "failed", "refused", "aborted", "submit_failed")


class LaneError(Exception):
    pass


def lane_submit(spec: dict, script: str, key: str, a) -> str:
    """Hand one script to the lane; return its job id."""
    d = Path(a.out) / "lane-scripts"
    d.mkdir(parents=True, exist_ok=True)
    overlay = d / f"{key}.py"
    overlay.write_text(script)
    repo, rel = spec["target"].split("/", 1)
    exp = spec["expected"]
    argv = [str(Path(a.submit).expanduser()), "cad-replay",
            "--src", str(Path(a.cyd).expanduser()), "--src-sha", spec["repos"][repo]["commit"],
            "--payload-script", rel, "--overlay-file", str(overlay.resolve()),
            "--vt350", str(Path(a.vt350).expanduser()), "--vt350-sha", spec["repos"]["vt350"]["commit"],
            "--report", exp["report"], "--memory", a.lane_memory]
    if not a.no_slice:
        argv += [x for s in exp["stls"] for x in ("--stl", s)]
    p = subprocess.run(argv, capture_output=True, text=True)
    m = re.search(r"^submitted (\S+)", p.stdout, re.M)
    if p.returncode != 0 or not m:
        raise LaneError(f"gpu-batch-submit.py cad-replay exit {p.returncode}: {(p.stderr or p.stdout).strip()}")
    return m.group(1)


def lane_score(spec: dict, jd: Path, a) -> dict | None:
    """Score a finished lane job from its dir, as score_script does a docker run; None while it runs."""
    try:
        status = json.loads((jd / "status.json").read_text())
    except (OSError, ValueError):
        return None
    if status.get("state") not in FINAL:
        return None
    exp = spec["expected"]
    try:
        step = (json.loads((jd / "freecad" / "status.json").read_text()).get("steps") or [{}])[0]
    except (OSError, ValueError):
        step = {}
    rc = step.get("returncode")
    try:
        from datetime import datetime
        secs = round((datetime.fromisoformat(step["finished"]) - datetime.fromisoformat(step["started"]))
                     .total_seconds(), 1)
    except (KeyError, TypeError, ValueError):
        secs = None
    report = jd / "out" / exp["report"]
    fc = cad_replay.parse_freecad_log(report.read_text(errors="replace") if report.exists() else "")
    if fc["result"] == "CRASH" and rc == 0:
        fc["result"] = "NO_REPORT"
    missing = [s for s in exp["stls"] if not (jd / "out" / s).exists()]
    if a.no_slice:
        slice_ok, slice_note = None, "skipped"
    elif missing:
        slice_ok, slice_note = False, "missing " + ", ".join(missing)
    else:
        log = (jd / "slice.log").read_text(errors="replace") if (jd / "slice.log").exists() else ""
        slice_ok = cad_replay.parse_slice_log(log)
        m = re.findall(r"^slice-check exit (\d+)$", log, re.M)
        slice_note = "OK" if slice_ok else f"slice-check exit {m[-1] if m else '?'}"
    return {"freecad_rc": rc, "freecad_seconds": secs, **fc, "checks_ok_ref": exp["checks_ok"],
            "slice_ok": slice_ok, "slice_note": slice_note, "lane_job": jd.name, "lane_state": status["state"]}


def load_spec(name: str) -> dict:
    return json.loads((PAYLOADS_DIR / f"{name}.json").read_text())


def cmd_reference(a) -> int:
    spec = load_spec(a.reference)
    files = cad_replay.load_files(spec)
    ref = cad_replay.reference_text(spec, files)
    s = score_script(spec, ref, Path(a.out) / "reference" / spec["name"], a)
    print(json.dumps(s, indent=2))
    return 0 if s["result"] == "OK" and s["slice_ok"] is not False else 1


def cmd_score(a) -> int:
    out = Path(a.out)
    cache = out / "cache"
    cache.mkdir(parents=True, exist_ok=True)
    rows = []
    for path in a.jsonl:
        for line in Path(path).read_text().splitlines():
            r = json.loads(line)
            if r.get("type") == "cad_replay" and r.get("cad_replay"):
                rows.append(r)
    scored = []
    lane = getattr(a, "lane", None)
    ledger_path = out / LEDGER
    ledger = json.loads(ledger_path.read_text()) if ledger_path.exists() else {}
    submitted, pending, unsubmitted = 0, [], 0
    for r in rows:
        spec = load_spec(r["payload"])
        for i, run in enumerate(r["cad_replay"]["runs"], 1):
            base = {"payload": r["payload"], "model": r["model"], "mode": r["mode"], "run": i,
                    "ts": r.get("ts"), "outcome": run["outcome"], "diff": run.get("diff"),
                    "read_lessons_first": run.get("read_lessons_first"),
                    "read_paramdoc_first": run.get("read_paramdoc_first"),
                    "reads_before_change": run.get("reads_before_change"),
                    "scope_violations": run.get("scope_violations"), "script_sha256": run.get("script_sha256")}
            if not run.get("script") or run["outcome"] in ("syntax_error", "truncated"):
                scored.append({**base, "result": "NOT_RUN", "checks_ok": 0, "checks_fail": 0,
                               "checks_ok_ref": spec["expected"]["checks_ok"], "slice_ok": False})
                continue
            key = cache / f"{spec['name']}-{run['script_sha256'][:16]}.json"
            if key.exists():
                s = json.loads(key.read_text())
            elif lane == "submit":
                if key.stem not in ledger:
                    try:
                        ledger[key.stem] = lane_submit(spec, run["script"], key.stem, a)
                    except LaneError as e:
                        info(f"cad_replay_score: {e}")
                        return 1
                    ledger_path.write_text(json.dumps(ledger, indent=1) + "\n")
                    info(f"{r['payload']} {r['model']} run {i}: submitted {ledger[key.stem]}")
                    submitted += 1
                continue
            elif lane == "collect":
                job = ledger.get(key.stem)
                s = lane_score(spec, Path(a.work_root) / job, a) if job else None
                if s is None:
                    if job:
                        pending.append(job)
                    else:
                        unsubmitted += 1
                    continue
                key.write_text(json.dumps(s))
            else:
                info(f"{r['payload']} {r['model']} run {i}: FreeCAD ...")
                s = score_script(spec, run["script"], out / "runs" / key.stem, a)
                key.write_text(json.dumps(s))
            info(f"  {r['payload']} {r['model']} run {i}: {s['result']} {s['checks_ok']}/{s['checks_ok_ref']} "
                 f"slice={s['slice_ok']}")
            scored.append({**base, **s})
    if lane == "submit":
        print(f"{submitted} submitted, {len(ledger)} in {ledger_path}; collect later with --lane collect")
        return 0
    if pending or unsubmitted:
        info(f"{len(pending)} still running" + (f", {unsubmitted} never submitted (--lane submit)" if unsubmitted
                                                 else "") + "; no summary yet. A job that died without a "
             f"status.json: {Path(a.submit).name} status <job>. Running: {' '.join(pending[:10])}")
        return 2
    with open(out / "scores.jsonl", "w") as f:
        for s in scored:
            f.write(json.dumps(s) + "\n")
    (out / "summary.md").write_text(summary(scored))
    print(summary(scored))
    return 0


def summary(scored: list[dict]) -> str:
    groups: dict = {}
    for s in scored:
        groups.setdefault((s["payload"], s["model"]), []).append(s)
    lines = ["| payload | model | runs | ends OK | checks ok (ref) | slice OK | out-of-scope lines | "
             "read LESSONS / paramdoc first |",
             "|---|---|---|---|---|---|---|---|"]
    for (p, m), ss in sorted(groups.items()):
        n = len(ss)
        ok = sum(s["result"] == "OK" for s in ss)
        checks = "/".join(str(s["checks_ok"]) for s in ss)
        sl = sum(bool(s.get("slice_ok")) for s in ss)
        oos = "/".join(str(s["diff"]["out_of_scope_lines"]) if s.get("diff") else "-" for s in ss)
        if ss[0]["mode"] == "agentic":
            reads = (f"{sum(bool(s.get('read_lessons_first')) for s in ss)}/{n} / "
                     f"{sum(bool(s.get('read_paramdoc_first')) for s in ss)}/{n}")
        else:
            reads = "n/a (inlined)"
        lines.append(f"| {p.removeprefix('cad_replay_cyd_media_remote_')} | {m} | {n} | {ok}/{n} | {checks} "
                     f"({ss[0]['checks_ok_ref']}) | {sl}/{n} | {oos} | {reads} |")
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("jsonl", nargs="*", help="sweep JSONL files holding cad_replay rows")
    ap.add_argument("--reference", metavar="PAYLOAD", help="run PAYLOAD's reference change instead")
    ap.add_argument("--out", required=True)
    ap.add_argument("--vt350", default="~/Code/vt350", help="a vt350 clone (any branch: commits are pinned)")
    ap.add_argument("--cyd", default="~/Code/cyd-media-remote", help="a cyd-media-remote clone")
    ap.add_argument("--freecad-image", default=FREECAD_IMAGE)
    ap.add_argument("--orca-image", default=ORCA_IMAGE)
    ap.add_argument("--memory", default="10g")
    ap.add_argument("--timeout", type=int, default=1800)
    ap.add_argument("--no-slice", action="store_true")
    ap.add_argument("--lane", choices=("submit", "collect"),
                    help="run on the cluster batch lane (homelab#2815) instead of local docker: submit returns at "
                         "once, collect scores what has finished (exit 2 while any job runs)")
    ap.add_argument("--submit", default=SUBMIT, help=f"homelab's gpu-batch-submit.py (default {SUBMIT})")
    ap.add_argument("--work-root", default=WORK_ROOT, help=f"the lane's work share (default {WORK_ROOT})")
    ap.add_argument("--lane-memory", default="10Gi", help="the FreeCAD container's memory on the lane")
    a = ap.parse_args()
    if bool(a.reference) == bool(a.jsonl):
        ap.error("give sweep JSONL files or --reference PAYLOAD")
    if a.lane and a.reference:
        ap.error("--lane scores sweep JSONL files; run a reference as a one-row JSONL or locally")
    return cmd_reference(a) if a.reference else cmd_score(a)


if __name__ == "__main__":
    sys.exit(main())
