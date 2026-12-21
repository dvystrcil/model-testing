#!/usr/bin/env python3
"""Remove the models a finished sweep put on disk.

The sweep pulls any model in its roster that ollama does not have
(run_benchmark.py preflight), and candidate discovery pulls each candidate
to pre-flight it before the sweep is dispatched. Nothing removed either one
afterwards, so every sweep left its models behind. On 2026-12-21 that was
~230 GB in a day on max-01's root disk, which it shares with Longhorn and an
etcd member.

A model is removed only if ALL of these hold:
  - this sweep tested it;
  - it is not marked `keep: true` in models.yaml;
  - this sweep pulled it (absent from the setup job's snapshot), or a
    candidate pre-flight did (ledger verdict OK, `preexisting` not true).

Anything else on disk was put there by someone else and is theirs. When the
snapshot is unknown, nothing is removed.

Usage (analyze job, last step):
  sweep-cleanup.py --before "$MODELS_BEFORE" --tested a,b,c --ollama URL
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.request
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent


def canonical(name: str) -> str:
    """ollama lists an untagged model as `name:latest`."""
    name = name.strip()
    return name if ":" in name.rsplit("/", 1)[-1] else f"{name}:latest"


def keep_models(models_yaml_text: str) -> set[str]:
    """Roster entries marked `keep: true`."""
    data = yaml.safe_load(models_yaml_text) or {}
    return {canonical(m["name"]) for m in data.get("models") or []
            if m.get("keep") is True}


def preflight_pulled(entry: dict | None) -> bool:
    """Did a candidate pre-flight put this model on disk?

    Entries written before `preexisting` was recorded count as pulled:
    discovery only considers models the roster does not know, so a candidate
    is a model nobody had.
    """
    return bool(entry) and entry.get("verdict") == "OK" \
        and entry.get("preexisting") is not True


def models_to_remove(tested, before, ledger: dict, keep: set[str]) -> list[str]:
    if before is None:
        return []
    before_c = {canonical(m) for m in before}
    keep_c = {canonical(m) for m in keep}
    ledger_c = {canonical(k): v for k, v in (ledger or {}).items()}
    out = []
    for m in tested:
        c = canonical(m)
        if c in keep_c or c in out:
            continue
        if c not in before_c or preflight_pulled(ledger_c.get(c)):
            out.append(c)
    return out


def delete(base: str, model: str) -> str:
    req = urllib.request.Request(
        f"{base.rstrip('/')}/api/delete",
        data=json.dumps({"model": model}).encode(),
        headers={"Content-Type": "application/json"}, method="DELETE")
    try:
        with urllib.request.urlopen(req, timeout=120):
            return "removed"
    except Exception as e:  # report, do not fail the job: results are in
        return f"remove failed: {e}"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--before", required=True,
                    help="JSON list of model names on disk when the sweep "
                         "started; empty string = unknown (remove nothing)")
    ap.add_argument("--tested", required=True,
                    help="comma-separated models the sweep tested")
    ap.add_argument("--ollama", required=True)
    ap.add_argument("--models-yaml", default=str(ROOT / "models.yaml"))
    ap.add_argument("--ledger", default=str(ROOT / "candidates-ledger.json"))
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    try:
        before = json.loads(a.before) if a.before.strip() else None
    except json.JSONDecodeError:
        before = None
    if before is None:
        print("::warning::no snapshot of the models on disk before the "
              "sweep; removing nothing")
        return 0
    tested = [t for t in a.tested.split(",") if t.strip()]
    ledger_path = Path(a.ledger)
    ledger = json.loads(ledger_path.read_text()) if ledger_path.exists() else {}
    keep = keep_models(Path(a.models_yaml).read_text())

    gone = models_to_remove(tested, before, ledger, keep)
    if not gone:
        print("nothing to remove: every tested model was already on disk "
              "or is kept")
        return 0
    for m in gone:
        note = "dry run" if a.dry_run else delete(a.ollama, m)
        print(f"{m}: {note}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
