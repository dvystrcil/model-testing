#!/usr/bin/env python3
"""Print the bars of the log triage replay from raw/*.jsonl, one row per model.

Reads the sweep format of run_benchmark.py (log_triage.per_call) and the
one-line-per-call format of the 2026-11-19 report, so the script can be
checked against that report's published table:

    python3 count.py ../2026-11-19-log-triage-replay/raw 2
    python3 count.py raw 3
"""
import collections
import json
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[3]
sys.path.insert(0, str(ROOT / "benchmarks"))
from run_benchmark import triage_overall  # noqa: E402


def load(folder):
    calls = collections.defaultdict(dict)
    for f in sorted(pathlib.Path(folder).glob("*.jsonl")):
        for line in f.read_text().splitlines():
            row = json.loads(line)
            if row.get("type") == "metadata":
                continue
            model = row["model"]
            for c in (row["log_triage"]["per_call"] if "log_triage" in row else [row]):
                key = (c["case"], c["rep"])
                if key in calls[model]:
                    raise SystemExit(f"two answers for {model} {key}")
                calls[model][key] = c
    return calls


def table(folder, reps):
    cases = json.loads((ROOT / "benchmarks/payloads/log_triage_replay.json").read_text())["cases"]
    out = {}
    for model, got in load(folder).items():
        want = [(c["id"], r) for c in cases for r in range(1, reps + 1)]
        overall = {k: triage_overall(got[k].get("content") or "") if k in got else "MISSING" for k in want}
        row = {"calls": len(want), "missing": sum(v == "MISSING" for v in overall.values()),
               "invalid": sum(v == "UNKNOWN" for v in overall.values())}
        for s in ("ac", "adjudicated"):
            lab = {c["id"]: c["labels"][s] for c in cases}
            real = [overall[k] for k in want if lab[k[0]] in ("WARNING", "CRITICAL")]
            noise = [overall[k] for k in want if lab[k[0]] == "NOISE"]
            row[s] = {"real_missed": [sum(v in ("NOISE", "MISSING") for v in real), len(real)],
                      "noise_filed": [sum(v != "NOISE" for v in noise), len(noise)],
                      "exact": sum(overall[k] == lab[k[0]] for k in want if lab[k[0]])}
        out[model] = row
    return out


if __name__ == "__main__":
    for m, r in table(sys.argv[1] if len(sys.argv) > 1 else HERE / "raw", int(sys.argv[2]) if len(sys.argv) > 2 else 3).items():
        print(m, json.dumps(r))
