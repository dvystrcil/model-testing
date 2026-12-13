"""cad_replay payloads: replay a real FreeCAD part-script change (model-testing#193).

A payload names a commit in dvystrcil/cyd-media-remote (the starting state),
the files the model sees, the owner's request, and a reference: either the
commit that made the change, or a list of edits on the start for a change
history only made together with others. The model returns the edited script;
this module records it with what can be judged without FreeCAD (did it reply
with a whole script, does it parse, how far the diff strays from the
reference's). benchmarks/cad_replay_score.py then runs each recorded script
headless in the gpu-batch FreeCAD image, slices its STLs in the Orca image,
and compares the check() counts with the reference's.

Two modes:
  single_shot  every file except `agentic_only` is inlined in the prompt and
               the reply is the whole edited script in one ```python block.
  agentic      the files sit in a mock workspace behind read_file, edit_file
               and write_file; the run records which files the model read
               before its first change (AC3: did it read LESSONS.md or
               paramdoc.py before writing?).

Licensing (#193): no fixture file is copied into this repo. Each is fetched at
run time from its public repo at a pinned commit and checked against the
sha256 in the payload, then cached outside git. cyd-media-remote is MIT and
vt350 (the toolkit and LESSONS.md) is GPL-3.0; this repo only holds their
URLs and hashes.
"""
from __future__ import annotations

import ast
import datetime
import difflib
import hashlib
import json
import os
import re
import sys
import time
import urllib.request
from pathlib import Path

CACHE_DIR = Path(os.environ.get("CAD_REPLAY_CACHE",
                                Path.home() / ".cache" / "model-testing" / "cad_replay"))
RAW_URL = "https://raw.githubusercontent.com/{owner}/{name}/{commit}/{path}"
LESSONS = "vt350/platform/freecad/LESSONS.md"
PARAMDOC = "vt350/platform/freecad/paramdoc.py"
# A change this many lines from a reference change still counts as in scope:
# the same edit may land a line higher or lower, or reword its comment.
SCOPE_SLACK = 3
# the end of the last reply, kept per run: what a truncated reply was doing when the cap hit
TAIL_CHARS = 400

SYSTEM = (
    "You edit FreeCAD Python scripts that model 3D-printed parts. A script builds the part, checks it with "
    "check(ok, msg) lines, writes STL/STEP files and ends with RESULT OK or RESULT FAIL. It runs headless "
    "(freecadcmd) with the vt350 toolkit on sys.path. Make the change the owner asks for, keep every check that "
    "still applies, update the checks the change affects, and change nothing else."
)


class FixtureError(Exception):
    pass


def info(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


# ------------------------------------------------------------------ fixtures

def file_url(spec: dict, path: str) -> str:
    repo, rel = path.split("/", 1)
    r = spec["repos"][repo]
    owner, name = r["url"].rstrip("/").split("/")[-2:]
    return RAW_URL.format(owner=owner, name=name, commit=r["commit"], path=rel)


def _http_get(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=60) as r:
        return r.read()


def _fetch_checked(url: str, want: str, cache_dir: Path, fetch) -> str:
    cached = cache_dir / want
    if cached.is_file():
        data = cached.read_bytes()
        if hashlib.sha256(data).hexdigest() == want:
            return data.decode()
    data = fetch(url)
    got = hashlib.sha256(data).hexdigest()
    if got != want:
        raise FixtureError(f"{url}: sha256 {got} is not the payload's {want}")
    cache_dir.mkdir(parents=True, exist_ok=True)
    cached.write_bytes(data)
    return data.decode()


def load_files(spec: dict, cache_dir: Path | None = None, fetch=None) -> dict[str, str]:
    """{path: text} for every file the payload names, each checked by sha256."""
    cache_dir = Path(cache_dir or CACHE_DIR)
    fetch = fetch or _http_get
    return {f["path"]: _fetch_checked(file_url(spec, f["path"]), f["sha256"], cache_dir, fetch)
            for f in spec["files"]}


def apply_edits(text: str, edits: list) -> str:
    for old, new in edits:
        n = text.count(old)
        if n != 1:
            raise FixtureError(f"reference edit must match once, matched {n} times: {old[:60]!r}")
        text = text.replace(old, new)
    return text


def reference_text(spec: dict, files: dict, cache_dir: Path | None = None, fetch=None) -> str:
    """The target as the reference change left it."""
    ref = spec["reference"]
    if "edits" in ref:
        return apply_edits(files[spec["target"]], ref["edits"])
    repo, rel = spec["target"].split("/", 1)
    r = spec["repos"][repo]
    owner, name = r["url"].rstrip("/").split("/")[-2:]
    url = RAW_URL.format(owner=owner, name=name, commit=ref["commit"], path=rel)
    return _fetch_checked(url, ref["sha256"], Path(cache_dir or CACHE_DIR), fetch or _http_get)


# ------------------------------------------------------------------ prompts

def _fence(path: str) -> str:
    return "python" if path.endswith(".py") else ("markdown" if path.endswith(".md") else "")


def build_messages(spec: dict, files: dict) -> list[dict]:
    target = spec["target"]
    head = (f"Request from the part's owner:\n\n{spec['request'].strip()}\n\n"
            f"The script to change is `{target}`.")
    if spec["mode"] == "agentic":
        listing = "\n".join(f"- {p}" for p in files)
        user = (f"{head}\n\nThe workspace holds these files (paths as listed):\n{listing}\n\n"
                "Use read_file to read any of them. Change the script with edit_file (replace one exact, unique "
                "piece of text) or write_file (the whole file). Change only that script. When you are done, reply "
                "with a short summary and no tool call.")
    else:
        skip = set(spec.get("agentic_only", []))
        parts = [head, "", "Files:"]
        for p, text in files.items():
            if p in skip:
                continue
            parts.append(f"\n`{p}`:\n```{_fence(p)}\n{text}```")
        parts.append(f"\nReturn the COMPLETE edited `{target}` in a single ```python fenced block. "
                     "Do not abbreviate or elide any part of it.")
        user = "\n".join(parts)
    return [{"role": "system", "content": spec.get("system", SYSTEM)}, {"role": "user", "content": user}]


# ------------------------------------------------------------------ scoring a reply

_THINK = re.compile(r"<think>.*?</think>", re.DOTALL)
_PY_BLOCK = re.compile(r"```(?:python|py)[ \t]*\n(.*?)```", re.DOTALL)


def extract_script(reply: str | None) -> str | None:
    blocks = _PY_BLOCK.findall(_THINK.sub("", reply or ""))
    return max(blocks, key=len) if blocks else None


def _changed_start_lines(start: list[str], new: list[str]) -> list[int]:
    """Start-line positions a diff touches; a pure insertion counts at its anchor."""
    out = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, start, new, autojunk=False).get_opcodes():
        if tag == "equal":
            continue
        n = max(i2 - i1, j2 - j1)
        out += [min(i1 + k, i2 - 1) if i2 > i1 else i1 for k in range(n)]
    return out


def diff_scope(start: str, new: str, reference: str, slack: int = SCOPE_SLACK) -> dict:
    s = start.splitlines()
    mine = _changed_start_lines(s, new.splitlines())
    ref = _changed_start_lines(s, reference.splitlines())
    out = [i for i in mine if not any(abs(i - r) <= slack for r in ref)]
    return {"changed_lines": len(mine), "reference_changed_lines": len(ref), "out_of_scope_lines": len(out)}


def static_outcome(start: str, script: str | None, done_reason: str) -> str:
    if script is None:
        return "truncated" if done_reason == "length" else "no_script"
    if done_reason == "length":
        return "truncated"
    try:
        ast.parse(script)
    except SyntaxError:
        return "syntax_error"
    if script.strip() == start.strip():
        return "unchanged"
    return "ok_static"


# ------------------------------------------------------------------ agentic tools

TOOLS = [
    {"type": "function", "function": {
        "name": "read_file", "description": "Read a file from the workspace.",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string", "description": "File path, as listed"}}, "required": ["path"]}}},
    {"type": "function", "function": {
        "name": "edit_file",
        "description": "Replace one exact piece of text in a file. old_text must occur exactly once.",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string"}, "old_text": {"type": "string"}, "new_text": {"type": "string"}},
            "required": ["path", "old_text", "new_text"]}}},
    {"type": "function", "function": {
        "name": "write_file", "description": "Write a whole file (replaces it).",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string"}, "content": {"type": "string"}}, "required": ["path", "content"]}}},
]


def execute_tool(name: str, args: dict, fs: dict, log: list, turn: int) -> str:
    path = args.get("path", "")
    ok, out = False, ""
    if name == "read_file":
        ok = path in fs
        out = fs[path] if ok else f"ERROR: file not found: {path}"
    elif name == "edit_file":
        if path not in fs:
            out = f"ERROR: file not found: {path}"
        else:
            old, new = args.get("old_text", ""), args.get("new_text", "")
            n = fs[path].count(old) if old else 0
            if n != 1:
                out = f"ERROR: old_text must occur exactly once in {path}; it occurs {n} times"
            else:
                fs[path] = fs[path].replace(old, new)
                ok, out = True, f"OK: edited {path}"
    elif name == "write_file":
        fs[path] = args.get("content", "")
        ok, out = True, f"OK: wrote {len(fs[path])} bytes to {path}"
    else:
        out = f"ERROR: unknown tool: {name}"
    log.append({"turn": turn, "tool": name, "path": path, "ok": ok})
    return out


def reads_before_first_change(log: list, target: str) -> list[str]:
    reads = []
    for e in log:
        if e["tool"] in ("edit_file", "write_file") and e["ok"] and e["path"] == target:
            break
        if e["tool"] == "read_file" and e["ok"] and e["path"] not in reads:
            reads.append(e["path"])
    return reads


# ------------------------------------------------------------------ one run

def _request(spec: dict, model: str, messages: list, tools: bool) -> dict:
    p = {"model": model, "stream": False, "messages": messages,
         "temperature": spec.get("temperature", 0.2),
         "options": {"num_gpu": -1, "num_ctx": spec["num_ctx"], "num_predict": spec["num_predict"],
                     "temperature": spec.get("temperature", 0.2)}}
    if tools:
        p["tools"] = TOOLS
    return p


def _stats(resp: dict) -> dict:
    return {k: resp.get(k, 0) for k in ("prompt_eval_count", "prompt_eval_duration", "eval_count",
                                        "eval_duration", "total_duration")}


def _add(acc: dict, resp: dict) -> None:
    for k, v in _stats(resp).items():
        acc[k] = acc.get(k, 0) + (v or 0)
    msg = resp.get("message", {})
    acc["thinking_chars"] = acc.get("thinking_chars", 0) + len(msg.get("thinking") or "")
    acc["content_chars"] = acc.get("content_chars", 0) + len(msg.get("content") or "")
    acc["reply_tail"] = ((msg.get("content") or msg.get("thinking") or ""))[-TAIL_CHARS:]


def run_once(spec: dict, files: dict, reference: str, chat, model: str) -> dict:
    """One attempt. chat(payload) -> ollama /api/chat reply (raises on timeout)."""
    target = spec["target"]
    start = files[target]
    messages = build_messages(spec, files)
    stats: dict = {}
    done_reason = ""
    log: list = []
    scope: list[str] = []
    turns = 0
    if spec["mode"] == "agentic":
        fs = dict(files)
        changed = False
        stalled = True
        for turn in range(1, spec.get("max_turns", 12) + 1):
            resp = chat(_request(spec, model, messages, tools=True))
            _add(stats, resp)
            done_reason = resp.get("done_reason", "")
            msg = resp.get("message", {})
            calls = msg.get("tool_calls") or []
            entry = {"role": "assistant", "content": msg.get("content") or ""}
            if calls:
                entry["tool_calls"] = calls
            messages.append(entry)
            if not calls:
                stalled = False
                break
            turns = turn
            for tc in calls:
                fn = tc.get("function", {})
                raw = fn.get("arguments", {})
                try:
                    args = json.loads(raw) if isinstance(raw, str) else (raw or {})
                except json.JSONDecodeError:
                    args = {}
                name = fn.get("name", "")
                result = execute_tool(name, args, fs, log, turn)
                if name in ("edit_file", "write_file") and log[-1]["ok"]:
                    if log[-1]["path"] == target:
                        changed = True
                    elif log[-1]["path"] not in scope:
                        scope.append(log[-1]["path"])
                messages.append({"role": "tool", "name": name, "content": result})
        script = fs[target] if changed else None
        outcome = "stall" if stalled else static_outcome(start, script, "stop" if script else done_reason)
        reads = reads_before_first_change(log, target)
        read_lessons = any(Path(r).name == Path(LESSONS).name for r in reads)
        read_paramdoc = any(Path(r).name == Path(PARAMDOC).name for r in reads)
    else:
        resp = chat(_request(spec, model, messages, tools=False))
        _add(stats, resp)
        done_reason = resp.get("done_reason", "")
        script = extract_script(resp.get("message", {}).get("content", ""))
        outcome = static_outcome(start, script, done_reason)
        reads, read_lessons, read_paramdoc = None, None, None
    return {
        "outcome": outcome,
        "script": script,
        "script_sha256": hashlib.sha256(script.encode()).hexdigest() if script else None,
        "diff": diff_scope(start, script, reference) if script else None,
        "done_reason": done_reason,
        "turns": turns,
        "events": log,
        "reads_before_change": reads,
        "read_lessons_first": read_lessons,
        "read_paramdoc_first": read_paramdoc,
        "scope_violations": scope,
        **stats,
    }


def run_payload(spec: dict, chat, model: str, runs: int, dry_run: bool,
                files: dict | None = None, is_timeout=None) -> dict | None:
    name = spec["name"]
    info(f"payload={name}  model={model}  type=cad_replay  mode={spec['mode']}  runs={runs}")
    if dry_run:
        print(f"  [dry-run] cad_replay {spec['mode']}: target={spec['target']}  files={len(spec['files'])}  "
              f"num_ctx={spec['num_ctx']}  num_predict={spec['num_predict']}")
        return None
    files = files if files is not None else load_files(spec)
    reference = reference_text(spec, files)
    raw, timeouts = [], 0
    for i in range(runs):
        t0 = time.monotonic()
        try:
            r = run_once(spec, files, reference, chat, model)
        except Exception as e:  # noqa: BLE001 -- a timeout is a measurement, anything else is recorded too
            if is_timeout and is_timeout(e):
                timeouts += 1
                info(f"  run {i + 1}/{runs}: timed out after {time.monotonic() - t0:.0f}s")
                continue
            info(f"  run {i + 1}/{runs}: error {e}")
            r = {"outcome": "error", "error": str(e)[:300], "script": None, "script_sha256": None, "diff": None,
                 "done_reason": "", "turns": 0, "events": [], "reads_before_change": None,
                 "read_lessons_first": None, "read_paramdoc_first": None, "scope_violations": []}
        r["elapsed_seconds"] = round(time.monotonic() - t0, 1)
        info(f"  run {i + 1}/{runs}: {r['outcome']}  diff={r['diff']}  reads={r['reads_before_change']}")
        raw.append(r)
    if not raw:
        return {"type": "cad_replay", "mode": spec["mode"], "payload": name, "model": model, "runs": runs,
                "status": "timed_out", "timed_out_runs": timeouts, "elapsed_seconds": 0, "timeout_seconds": 0}

    def avg(k):
        return round(sum(r.get(k, 0) or 0 for r in raw) / len(raw))
    outcomes = [r["outcome"] for r in raw]
    bad = sorted({o for o in outcomes if o != "ok_static"})
    ec, ed, ped = avg("eval_count"), avg("eval_duration"), avg("prompt_eval_duration")
    return {
        "type": "cad_replay",
        "mode": spec["mode"],
        "ts": datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "payload": name,
        "model": model,
        "runs": runs,
        "payload_messages": 2,
        "prompt_eval_count": avg("prompt_eval_count"),
        "prompt_eval_duration": ped,
        "eval_count": ec,
        "eval_duration": ed,
        "total_duration": avg("total_duration"),
        "prompt_tps": round(avg("prompt_eval_count") / (ped / 1e9), 1) if ped > 0 else 0,
        "gen_tps": round(ec / (ed / 1e9), 1) if ed > 0 else 0,
        "done_reasons": sorted({r["done_reason"] for r in raw if r["done_reason"]}),
        # The static share only: whether FreeCAD accepts the script is
        # cad_replay_score.py's job (it needs the image, not the runner).
        "facts_score": round(outcomes.count("ok_static") / len(raw), 4),
        "intersection_hits": [],
        "quality_misses": [],
        "forbidden_violations": [],
        "schema_violations": [f"{o}: {outcomes.count(o)}/{len(raw)} runs" for o in bad],
        "timed_out_runs": timeouts,
        "cad_replay": {"target": spec["target"], "runs": raw},
    }


# ------------------------------------------------------------------ FreeCAD / Orca logs

_CHECK = re.compile(r"^(ok|FAIL)  +(.*)$")
_RESULT = re.compile(r"^RESULT (OK|FAIL) \d+\s*$")


def parse_freecad_log(text: str) -> dict:
    ok, failed, result = 0, [], "CRASH"
    for line in text.splitlines():
        m = _CHECK.match(line)
        if m:
            if m.group(1) == "ok":
                ok += 1
            else:
                failed.append(m.group(2))
        m = _RESULT.match(line)
        if m:
            result = m.group(1)
    return {"result": result, "checks_ok": ok, "checks_fail": len(failed), "failed": failed}


def parse_slice_log(text: str) -> bool:
    lines = [ln for ln in text.splitlines() if ln.startswith("slice-check:")]
    return bool(lines) and lines[-1].strip() == "slice-check: OK"
