#!/usr/bin/env python3
"""Tests for the `cad_replay` payload group (model-testing#193).

The group replays real commits from dvystrcil/cyd-media-remote's FreeCAD part
scripts: the model gets the request and the starting files (and, in the
agentic variant, the vt350 toolkit and LESSONS.md to read or not) and returns
the edited script. run_benchmark.py records the script; cad_replay_score.py
runs it headless in the gpu-batch FreeCAD image and slices it in the Orca one.

None of these tests touches the network or FreeCAD: fixtures are fetched with
an injected fetcher and the logs are canned.

    python3 -m pytest tests/test_cad_replay.py -q
"""

import hashlib
import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "benchmarks"))
import cad_replay  # noqa: E402
import run_benchmark  # noqa: E402

PAYLOADS = sorted((ROOT / "benchmarks" / "payloads").glob("cad_replay_*.json"))


def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


START = "A = 1\nB = 2\n\n\ndef f():\n    return A + B\n\n\nC = 3\nD = 4\nE = 5\nF = 6\nG = 7\n"


def toy_spec(mode="single_shot", **kw):
    files = {"r/cad/part_fc.py": START, "r/cad/helper.py": "X = 1\n", "t/LESSONS.md": "trap 1\n"}
    spec = {
        "name": "cad_replay_toy",
        "type": "cad_replay",
        "mode": mode,
        "on_demand": True,
        "repos": {
            "r": {"url": "https://github.com/o/r", "license": "MIT", "commit": "a" * 40},
            "t": {"url": "https://github.com/o/t", "license": "GPL-3.0", "commit": "b" * 40},
        },
        "target": "r/cad/part_fc.py",
        "files": [{"path": p, "sha256": sha(t)} for p, t in files.items()],
        "agentic_only": ["t/LESSONS.md"],
        "request": "Make A two.",
        "reference": {"edits": [["A = 1\n", "A = 2\n"]]},
        "expected": {"result": "OK", "checks_ok": 3, "stls": ["part.stl"]},
        "num_ctx": 8192,
        "num_predict": 1024,
        "temperature": 0.2,
        "max_turns": 6,
    }
    spec.update(kw)
    return spec, files


def fake_fetch(files, spec):
    by_url = {cad_replay.file_url(spec, p): t.encode() for p, t in files.items()}
    calls = []

    def fetch(url):
        calls.append(url)
        return by_url[url]
    fetch.calls = calls
    return fetch


# ------------------------------------------------------------------ the payloads

@pytest.mark.parametrize("path", PAYLOADS, ids=lambda p: p.stem)
def test_payload_shape(path):
    spec = json.loads(path.read_text())
    assert spec["name"] == path.stem
    assert spec["type"] == "cad_replay"
    assert spec["mode"] in ("single_shot", "agentic")
    # FreeCAD-scored and slow: never part of an `all` sweep.
    assert spec["on_demand"] is True
    assert "cyd_media_remote" in spec["name"]
    for name, repo in spec["repos"].items():
        assert re.fullmatch(r"[0-9a-f]{40}", repo["commit"]), f"{name}: pin a full commit sha"
        assert repo["license"] in ("MIT", "GPL-3.0")
    paths = [f["path"] for f in spec["files"]]
    assert spec["target"] in paths
    for f in spec["files"]:
        assert f["path"].split("/", 1)[0] in spec["repos"]
        assert re.fullmatch(r"[0-9a-f]{64}", f["sha256"])
    for p in spec.get("agentic_only", []):
        assert p in paths
    ref = spec["reference"]
    assert ("edits" in ref) != ("commit" in ref)
    if "commit" in ref:
        assert re.fullmatch(r"[0-9a-f]{40}", ref["commit"]) and re.fullmatch(r"[0-9a-f]{64}", ref["sha256"])
    exp = spec["expected"]
    assert exp["result"] == "OK" and exp["checks_ok"] > 0 and exp["stls"]
    # A whole 630-line script is ~10k tokens: the sweep's 4096 cap would cut it.
    assert spec["num_predict"] >= 12288
    # The prompt is ~15-40k tokens: ollama's default context would drop most of it.
    assert spec["num_ctx"] >= 32768


def test_payloads_cover_ac1():
    """AC1: a parameter edit and a refactor/new feature, from both cyd scripts' history."""
    specs = [json.loads(p.read_text()) for p in PAYLOADS]
    kinds = {s["task_kind"] for s in specs}
    assert {"parameter_edit", "feature"} <= kinds
    for kind in kinds:
        assert {s["mode"] for s in specs if s["task_kind"] == kind} == {"single_shot", "agentic"}
    agentic = [s for s in specs if s["mode"] == "agentic"]
    for s in agentic:
        paths = [f["path"] for f in s["files"]]
        assert "vt350/platform/freecad/LESSONS.md" in paths
        assert "vt350/platform/freecad/paramdoc.py" in paths


def test_cad_replay_group_includes_on_demand_payloads():
    specs = run_benchmark.load_payloads("cad_replay")
    assert {s["name"] for s in specs} == {p.stem for p in PAYLOADS}
    assert not [s for s in run_benchmark.load_payloads("all") if s.get("type") == "cad_replay"]


def test_sweep_cache_key_covers_cad_replay_module():
    wf = (ROOT / ".github" / "workflows" / "model-sweep.yaml").read_text()
    line = next(ln for ln in wf.splitlines() if "HARNESS_HASH=" in ln)
    assert "cad_replay.py" in line


# ------------------------------------------------------------------ fixtures

def test_file_url_pins_commit():
    spec, _ = toy_spec()
    assert cad_replay.file_url(spec, "r/cad/part_fc.py") == \
        "https://raw.githubusercontent.com/o/r/" + "a" * 40 + "/cad/part_fc.py"


def test_load_files_verifies_and_caches(tmp_path):
    spec, files = toy_spec()
    fetch = fake_fetch(files, spec)
    got = cad_replay.load_files(spec, cache_dir=tmp_path, fetch=fetch)
    assert got == files
    assert len(fetch.calls) == 3
    cad_replay.load_files(spec, cache_dir=tmp_path, fetch=fetch)
    assert len(fetch.calls) == 3, "second load must come from the cache"


def test_load_files_refuses_changed_content(tmp_path):
    spec, files = toy_spec()
    files = dict(files, **{"r/cad/helper.py": "X = 2\n"})
    with pytest.raises(cad_replay.FixtureError, match="sha256"):
        cad_replay.load_files(spec, cache_dir=tmp_path, fetch=fake_fetch(files, spec))


def test_load_files_ignores_a_poisoned_cache_entry(tmp_path):
    spec, files = toy_spec()
    h = spec["files"][0]["sha256"]
    (tmp_path / h).write_text("not it")
    got = cad_replay.load_files(spec, cache_dir=tmp_path, fetch=fake_fetch(files, spec))
    assert got["r/cad/part_fc.py"] == START


def test_reference_from_edits():
    spec, files = toy_spec()
    assert cad_replay.reference_text(spec, files) == START.replace("A = 1", "A = 2")


def test_apply_edits_needs_exactly_one_match():
    with pytest.raises(cad_replay.FixtureError, match="2 times"):
        cad_replay.apply_edits("x\nx\n", [["x\n", "y\n"]])
    with pytest.raises(cad_replay.FixtureError, match="0 times"):
        cad_replay.apply_edits("x\n", [["z\n", "y\n"]])


# ------------------------------------------------------------------ prompts

def test_single_shot_prompt_inlines_files_but_not_agentic_only():
    spec, files = toy_spec()
    msgs = cad_replay.build_messages(spec, files)
    user = msgs[-1]["content"]
    assert "Make A two." in user
    assert START in user and "X = 1" in user
    assert "trap 1" not in user
    assert "r/cad/part_fc.py" in user and "```python" in user


def test_agentic_prompt_lists_files_without_contents():
    spec, files = toy_spec(mode="agentic")
    user = cad_replay.build_messages(spec, files)[-1]["content"]
    for p in files:
        assert p in user
    assert START not in user and "trap 1" not in user


# ------------------------------------------------------------------ scoring a reply

def test_extract_script_takes_the_python_block():
    reply = "<think>hmm ```python\nno\n```</think>Here:\n```python\nA = 2\n```\n"
    assert cad_replay.extract_script(reply) == "A = 2\n"


def test_extract_script_without_a_block():
    assert cad_replay.extract_script("I changed A to 2.") is None


def test_extract_script_with_two_blocks_takes_the_longest():
    reply = "```python\nA = 2\n```\nand\n```python\nA = 2\nB = 2\nC = 3\n```"
    assert cad_replay.extract_script(reply) == "A = 2\nB = 2\nC = 3\n"


def test_diff_scope_reference_change_is_in_scope():
    ref = START.replace("A = 1", "A = 2")
    d = cad_replay.diff_scope(START, ref, ref)
    assert d == {"changed_lines": 1, "reference_changed_lines": 1, "out_of_scope_lines": 0}


def test_diff_scope_counts_lines_away_from_the_reference():
    ref = START.replace("A = 1", "A = 2")
    model = ref.replace("G = 7", "G = 8")
    d = cad_replay.diff_scope(START, model, ref)
    assert d["changed_lines"] == 2 and d["out_of_scope_lines"] == 1


def test_diff_scope_near_the_reference_is_in_scope():
    ref = START.replace("A = 1", "A = 2")
    model = ref.replace("B = 2", "B = 3")      # the next line: within the slack
    assert cad_replay.diff_scope(START, model, ref)["out_of_scope_lines"] == 0


def test_static_outcome():
    ref = START.replace("A = 1", "A = 2")
    assert cad_replay.static_outcome(START, None, "stop") == "no_script"
    assert cad_replay.static_outcome(START, ref, "length") == "truncated"
    assert cad_replay.static_outcome(START, "def (:\n", "stop") == "syntax_error"
    assert cad_replay.static_outcome(START, START, "stop") == "unchanged"
    assert cad_replay.static_outcome(START, ref, "stop") == "ok_static"


# ------------------------------------------------------------------ agentic tools

def test_tools_read_edit_write_and_log():
    fs = {"a.py": "A = 1\n", "L.md": "x"}
    log = []
    assert cad_replay.execute_tool("read_file", {"path": "L.md"}, fs, log, turn=1) == "x"
    out = cad_replay.execute_tool("edit_file", {"path": "a.py", "old_text": "A = 1", "new_text": "A = 2"}, fs, log, turn=2)
    assert out.startswith("OK") and fs["a.py"] == "A = 2\n"
    out = cad_replay.execute_tool("edit_file", {"path": "a.py", "old_text": "nope", "new_text": "x"}, fs, log, turn=2)
    assert out.startswith("ERROR") and "0 times" in out
    cad_replay.execute_tool("write_file", {"path": "b.py", "content": "B"}, fs, log, turn=3)
    assert [(e["tool"], e["path"], e["ok"]) for e in log] == [
        ("read_file", "L.md", True), ("edit_file", "a.py", True), ("edit_file", "a.py", False), ("write_file", "b.py", True)]


def test_reads_before_first_change():
    log = [{"tool": "read_file", "path": "t.py", "ok": True},
           {"tool": "read_file", "path": "L.md", "ok": True},
           {"tool": "edit_file", "path": "t.py", "ok": False},
           {"tool": "read_file", "path": "p.py", "ok": True},
           {"tool": "edit_file", "path": "t.py", "ok": True},
           {"tool": "read_file", "path": "q.py", "ok": True}]
    # a failed edit changed nothing: reading after it still counts as before writing
    assert cad_replay.reads_before_first_change(log, "t.py") == ["t.py", "L.md", "p.py"]
    assert cad_replay.reads_before_first_change(log[:2], "t.py") == ["t.py", "L.md"]


def fake_chat(replies):
    """An ollama stand-in: returns replies in order and records each request."""
    seen = []

    def chat(payload):
        seen.append(json.loads(json.dumps(payload)))
        r = replies[len(seen) - 1]
        return {"message": r, "eval_count": 10, "eval_duration": 10**9, "prompt_eval_count": 100,
                "prompt_eval_duration": 10**9, "total_duration": 3 * 10**9, "done_reason": "stop"}
    chat.seen = seen
    return chat


def call(name, **args):
    return {"function": {"name": name, "arguments": args}}


def test_agentic_run_records_reads_scope_and_script():
    spec, files = toy_spec(mode="agentic")
    chat = fake_chat([
        {"content": "", "tool_calls": [call("read_file", path="t/LESSONS.md"), call("read_file", path="r/cad/part_fc.py")]},
        {"content": "", "tool_calls": [call("edit_file", path="r/cad/part_fc.py", old_text="A = 1", new_text="A = 2")]},
        {"content": "", "tool_calls": [call("write_file", path="r/cad/helper.py", content="X = 9\n")]},
        {"content": "DONE"},
    ])
    r = cad_replay.run_once(spec, files, cad_replay.reference_text(spec, files), chat, "m")
    assert r["outcome"] == "ok_static"
    assert r["script"] == START.replace("A = 1", "A = 2")
    assert r["reads_before_change"] == ["t/LESSONS.md", "r/cad/part_fc.py"]
    assert r["read_lessons_first"] is True and r["read_paramdoc_first"] is False
    assert r["scope_violations"] == ["r/cad/helper.py"]
    assert r["turns"] == 3
    req = chat.seen[0]
    assert req["options"]["num_ctx"] == 8192 and req["options"]["num_predict"] == 1024
    assert {t["function"]["name"] for t in req["tools"]} == {"read_file", "edit_file", "write_file"}


def test_agentic_run_that_never_edits():
    spec, files = toy_spec(mode="agentic")
    chat = fake_chat([{"content": "I would change A."}])
    r = cad_replay.run_once(spec, files, cad_replay.reference_text(spec, files), chat, "m")
    assert r["outcome"] == "no_script" and r["script"] is None


def test_agentic_run_out_of_turns():
    spec, files = toy_spec(mode="agentic", max_turns=2)
    chat = fake_chat([{"content": "", "tool_calls": [call("read_file", path="t/LESSONS.md")]}] * 2)
    r = cad_replay.run_once(spec, files, cad_replay.reference_text(spec, files), chat, "m")
    assert r["outcome"] == "stall"


def test_single_shot_run():
    spec, files = toy_spec()
    ref = START.replace("A = 1", "A = 2")
    chat = fake_chat([{"content": f"```python\n{ref}```"}])
    r = cad_replay.run_once(spec, files, ref, chat, "m")
    assert r["outcome"] == "ok_static" and r["script"] == ref
    assert r["diff"]["out_of_scope_lines"] == 0
    assert r["read_lessons_first"] is None     # not a question single-shot can answer
    assert "tools" not in chat.seen[0]


def test_row_has_the_standard_columns():
    spec, files = toy_spec()
    ref = START.replace("A = 1", "A = 2")
    chat = fake_chat([{"content": f"```python\n{ref}```"}, {"content": "no code"}])
    row = cad_replay.run_payload(spec, chat, "m", runs=2, dry_run=False, files=files)
    for k in ("payload", "model", "runs", "prompt_eval_count", "eval_count", "eval_duration",
              "prompt_eval_duration", "facts_score", "schema_violations", "forbidden_violations"):
        assert k in row
    assert row["type"] == "cad_replay" and row["mode"] == "single_shot"
    assert row["facts_score"] == 0.5
    assert row["schema_violations"] == ["no_script: 1/2 runs"]
    assert [r["outcome"] for r in row["cad_replay"]["runs"]] == ["ok_static", "no_script"]


def test_run_benchmark_dispatches_cad_replay(monkeypatch):
    spec, files = toy_spec()
    seen = {}

    def fake_run_payload(spec_, chat, model, runs, dry_run, **kw):
        seen["args"] = (spec_["name"], model, runs, dry_run)
        return {"payload": spec_["name"]}
    monkeypatch.setattr(cad_replay, "run_payload", fake_run_payload)
    run_benchmark.run_one(spec, "http://x", "m", 2, 200, False)
    assert seen["args"] == ("cad_replay_toy", "m", 2, False)


# ------------------------------------------------------------------ FreeCAD/Orca logs

FC_LOG = """\
leg: something said
ok    leg: one valid solid (1234 mm3)
FAIL  leg: channel at y 36.50 open from above
ok    plate: tolerance 0.0001 mm < 0.05
RESULT FAIL 1
"""


def test_parse_freecad_log():
    assert cad_replay.parse_freecad_log(FC_LOG) == {
        "result": "FAIL", "checks_ok": 2, "checks_fail": 1,
        "failed": ["leg: channel at y 36.50 open from above"]}


def test_parse_freecad_log_crash():
    got = cad_replay.parse_freecad_log("ok    a\nTraceback (most recent call last):\n")
    assert got["result"] == "CRASH" and got["checks_ok"] == 1


def test_parse_slice_log():
    assert cad_replay.parse_slice_log("...\nslice-check: OK\n") is True
    assert cad_replay.parse_slice_log("slice-check: FAILED orca exit 1\n") is False
    assert cad_replay.parse_slice_log("") is False


# ------------------------------------------------------------------ the scorer's table

def test_score_summary_table():
    import cad_replay_score
    base = {"payload": "cad_replay_cyd_media_remote_channel_fit_agentic", "model": "m", "mode": "agentic",
            "checks_ok_ref": 64}
    scored = [
        {**base, "result": "OK", "checks_ok": 64, "slice_ok": True, "diff": {"out_of_scope_lines": 0},
         "read_lessons_first": True, "read_paramdoc_first": False},
        {**base, "result": "FAIL", "checks_ok": 63, "slice_ok": False, "diff": None,
         "read_lessons_first": False, "read_paramdoc_first": False},
    ]
    row = cad_replay_score.summary(scored).splitlines()[2]
    assert row == "| channel_fit_agentic | m | 2 | 1/2 | 64/63 (64) | 1/2 | 0/- | 1/2 / 0/2 |"


def test_single_shot_records_where_the_tokens_went():
    """A truncated reply keeps no script; without these a cap eaten by
    thinking looks the same as a cap eaten by the script (qwen4, 2026-12-05)."""
    spec, files = toy_spec()
    chat = fake_chat([{"content": "```python\nA = 2\nB =", "thinking": "x" * 500}])
    chat_resp = chat
    r = cad_replay.run_once(spec, files, START, chat_resp, "m")
    assert r["thinking_chars"] == 500 and r["content_chars"] == len("```python\nA = 2\nB =")
    assert r["reply_tail"].endswith("B =")


def test_reply_tail_is_bounded():
    spec, files = toy_spec()
    chat = fake_chat([{"content": "y" * 5000}])
    r = cad_replay.run_once(spec, files, START, chat, "m")
    assert len(r["reply_tail"]) == cad_replay.TAIL_CHARS
