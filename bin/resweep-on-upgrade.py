#!/usr/bin/env python3
"""Decide which watched models to re-sweep after the cluster's ollama moves.

  bin/resweep-on-upgrade.py --releases releases.json --watch benchmarks/resweep-watch.yaml \
      --current 0.40.22 [--last 0.40.21]

A model that arrived with day-one ollama support (qwen4:35b-a3b on 0.40.21)
was swept on that first build. Fixes to its renderer, parser or kernels land
in later releases, and the sweep cache key already includes the ollama
version, so a re-dispatch after such a release is a real re-run. This script
only decides; the workflow (resweep-on-upgrade.yaml) dispatches.

  releases.json   GET /repos/ollama/ollama/releases (a JSON list, or a list
                  of pages from `--paginate --slurp`)
  --last          the version this check last recorded; absent on first run

Output, one per line:
  SWEEP <model>                 dispatch model-sweep for this model
  RECORD <version>              write this as the new last-version
  RESWEEP-CHECK-COMPLETE ...    always last; its absence means a crash

The range is (last, current]: releases up to and including what is deployed
now, excluding the build already checked. Drafts, prereleases and -rcN tags
are skipped. First run records the current version and sweeps nothing: the
model was just swept on it.
"""
import argparse
import json
import re
import sys

import yaml

_VER = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")


def parse_version(s):
    m = _VER.match((s or "").strip())
    return tuple(int(x) for x in m.groups()) if m else None


def releases_between(releases, last, current):
    lo, hi = parse_version(last), parse_version(current)
    if lo is None or hi is None or hi <= lo:
        return []
    out = []
    for r in releases:
        if r.get("draft") or r.get("prerelease"):
            continue
        v = parse_version(r.get("tag_name"))
        if v is not None and lo < v <= hi:
            out.append(r)
    return out


def models_to_sweep(watch, releases):
    hits = []
    for w in watch:
        # Word-bounded so a qwen4 watch ignores qwen40 / qwen3.4.
        pat = re.compile(r"(?<![\w.])(?:" + w["match"] + r")(?![\w.]*\d)", re.I)
        tags = [r["tag_name"] for r in releases if pat.search(r.get("body") or "")]
        if tags:
            hits.append({"model": w["model"], "releases": sorted(tags)})
    return hits


def decide(watch, releases, last, current):
    if parse_version(current) is None:
        raise ValueError(f"unparseable current version: {current!r}")
    if last is None or parse_version(last) is None:
        return {"sweeps": [], "record": current}
    if parse_version(current) == parse_version(last):
        return {"sweeps": [], "record": None}
    return {"sweeps": models_to_sweep(watch, releases_between(releases, last, current)),
            "record": current}


def load_watch(path):
    with open(path) as f:
        data = yaml.safe_load(f) or {}
    return data.get("watch") or []


def load_releases(path):
    with open(path) as f:
        data = json.load(f)
    if data and isinstance(data[0], list):  # --paginate --slurp: list of pages
        data = [r for page in data for r in page]
    return data


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--releases", required=True)
    ap.add_argument("--watch", required=True)
    ap.add_argument("--current", required=True)
    ap.add_argument("--last")
    a = ap.parse_args(argv)
    d = decide(load_watch(a.watch), load_releases(a.releases), a.last, a.current)
    for s in d["sweeps"]:
        print(f"SWEEP {s['model']}")
        print(f"  matched in {', '.join(s['releases'])}", file=sys.stderr)
    if d["record"]:
        print(f"RECORD {d['record']}")
    print(f"RESWEEP-CHECK-COMPLETE last={a.last or 'none'} current={a.current} sweeps={len(d['sweeps'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
