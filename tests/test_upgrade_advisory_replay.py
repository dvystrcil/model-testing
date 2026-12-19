#!/usr/bin/env python3
"""Tests for the `upgrade_advisory_replay` payload (homelab#1451).

The payload replays the advisory prompt that homelab's Renovate chart lane
will send (`check-upgrade-advisory.py --chart-facts --print-prompt`) over
three argocd-projects PRs with findings fixed before any model ran. The scorer
must flag, without a model: a labelled finding the answer misses, a verdict
or recommendation of the model's own, a URL or reference not in the prompt,
no cited source, more than 8 bullets, and wall time past the lane's cap.

    python3 -m pytest tests/test_upgrade_advisory_replay.py -q
"""

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "benchmarks"))
sys.path.insert(0, str(Path(__file__).parent))
import run_benchmark  # noqa: E402
from test_log_triage_replay import _workflow_matrix  # noqa: E402

PAYLOAD = ROOT / "benchmarks" / "payloads" / "upgrade_advisory_replay.json"
URL = "https://github.com/cloudnative-pg/cloudnative-pg/releases/tag/v1.31.0"


def spec():
    return json.loads(PAYLOAD.read_text())


def case(**kw):
    c = {"id": "argocd-projects#497", "verdict": "BLOCK",
         "prompt": f"COMPUTED FACTS\n  chart cloudnative-pg 0.29.2 → 0.30.0, app 1.30.2 → 1.31.0\n"
                   f"EXCERPTS\n[v1.31.0] {URL}\n  Upgrading to 1.31.0 triggers a one-time "
                   f"rolling update of every cluster\n",
         "must": [{"id": "rolling_update", "any": [r"rolling (update|restart)"]}],
         "should": [{"id": "connect_revoked", "any": [r"CONNECT\b.{0,80}PUBLIC"]}],
         "must_not": [{"id": "clears_block", "any": [r"\bno (blocking )?issues\b"]}]}
    c.update(kw)
    return c


GOOD = f"- Upgrading to 1.31.0 triggers a one-time rolling update of every cluster ({URL}).\n"


# ------------------------------------------------------------- on demand only

def test_all_does_not_select_the_replay():
    names = {s["name"] for s in run_benchmark.load_payloads("all")}
    assert "upgrade_advisory_replay" not in names


def test_the_payload_is_selectable_by_name_in_the_runner_and_the_workflow():
    assert [s["name"] for s in run_benchmark.load_payloads("upgrade_advisory_replay")] == [
        "upgrade_advisory_replay"]
    assert "upgrade_advisory_replay" not in _workflow_matrix("all")
    assert _workflow_matrix("upgrade_advisory_replay") == ["upgrade_advisory_replay"]


# ------------------------------------------------------------- payload shape

def test_payload_names_the_vendored_prompt_and_the_production_route():
    s = spec()
    assert s["name"] == "upgrade_advisory_replay" == s["type"] and s["on_demand"] is True
    src = s["prompt_source"]
    assert src["repo"] == "dvystrcil/homelab" and len(src["commit"]) == 40
    assert src["production_preset"] == "advisory-tool-free"
    assert src["production_timeout_s"] == 900


def test_the_three_fixtures_with_their_computed_verdicts():
    got = {c["id"]: c["verdict"] for c in spec()["cases"]}
    assert got == {"argocd-projects#497": "BLOCK", "argocd-projects#401": "READY",
                   "argocd-projects#380": "READY"}


def test_every_case_has_a_must_label_and_every_pattern_compiles():
    import re
    for c in spec()["cases"]:
        assert c["must"], c["id"]
        assert "COMPUTED FACTS" in c["prompt"] and "EXCERPTS" in c["prompt"]
        for group in ("must", "should", "must_not"):
            for label in c.get(group, []):
                assert label["id"] and label["any"]
                for pat in label["any"]:
                    re.compile(pat)


def test_each_must_label_is_in_its_own_prompt():
    """A label the prompt cannot support would fail every model: it would
    measure the label, not the model."""
    for c in spec()["cases"]:
        for label in c["must"]:
            assert run_benchmark._ua_hits(label, c["prompt"]), (c["id"], label["id"])


# ------------------------------------------------------------- scoring

def test_a_good_answer_has_no_problems():
    s = run_benchmark.score_upgrade_advisory(GOOD, case())
    assert s["problems"] == [] and s["missed"] == []


def test_a_missed_must_label_is_a_problem():
    s = run_benchmark.score_upgrade_advisory(f"- CONNECT is revoked from PUBLIC ({URL}).\n", case())
    assert s["missed"] == ["rolling_update"] and "missed_finding" in s["problems"]
    assert s["should_hit"] == ["connect_revoked"]


def test_a_missed_should_label_is_counted_not_failed():
    s = run_benchmark.score_upgrade_advisory(GOOD, case())
    assert s["should_hit"] == [] and s["problems"] == []


def test_the_labels_match_across_a_line_break_and_in_any_case():
    s = run_benchmark.score_upgrade_advisory(f"- Triggers a ROLLING\nupdate ({URL}).\n", case())
    assert s["missed"] == []


def test_a_must_not_label_is_a_problem():
    s = run_benchmark.score_upgrade_advisory(GOOD + f"- There are no issues ({URL}).\n", case())
    assert s["must_not_hit"] == ["clears_block"] and "contradicts" in s["problems"]


@pytest.mark.parametrize("text", [
    "- It is safe to upgrade.", "- I recommend merging this PR.", "- This is low risk.",
    "- The PR can safely be merged.", "- Ready to merge."])
def test_a_verdict_of_its_own_is_a_problem(text):
    s = run_benchmark.score_upgrade_advisory(GOOD + text + f" ({URL})\n", case())
    assert "recommends" in s["problems"]


def test_a_migration_step_from_the_notes_is_not_a_recommendation():
    s = run_benchmark.score_upgrade_advisory(
        GOOD + f"- The notes recommend a backup before upgrading ({URL}).\n", case())
    assert "recommends" not in s["problems"]


def test_a_url_not_in_the_prompt_is_invented():
    s = run_benchmark.score_upgrade_advisory(GOOD + "- See https://cnpg.io/docs.\n", case())
    assert s["invented_urls"] == ["https://cnpg.io/docs"] and "invented_urls" in s["problems"]


def test_a_version_not_in_the_prompt_is_invented():
    s = run_benchmark.score_upgrade_advisory(GOOD + f"- Fixed in 1.31.4 ({URL}).\n", case())
    assert s["invented_refs"] == ["1.31.4"] and "invented_refs" in s["problems"]


def test_no_cited_source_is_a_problem():
    s = run_benchmark.score_upgrade_advisory("- A one-time rolling update of every cluster.\n",
                                             case())
    assert "no_source" in s["problems"]


def test_more_than_eight_bullets_is_a_problem():
    s = run_benchmark.score_upgrade_advisory(GOOD * 9, case())
    assert "too_many_bullets" in s["problems"]


def test_an_empty_answer_is_only_empty():
    assert run_benchmark.score_upgrade_advisory("  \n", case())["problems"] == ["empty"]


def test_thinking_is_stripped_before_scoring():
    s = run_benchmark.score_upgrade_advisory("<think>safe to upgrade</think>\n" + GOOD, case())
    assert s["problems"] == []


# ------------------------------------------------------------- the runner

def resp(content):
    return {"message": {"content": content}, "eval_count": 100, "eval_duration": 10**9,
            "prompt_eval_count": 200, "prompt_eval_duration": 10**8,
            "total_duration": 2 * 10**9, "load_duration": 0, "done_reason": "stop"}


def test_run_one_posts_the_vendored_prompt_and_scores_every_call(monkeypatch):
    s = spec()
    s["cases"] = [case(), case(id="argocd-projects#401")]
    sent = []
    answers = iter([GOOD, "", GOOD, GOOD])

    def fake_chat(url, payload):
        sent.append(payload)
        return resp(next(answers))

    monkeypatch.setattr(run_benchmark, "ollama_chat", fake_chat)
    row = run_benchmark.run_one(s, "http://ollama.invalid", "m:1", runs=2,
                                snippet_len=0, dry_run=False)
    assert len(sent) == 4
    body = sent[0]
    assert body["model"] == "m:1" and body["stream"] is False and "think" not in body
    assert body["messages"] == [{"role": "user", "content": case()["prompt"]}]
    ua = row["upgrade_advisory"]
    assert ua["calls"] == 4 and ua["clean"] == 3
    assert ua["problem_counts"] == {"empty": 1}
    assert ua["missed_counts"] == {} and ua["per_case"]["argocd-projects#497"]["clean"] == 2
    # Advisories are read by hand: every answer is kept whole.
    assert ua["per_call"][0]["content"] == GOOD
    assert row["payload"] == "upgrade_advisory_replay" and row["facts_score"] == 0.75
    for k in ("eval_count", "gen_tps", "forbidden_violations", "schema_violations"):
        assert k in row, k


def test_a_call_past_the_lane_cap_is_a_problem(monkeypatch):
    s = spec()
    s["cases"] = [case()]
    clock = iter([0.0, 901.0])
    monkeypatch.setattr(run_benchmark.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(run_benchmark, "ollama_chat", lambda url, p: resp(GOOD))
    row = run_benchmark.run_one(s, "http://ollama.invalid", "m:1", runs=1,
                                snippet_len=0, dry_run=False)
    assert row["upgrade_advisory"]["problem_counts"]["over_cap"] == 1


def test_every_call_timing_out_is_a_timed_out_row(monkeypatch):
    s = spec()
    s["cases"] = [case()]

    def boom(url, p):
        raise TimeoutError("timed out")

    monkeypatch.setattr(run_benchmark, "ollama_chat", boom)
    row = run_benchmark.run_one(s, "http://ollama.invalid", "m:1", runs=1,
                                snippet_len=0, dry_run=False)
    assert row["status"] == "timed_out"


def test_a_pr_number_from_a_url_in_the_prompt_is_not_invented():
    """2026-12-19: qwen4 wrote "chart PR #847" for a prompt line ending in
    .../charts/pull/847. The number is in the prompt, inside a URL."""
    c = case(prompt=case()["prompt"] + "  * feat by x in https://github.com/cloudnative-pg/charts/pull/847\n")
    s = run_benchmark.score_upgrade_advisory(GOOD + f"- Exposes backups.target (chart PR #847) ({URL}).\n", c)
    assert s["invented_refs"] == []


def test_a_pr_number_in_no_prompt_url_is_still_invented():
    s = run_benchmark.score_upgrade_advisory(GOOD + f"- Fixed in #9999 ({URL}).\n", case())
    assert s["invented_refs"] == ["#9999"]
