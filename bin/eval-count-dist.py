#!/usr/bin/env python3
"""Generation-length distribution across model-sweep runs (model-testing#199).

The sweep cap (run_benchmark.NUM_PREDICT) is sized from data: #99 took 397
cells, read p95/p99/max, and picked a cap that truncates about 2%. This does
that measurement for any set of sweeps, so the next change to the cap comes
from a command instead of hand arithmetic.

A run with done_reason=length stopped AT the cap, so its eval_count is a
lower bound, not a measurement. A percentile that lands on one is printed
as ">=N". That means the cap is too low to measure the tail.

Usage:
  bin/eval-count-dist.py 47610036445 47610026136 ...   # sweep run ids
  bin/eval-count-dist.py --dir ./artifacts              # already downloaded
"""
import argparse
import json
import re
import subprocess
import sys
import tempfile
from collections import defaultdict
from pathlib import Path

REPO = "dvystrcil/model-testing"
PERCENTILES = (0.5, 0.9, 0.95, 0.98, 0.99)
_FULL_DATA = re.compile(r"## Full data\n```json\n(.*?)\n```", re.S)


def runs_from_prompt(text):
    """(payload, model, eval_count, done_reason) per run, from the Full data
    block analyze.py writes to prompt-local.txt."""
    m = _FULL_DATA.search(text)
    if not m:
        raise ValueError("no '## Full data' json block")
    out = []
    for cell in json.loads(m.group(1)).get("standard", []):
        for r in cell.get("per_run", []):
            if r.get("eval_count") is None:
                continue
            out.append((cell["payload"], cell["model"], r["eval_count"], r.get("done_reason")))
    return out


def _censored(run):
    return run[3] == "length"


def summarize(runs):
    ordered = sorted(runs, key=lambda r: (r[2], _censored(r)))
    n = len(ordered)
    pct = {}
    for p in PERCENTILES:
        r = ordered[min(n - 1, int(p * n))]
        pct[f"p{round(p * 100)}"] = f">={r[2]}" if _censored(r) else str(r[2])
    truncated = sum(map(_censored, runs))
    return {"runs": n, "truncated": truncated,
            "truncated_rate": truncated / n if n else 0.0, "percentiles": pct}


def per_payload(runs):
    by = defaultdict(list)
    for r in runs:
        by[r[0]].append(r)
    rows = [{"payload": p,
             "runs": len(rs),
             "truncated": sum(map(_censored, rs)),
             "max_stop": max([r[2] for r in rs if not _censored(r)], default=0)}
            for p, rs in by.items()]
    return sorted(rows, key=lambda r: (-r["truncated"], -r["max_stop"], r["payload"]))


def _download(run_ids, dest):
    for rid in run_ids:
        subprocess.run(["gh", "run", "download", str(rid), "--repo", REPO,
                        "-D", str(Path(dest) / str(rid))], check=True)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("run_ids", nargs="*", help="model-sweep run ids to download")
    ap.add_argument("--dir", help="directory already holding report artifacts")
    a = ap.parse_args(argv)
    if not a.run_ids and not a.dir:
        ap.error("give run ids or --dir")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(a.dir or tmp)
        if a.run_ids:
            _download(a.run_ids, root)
        files = sorted(root.rglob("prompt-local.txt"))
        if not files:
            sys.exit(f"no prompt-local.txt under {root}")
        runs = [r for f in files for r in runs_from_prompt(f.read_text())]
    s = summarize(runs)
    print(f"{len(files)} sweep(s), {s['runs']} runs, {s['truncated']} at the cap "
          f"({s['truncated_rate']:.1%})")
    print("  ".join(f"{k}={v}" for k, v in s["percentiles"].items()))
    print(f"\n{'payload':44s} {'runs':>4s} {'at cap':>6s} {'max stop':>8s}")
    for r in per_payload(runs):
        print(f"{r['payload']:44s} {r['runs']:4d} {r['truncated']:6d} {r['max_stop']:8d}")


if __name__ == "__main__":
    main()
