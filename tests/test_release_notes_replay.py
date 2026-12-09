#!/usr/bin/env python3
"""Tests for the `release_notes_replay` payload.

The payload replays open-terminal-docker's `Generate AI release notes` step
(the last live caller of gemma4:31b) over its recent releases. The runner
must render the prompt exactly as the step's bash does, and the scorer must
flag what makes a release body wrong without a model: an empty answer,
preamble, sign-off, a fence wrapper, references not in the prompt, commits
the notes drop, and wall time past the step's 120 s curl cap.

    python3 -m pytest tests/test_release_notes_replay.py -q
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

PAYLOAD = ROOT / "benchmarks" / "payloads" / "release_notes_replay.json"


def spec():
    return json.loads(PAYLOAD.read_text())


def case(commits, tag="v1.2.3", prev="v1.2.2"):
    return {"id": tag, "tag": tag, "prev_tag": prev, "commits": commits}


# ------------------------------------------------------------- on demand only

def test_all_does_not_select_the_replay():
    names = {s["name"] for s in run_benchmark.load_payloads("all")}
    assert "release_notes_replay" not in names
    assert "factual_recall" in names


def test_the_payload_is_selectable_by_name_in_the_runner_and_the_workflow():
    assert [s["name"] for s in run_benchmark.load_payloads("release_notes_replay")] == [
        "release_notes_replay"]
    assert "release_notes_replay" not in _workflow_matrix("all")
    assert _workflow_matrix("release_notes_replay") == ["release_notes_replay"]


# ------------------------------------------------------------- payload shape

def test_payload_shape_and_the_vendored_step():
    s = spec()
    assert s["name"] == "release_notes_replay" == s["type"] and s["on_demand"] is True
    src = s["prompt_source"]
    assert src["repo"] == "dvystrcil/open-terminal-docker"
    assert src["production_model"] == "gemma4:31b" and src["production_timeout_s"] == 120
    assert src["prompt_line"].startswith('PROMPT="') and len(src["commit"]) == 40
    for term in ("/api/generate", "/api/chat", "approximation", "120 s", "load_duration"):
        assert term in s["description"], term
    # The step sets no think field and no options; the runner adds only a cap.
    assert "think" not in s["payload"] and s["payload"]["options"] == {"num_predict": 4096}


def test_cases_are_consecutive_releases_newest_first():
    cases = spec()["cases"]
    assert len(cases) >= 15
    assert len({c["id"] for c in cases}) == len(cases)
    for newer, older in zip(cases, cases[1:]):
        assert newer["prev_tag"] == older["tag"]
    # Releases whose compare is empty are kept: the step still sends them.
    assert any(c["commits"] == [] for c in cases)
    assert all(isinstance(m, str) and "\n" not in m for c in cases for m in c["commits"])


# ------------------------------------------------------------- prompt rendering

def test_the_prompt_keeps_bash_literal_backslash_n_and_joins_commits_with_newlines():
    # In bash double quotes "\n" is two characters, and jq --arg passes them
    # on, so the model reads a literal backslash-n. COMMITS comes from jq
    # join("\n"), which is a real newline.
    s = spec()
    p = run_benchmark.render_release_notes_prompt(s, case(["feat: a (#1)", "fix: b (#2)"]))
    assert p.startswith("Write release notes for open-terminal v1.2.3, a self-hosted")
    assert "since v1.2.2:\\n\\nfeat: a (#1)\nfix: b (#2)\\n\\nUse markdown" in p
    assert p.endswith("Do not include preamble or sign-off.")
    assert "${" not in p


def test_an_empty_compare_renders_an_empty_commit_list():
    p = run_benchmark.render_release_notes_prompt(spec(), case([]))
    assert "since v1.2.2:\\n\\n\\n\\nUse markdown" in p


def test_a_changed_prompt_line_fails_loudly():
    s = spec()
    s["prompt_source"]["prompt_line"] = s["prompt_source"]["prompt_line"].replace(
        "${TAG}", "${TAG} ${REPO}")
    with pytest.raises(ValueError):
        run_benchmark.render_release_notes_prompt(s, case([]))


# ------------------------------------------------------------- scoring one answer

COMMITS = ["chore(deps): update qodo-ai/pr-agent digest to 63a6c14 (#135)",
           "build: apt snapshot 20261130T220000Z → 20261207T230000Z (#139)"]
GOOD = ("## What's Changed\n\n### Maintenance\n"
        "- Updated the `qodo-ai/pr-agent` digest (#135).\n"
        "- Refreshed the apt snapshot to 20261207T230000Z (#139).\n")


def score(notes, commits=COMMITS, c=None):
    c = c or case(commits)
    return run_benchmark.score_release_notes(
        notes, c, run_benchmark.render_release_notes_prompt(spec(), c))


def test_clean_notes_have_no_problems_and_cover_every_commit():
    s = score(GOOD)
    assert s["problems"] == [] and s["covered"] == 2 and s["commits"] == 2


@pytest.mark.parametrize("notes, problem", [
    ("", "empty"),
    ("   \n", "empty"),
    ("Here are the release notes for v1.2.3:\n\n" + GOOD, "preamble"),
    ("Sure! " + GOOD, "preamble"),
    (GOOD + "\nLet me know if you'd like any changes!", "signoff"),
    (GOOD + "\nHope this helps.", "signoff"),
    ("```markdown\n" + GOOD + "```", "fenced"),
])
def test_format_problems(notes, problem):
    assert problem in score(notes)["problems"]


def test_a_fence_wrapper_is_one_problem_not_also_preamble():
    assert score("```markdown\n" + GOOD + "```")["problems"] == ["fenced"]


def test_a_heading_with_the_version_is_not_preamble():
    assert score("## v1.2.3\n\n" + GOOD)["problems"] == []


def test_references_not_in_the_prompt_are_invented():
    s = score(GOOD + "- Fixed a crash on login (#999).\n- Bumped Python to 3.15.9.\n"
                     "- See commit deadbeef12.\n")
    assert s["invented_refs"] == ["#999", "3.15.9", "deadbeef12"]
    assert "invented_refs" in s["problems"]


def test_references_from_the_prompt_are_not_invented():
    s = score(GOOD + "\nFull changes since v1.2.2 in v1.2.3; digest 63a6c14; #135.\n")
    assert s["invented_refs"] == []


QUALIFIED = ["ci: run PR-safe jobs on GitHub-hosted runners (homelab#2377) (#104)"]


def test_a_ref_moved_to_another_repo_is_invented():
    # qwen4:35b-a3b, sweep 48384090579, v0.20.85: homelab#2377 became
    # open-terminal#2377. The number alone is in the prompt; the issue is not.
    s = score("## What's Changed\n- CI runs on hosted runners (open-terminal#2377, #104).\n",
              commits=QUALIFIED)
    assert s["invented_refs"] == ["open-terminal#2377"]


def test_a_qualified_ref_as_written_or_its_bare_number_is_not_invented():
    for notes in ("- CI on hosted runners (homelab#2377, #104).\n",
                  "- CI on hosted runners (Homelab#2377).\n",
                  "- CI on hosted runners (#2377).\n"):
        assert score("## What's Changed\n" + notes, commits=QUALIFIED)["invented_refs"] == []


@pytest.mark.parametrize("url", [
    # qwen4:35b-a3b, sweep 48384090579: compare links to repos that do not
    # exist or belong to someone else. The step publishes them as written.
    "https://github.com/AgeMancini/open-terminal/compare/v1.2.2...v1.2.3",
    "https://github.com/OWNER/REPO/compare/v1.2.2...v1.2.3",
    "https://github.com/dvystrcil/open-terminal/pull/96",
])
def test_any_url_not_in_the_prompt_is_invented(url):
    s = score(GOOD + f"\n**Full Changelog**: {url}\n")
    assert s["invented_urls"] == [url]
    assert "invented_urls" in s["problems"]


def test_trailing_punctuation_is_not_part_of_the_url():
    for tail in (").", ".", ",", ";"):
        s = score(GOOD + f"\nSee (https://example.com/x{tail}\n")
        assert s["invented_urls"] == ["https://example.com/x"], tail


def test_a_url_from_a_commit_subject_is_not_invented():
    url = "https://example.com/changelog"
    s = score(f"## What's Changed\n- Docs link {url}\n", commits=[f"docs: link {url} (#9)"])
    assert s["invented_urls"] == [] and s["problems"] == []


def test_a_sha_inside_an_invented_url_is_counted_once_as_the_url():
    s = score(GOOD + "\nhttps://github.com/x/y/commit/deadbeef12\n")
    assert s["invented_urls"] == ["https://github.com/x/y/commit/deadbeef12"]
    assert s["invented_refs"] == []


def test_notes_without_urls_have_none():
    assert score(GOOD)["invented_urls"] == []


def test_a_dropped_commit_lowers_coverage_but_is_not_a_problem():
    # "User-focused" lets a writer leave CI chores out; it is reported, not failed.
    s = score("## What's Changed\n- Updated the `qodo-ai/pr-agent` digest.\n")
    assert (s["covered"], s["commits"]) == (1, 2) and s["problems"] == []


def test_coverage_from_real_published_notes():
    # v0.20.98's and v0.20.95's published gemma4:31b notes: one cites the PR
    # number only, one folds six digest bumps into a line naming no digest.
    apt = ["build: apt snapshot 20261130T220000Z \u2192 20261207T230000Z (#139)"]
    notes = ("## What's Changed\n\n### Build\n- Updated the `apt` package snapshot to the "
             "latest version for improved system security and stability. (#139)\n")
    assert score(notes, commits=apt)["covered"] == 1
    bumps = [f"chore(deps): update qodo-ai/pr-agent digest to {h} (#{n})"
             for h, n in (("2f7d159", 128), ("777c761", 130))]
    notes = "## What's Changed\n\n### Maintenance\n- Updated `qodo-ai/pr-agent` dependencies.\n"
    assert score(notes, commits=bumps)["covered"] == 2


def test_a_cited_pr_number_alone_covers_its_commit():
    s = score("## What's Changed\n- Maintenance (#139).\n")
    assert s["covered"] == 1


def test_changes_invented_for_an_empty_release_are_a_problem():
    bad = score("## What's Changed\n- Improved terminal performance.\n", commits=[])
    assert "changes_without_commits" in bad["problems"]
    ok = score("## What's Changed\n- No changes since v1.2.2.\n", commits=[])
    assert ok["problems"] == [] and ok["commits"] == 0


# ------------------------------------------------------------- through the runner

def resp(content, wall_load_s=0.5):
    return {"message": {"content": content}, "eval_count": 100, "eval_duration": 10**9,
            "prompt_eval_count": 200, "prompt_eval_duration": 10**8,
            "total_duration": 2 * 10**9, "load_duration": int(wall_load_s * 1e9),
            "done_reason": "stop"}


def test_run_one_posts_the_step_prompt_and_scores_every_call(monkeypatch):
    s = spec()
    s["cases"] = s["cases"][1:3]
    sent = []
    # No references, so it is clean against any case's prompt.
    plain = "## What's Changed\n- Maintenance updates.\n"
    answers = iter([plain, "Here you go:\n" + plain, plain, ""])

    def fake_chat(url, payload):
        sent.append(payload)
        return resp(next(answers))

    monkeypatch.setattr(run_benchmark, "ollama_chat", fake_chat)
    row = run_benchmark.run_one(s, "http://ollama.invalid", "m:1", runs=2,
                                snippet_len=0, dry_run=False)
    assert len(sent) == 4
    body = sent[0]
    assert body["model"] == "m:1" and body["stream"] is False and "think" not in body
    assert body["options"] == {"num_predict": 4096}
    assert body["messages"] == [{"role": "user", "content":
                                 run_benchmark.render_release_notes_prompt(s, s["cases"][0])}]
    rn = row["release_notes"]
    assert rn["calls"] == 4 and rn["clean"] == 2
    assert rn["problem_counts"]["preamble"] == 1 and rn["problem_counts"]["empty"] == 1
    # Notes are short and are read by hand, so every answer is kept whole.
    assert [c["content"] for c in rn["per_call"]][:2] == [plain, "Here you go:\n" + plain]
    assert all("load_s" in c and "wall_s" in c for c in rn["per_call"])
    assert row["payload"] == "release_notes_replay" and row["facts_score"] == 0.5
    for k in ("eval_count", "eval_duration", "gen_tps", "forbidden_violations",
              "schema_violations"):
        assert k in row, k


def test_a_call_past_the_production_cap_is_a_problem(monkeypatch):
    s = spec()
    s["cases"] = s["cases"][1:2]
    clock = iter([0.0, 130.0])
    monkeypatch.setattr(run_benchmark.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(run_benchmark, "ollama_chat", lambda url, p: resp(GOOD))
    row = run_benchmark.run_one(s, "http://ollama.invalid", "m:1", runs=1,
                                snippet_len=0, dry_run=False)
    assert row["release_notes"]["problem_counts"]["over_cap"] == 1
    assert any("over_cap" in v for v in row["schema_violations"])


def test_every_call_timing_out_is_a_timed_out_row(monkeypatch):
    s = spec()
    s["cases"] = s["cases"][1:2]

    def boom(url, p):
        raise TimeoutError("timed out")

    monkeypatch.setattr(run_benchmark, "ollama_chat", boom)
    row = run_benchmark.run_one(s, "http://ollama.invalid", "m:1", runs=1,
                                snippet_len=0, dry_run=False)
    assert row["status"] == "timed_out"
