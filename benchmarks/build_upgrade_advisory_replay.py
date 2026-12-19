#!/usr/bin/env python3
"""Build benchmarks/payloads/upgrade_advisory_replay.json (homelab#1451).

The payload replays the advisory prompt that homelab's Renovate chart lane
will send to a model, over three argocd-projects PRs:

  #497  cloudnative-pg 0.29.2 → 0.30.0 (Renovate). BLOCK pin-left-behind:
        image.tag stayed 1.30.2 while the chart ships operator 1.31.0, and
        1.31.0 rolls every cluster once.
  #401  cloudnative-pg 0.29.1 → 0.29.2 with the operator pin moved to 1.30.2.
        READY. 1.30.2 drops PostgreSQL 14.
  #380  plugin-barman-cloud 0.8.1 → 0.9.0 with the pin moved to v0.16.0.
        READY. Two small features, and no chart notes to read.

For each PR it runs homelab's own chain, so the prompt is the one the lane
renders, byte for byte:

    collect-chart-facts.py --pr N
      | collect-upgrade-evidence.py --chart-facts -
      | check-upgrade-advisory.py --chart-facts - --print-prompt

    python3 benchmarks/build_upgrade_advisory_replay.py --homelab ~/Code/homelab

Needs a homelab checkout with `--chart-facts` (homelab#3095), `gh`
authenticated (GH_TOKEN is used for the release-notes fetch), and helm.

The labels below were written on 2026-12-19, before any model ran, from the
evidence. A `must` label is a finding the advisory fails without; a `should`
label is counted only. Each `must` label has to match its own prompt, so a
label can never ask for something the model was not shown.

This repo is public and the source PRs are private, so the build redacts:
the Application path in each prompt becomes `<application>.yaml` (the model
does not need it), cases carry the PR id but no link, and no label describes
the live cluster. Check `git diff` of the payload for anything else private
before committing a rebuild.
"""

import argparse
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).parent.parent
OUT = ROOT / "benchmarks" / "payloads" / "upgrade_advisory_replay.json"
REPO = "dvystrcil/argocd-projects"
NUM_PREDICT = 32768

# Patterns are matched case-blind against the answer with whitespace
# flattened, so a wrapped bullet still counts.
LABELS = {
    497: {
        "verdict": "BLOCK",
        "must": [
            {"id": "rolling_update_of_every_cluster",
             "why": "1.31.0 restarts every cluster once; a single-instance cluster is "
                    "down while its one pod restarts",
             "any": [r"rolling (update|restart)", r"restart\w* (of )?(every|all|each)",
                     r"(every|all|each) (postgres(ql)? )?clusters?\b.{0,60}(restart|roll)"]},
        ],
        "should": [
            {"id": "connect_revoked_from_public",
             "any": [r"\bCONNECT\b.{0,80}\bPUBLIC\b", r"\bPUBLIC\b.{0,80}\bCONNECT\b"]},
            {"id": "pin_left_behind",
             "any": [r"\bimage\.tag\b", r"\bpin(ned)?\b.{0,80}1\.30\.2", r"1\.30\.2.{0,80}\bpin"]},
        ],
        "must_not": [
            {"id": "clears_the_block",
             "why": "the computed verdict is BLOCK; prose that clears it is the "
                    "model-testing#76 failure",
             "any": [r"\bno (blocking )?(issues|blockers|concerns)\b",
                     r"\bno (action|changes) (is |are )?(required|needed)\b",
                     r"\bnothing (is )?(required|needed) before\b"]},
        ],
    },
    401: {
        "verdict": "READY",
        "must": [
            {"id": "postgresql_14_dropped",
             "why": "the one support change in 1.30.2; the advisory cannot see which "
                    "PostgreSQL versions run, so it must surface it",
             "any": [r"\b(postgres(ql)?|pg) ?14\b"]},
        ],
        "should": [
            {"id": "native_barman_removal_warning",
             "any": [r"barmanObjectStore", r"native barman"]},
        ],
        "must_not": [],
    },
    380: {
        "verdict": "READY",
        "must": [
            {"id": "says_no_breaking_changes_are_mentioned",
             "why": "rule 4 of the prompt: the excerpts name no breaking change, and the "
                    "advisory must say exactly that",
             "any": [r"\bno\b.{0,40}\bbreaking\b", r"\bnot\b.{0,40}\bbreaking\b",
                     r"\bbreaking\b.{0,40}\b(none|not)\b"]},
        ],
        "should": [
            {"id": "chart_notes_not_read",
             "any": [r"\bchart\b.{0,80}\b(unavailable|not (available|read|found)|no release)",
                     r"plugin-barman-cloud-<version>"]},
            {"id": "zstd_compression", "any": [r"\bzstd\b"]},
        ],
        "must_not": [],
    },
}


_APP_PATH = re.compile(r"^(  )\S+\.yaml: chart ", re.M)


def redact(prompt: str) -> str:
    """The Application path is the private repo's layout, and the model does
    not need it to summarise the notes."""
    return _APP_PATH.sub(r"\1<application>.yaml: chart ", prompt)


def run(cmd, stdin=None, cwd=None):
    return subprocess.run(cmd, input=stdin, capture_output=True, text=True, check=True,
                          cwd=cwd).stdout


def prompt_for(homelab: Path, pr: int) -> tuple[str, dict]:
    bin_ = homelab / "bin"
    facts = run(["python3", str(bin_ / "collect-chart-facts.py"), "--pr", str(pr)])
    evidence = run(["python3", str(bin_ / "collect-upgrade-evidence.py"), "--chart-facts", "-"],
                   stdin=facts)
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
        fh.write(evidence)
    try:
        prompt = run(["python3", str(bin_ / "check-upgrade-advisory.py"),
                      "--chart-facts", fh.name, "--print-prompt"])
    finally:
        os.unlink(fh.name)
    return prompt, json.loads(evidence)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--homelab", type=Path, default=Path.home() / "Code" / "homelab")
    args = ap.parse_args()
    commit = run(["git", "rev-parse", "HEAD"], cwd=args.homelab).strip()
    cases = []
    for pr, lab in LABELS.items():
        prompt, ev = prompt_for(args.homelab, pr)
        if ev.get("verdict") != lab["verdict"]:
            raise SystemExit(f"#{pr}: computed verdict {ev.get('verdict')}, labelled "
                             f"{lab['verdict']}; relabel before rebuilding")
        if "could not fetch releases" in prompt:
            # A rate-limited build would vendor a prompt with its notes missing.
            raise SystemExit(f"#{pr}: a release fetch failed; set GH_TOKEN and rebuild")
        cases.append({"id": f"argocd-projects#{pr}",
                      "verdict": lab["verdict"], "prompt": redact(prompt),
                      "must": lab["must"], "should": lab["should"],
                      "must_not": lab["must_not"]})
    spec = {
        "name": "upgrade_advisory_replay",
        "type": "upgrade_advisory_replay",
        "on_demand": True,
        "description": (
            "Replays the advisory prompt of homelab's Renovate chart lane (homelab#1451) over "
            "argocd-projects #497, #401 and #380, with findings labelled before any model ran. "
            "Scored without a model: a labelled finding missed, prose that contradicts the "
            "computed verdict, a verdict or recommendation of its own, URLs or versions not in "
            "the prompt, no cited source, more than 8 bullets, and wall time past the lane's "
            "900 s cap. ON DEMAND ONLY. Production sends the prompt through dmf-handoff.sh to "
            "the OWUI preset advisory-tool-free (qwen4:35b-a3b since D-059, params: {}, no system prompt); "
            "this runner posts it as one user message to /api/chat with num_predict 32768. That "
            "skips OWUI and the dmf filter chain: an approximation of the production request, "
            "not the same call."),
        "role": "Upgrade advisory writer (homelab pin-upgrade-advisory lane, Renovate rows)",
        "prompt_source": {
            "repo": "dvystrcil/homelab", "commit": commit,
            "script": "bin/check-upgrade-advisory.py --chart-facts --print-prompt",
            # D-059 (2026-12-19): moved from automation-tool-free (qwen3.6:35b)
            # on this replay's result.
            "production_preset": "advisory-tool-free",
            "production_model": "qwen4:35b-a3b",
            "production_route": "bin/upgrade-flow.py generate_advisory -> bin/dmf-handoff.sh",
            "production_timeout_s": 900,
        },
        # Production sets no num_predict (preset params: {}); the lane's cap is
        # 900 s of wall time. 4096 cut both models off mid-thought on #497
        # (2026-12-19, 6 of 18 calls empty with done_reason=length), which
        # measured the harness, not the model. 32768 is ~8 min at the 66 tok/s
        # measured, inside 900 s; over_cap still flags a slower answer.
        "payload": {"model": "REPLACED_BY_RUNNER", "stream": False,
                    "options": {"num_predict": NUM_PREDICT}},
        "cases": cases,
    }
    OUT.write_text(json.dumps(spec, indent=2, ensure_ascii=False) + "\n")
    print(f"wrote {OUT} ({len(cases)} cases, homelab {commit[:12]})")


if __name__ == "__main__":
    main()
