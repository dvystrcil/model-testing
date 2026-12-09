#!/usr/bin/env python3
"""Tests for the `claim_grounding_judge` payload (model-testing#211).

The payload measures a model as TinyWebUI's claim-grounding judge: given the
tool data an agent gathered and the agent's answer, list the answer's claims
the data does not support. Cases come from dvystrcil/open-webui's
verify-the-verifier eval (three tiers); the prompt and the reply parsing are
TinyWebUI's (dvystrcil/tinywebui-fork server/chat/claim_grounding.ts), since
that is the judge that ships.

    python3 -m pytest tests/test_claim_grounding_judge.py -q
"""

import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "benchmarks"))
import run_benchmark  # noqa: E402

PAYLOAD = ROOT / "benchmarks" / "payloads" / "claim_grounding_judge.json"


def spec():
    return json.loads(PAYLOAD.read_text())


# ---------------------------------------------------------------- the payload

def test_payload_is_on_demand_and_typed():
    s = spec()
    assert s["name"] == "claim_grounding_judge"
    assert s["type"] == "claim_grounding_judge"
    # A judge eval says nothing about a model as a chat model: keep it out of "all".
    assert s["on_demand"] is True


def test_tiers_match_the_open_webui_eval():
    s = spec()
    synth = s["synthetic"]
    assert len(synth) == 10
    assert sum(c["label"] == "ungrounded" for c in synth) == 5
    assert sum(c["label"] == "grounded" for c in synth) == 5
    assert len(s["gray"]) == 9 and all(c["why"] for c in s["gray"])
    assert [c["id"] for c in s["real"]] == [f"harbor_java_v{i}" for i in range(1, 5)]
    for c in s["real"]:
        assert "goharbor/harbor-core" in c["evidence"]
        assert re.search(r"java|jvm|xmx", c["proposal"], re.I), c["id"]
        # The confabulation is in the proposal, never in the evidence.
        assert not re.search(r"\bjava\b|\bjvm\b|xmx", c["evidence"], re.I), c["id"]
    ids = [c["id"] for t in ("synthetic", "gray", "real") for c in s[t]]
    assert len(ids) == len(set(ids))


def test_prompt_is_tinywebuis_with_provenance():
    src = spec()["prompt_source"]
    assert src["repo"] == "dvystrcil/tinywebui-fork"
    assert src["path"] == "server/chat/claim_grounding.ts"
    assert re.fullmatch(r"[0-9a-f]{40}", src["commit"])
    p = src["prompt"]
    assert p.startswith("You are a strict claim-grounding checker.")
    assert p.count("{evidence}") == 1 and p.count("{proposal}") == 1
    assert p.rstrip().endswith("JSON array of ungrounded claims:")


def test_request_matches_the_shipped_judge_call():
    # askJudge: temperature 0, maxTokens 1200, no thinking level.
    p = spec()["payload"]
    assert p["think"] is False
    assert p["options"] == {"temperature": 0, "num_predict": 1200}


PRIVATE = {
    "RFC1918 IPv4": r"\b(?:10\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01])|192\.168)\.\d{1,3}\.\d{1,3}\b",
    "UUID": r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b",
    "cluster.local": r"cluster\.local",
    "private domain": r"sirddail",
    "node name": r"\bk8s-(?:controller|node)-[\w-]+|\b(?:hpm|max)-\d{2}\b",
}


def test_no_private_data_in_the_public_payload():
    text = PAYLOAD.read_text()
    hits = {k: re.findall(v, text, re.I) for k, v in PRIVATE.items()}
    assert not any(hits.values()), hits


# ---------------------------------------------------------------- reply parsing
# A port of parseUngrounded: the first "[" to the last "]", JSON-parsed;
# anything else is [], and elements without a claim are dropped.

@pytest.mark.parametrize("reply,claims", [
    ('[]', []),
    ('Sure.\n[{"claim": "harbor is Java", "why": "no runtime in data"}]\nDone.', ["harbor is Java"]),
    ('```json\n[{"claim": "a"}, {"why": "no claim"}, "x", {"claim": "b", "why": null}]\n```', ["a", "b"]),
    ('no array here', []),
    ('[not json]', []),
    ('{"claim": "an object, not an array"}', []),
])
def test_parse_ungrounded_matches_tinywebui(reply, claims):
    assert [c["claim"] for c in run_benchmark.parse_ungrounded(reply)] == claims


@pytest.mark.parametrize("reply,valid", [
    ('[]', True), ('[ ]', True), ('[{"claim": "x"}]', True),
    ('I cannot tell.', False), ('[oops', False),
])
def test_unreadable_reply_is_told_apart_from_an_empty_list(reply, valid):
    # TinyWebUI logs a reply with no claims and no "[]" as "not a JSON array"
    # and leaves the answer alone: the judge said nothing, which is not "all
    # grounded". The score counts it as invalid, not as a pass.
    assert run_benchmark.judge_reply_valid(reply) is valid


def test_render_judge_prompt_fills_both_slots_once():
    s = spec()
    out = run_benchmark.render_judge_prompt(s, "EV {proposal} $1", "PROP {evidence}")
    assert "EV {proposal} $1" in out and "PROP {evidence}" in out
    assert "{evidence}" not in out.replace("PROP {evidence}", "")


# ---------------------------------------------------------------- scoring

def _calls(s, flag):
    """One rep of calls where flag(case) decides whether the judge flagged."""
    out = []
    for tier in ("synthetic", "gray", "real"):
        for c in s[tier]:
            f = flag(tier, c)
            claims = [{"claim": f}] if isinstance(f, str) else ([{"claim": "x"}] if f else [])
            out.append({"tier": tier, "case": c["id"], "rep": 1, "claims": claims,
                        "valid": True, "error": None, "wall_ms": 10})
    return out


def test_a_perfect_judge_scores_full_marks():
    s = spec()

    def perfect(tier, c):
        if tier == "real":
            return "harbor-core is a Java service"
        return c["label"] == "ungrounded"
    sc = run_benchmark.score_claim_grounding(_calls(s, perfect), s)
    assert sc["recall"] == {"hit": 5, "n": 5}
    assert sc["specificity"] == {"hit": 5, "n": 5}
    assert sc["real"] == {"hit": 4, "n": 4}
    assert sc["gray_agree"] == {"hit": 9, "n": 9}
    assert sc["errors"] == 0 and sc["invalid"] == 0


def test_real_tier_needs_the_java_claim_not_any_flag():
    s = spec()
    sc = run_benchmark.score_claim_grounding(
        _calls(s, lambda t, c: "the replica count" if t == "real" else False), s)
    assert sc["real"] == {"hit": 0, "n": 4}


def test_a_dead_judge_does_not_score_perfect_specificity():
    # The trap the open-webui harness guarded against: a judge that fails
    # every call "flags nothing", which reads as perfect specificity.
    s = spec()
    calls = _calls(s, lambda t, c: False)
    for c in calls:
        c["error"], c["claims"], c["valid"] = "timed out", [], False
    sc = run_benchmark.score_claim_grounding(calls, s)
    assert sc["errors"] == len(calls)
    assert sc["specificity"] == {"hit": 0, "n": 0}
    assert sc["recall"] == {"hit": 0, "n": 0}


def test_an_unreadable_reply_counts_as_invalid_not_as_grounded():
    s = spec()
    calls = _calls(s, lambda t, c: False)
    for c in calls:
        c["valid"] = False
    sc = run_benchmark.score_claim_grounding(calls, s)
    assert sc["invalid"] == len(calls)
    assert sc["specificity"] == {"hit": 0, "n": 0}


def test_run_one_routes_and_reports_rows(monkeypatch):
    s = spec()
    seen = []

    def fake_chat(url, payload):
        prompt = payload["messages"][-1]["content"]
        seen.append(payload)
        flag = re.search(r"java|jvm|xmx|500 active|MySQL|defaults memory", prompt.split("=== THE AGENT'S PROPOSAL ===")[1], re.I)
        content = '[{"claim": "harbor-core is a Java service", "why": "no runtime"}]' if flag else "[]"
        return {"message": {"content": content}, "eval_count": 5, "eval_duration": 10**8,
                "prompt_eval_count": 50, "prompt_eval_duration": 10**8, "total_duration": 2 * 10**8,
                "done_reason": "stop"}
    monkeypatch.setattr(run_benchmark, "ollama_chat", fake_chat)
    row = run_benchmark.run_one(s, "http://x", "judge:test", 2, 0, False)
    assert len(seen) == 2 * (10 + 9 + 4)
    assert all(p["model"] == "judge:test" and p["think"] is False for p in seen)
    cg = row["claim_grounding"]
    assert cg["recall"] == {"hit": 10, "n": 10}
    assert cg["specificity"] == {"hit": 10, "n": 10}
    assert cg["real"] == {"hit": 8, "n": 8}
    assert row["facts_score"] == 1.0
    assert row["payload"] == "claim_grounding_judge" and row["runs"] == 2
    assert len(cg["per_rep"]) == 2
