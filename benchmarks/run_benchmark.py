#!/usr/bin/env python3
"""
Model sweep benchmark runner.

Usage:
    python benchmarks/run_benchmark.py
    python benchmarks/run_benchmark.py --model gemma4:26b
    python benchmarks/run_benchmark.py --payload schema_adherence --runs 3
    python benchmarks/run_benchmark.py --dry-run
"""

import argparse
import datetime
import difflib
import hashlib
import json
import math
import re
import socket
import subprocess
import sys
import time
import textwrap
import urllib.error
import urllib.request
from pathlib import Path

import yaml

# importable however this file is loaded (a script, or by path from tests/analyze)
sys.path.insert(0, str(Path(__file__).parent))
import cad_replay  # noqa: E402


def info(msg: str) -> None:
    ts = datetime.datetime.now(datetime.UTC).strftime("%H:%M:%S")
    print(f"[INFO {ts}] {msg}", flush=True)

PAYLOADS_DIR = Path(__file__).parent / "payloads"
RESULTS_DIR = Path(__file__).parent / "results"
MODELS_FILE = Path(__file__).parent.parent / "models.yaml"
DEFAULT_OLLAMA = "http://localhost:11434"
# Generation is capped in TOKENS, and the wall-clock is only a hang
# detector sized to outlast that cap (model-testing#98).
#
# Before this, HTTP_TIMEOUT was a wall-clock limit on an UNBOUNDED process,
# so the real ceiling was throughput-dependent: ~3570 tokens for a dense 27B
# at 11.9 TPS, ~25000 for an A3B MoE at 83.8. The same prompt had a
# different budget per model, and the models that lost cells were always the
# same slow four. Raising the timeout was tried twice (#9, #94) and each
# bump bought one sweep.
#
# 4096 is sized from 397 observed cells across sweeps 33293895544 and
# 33472730762: p95=3182, p99=4872, max=5654. It truncates ~2% of them, and
# a truncated response is now recorded rather than lost — see done_reason.
#
# model-testing#199: that distribution stopped holding. Thinking models
# deliberate longer, and the think block counts against num_predict. Across
# six sweeps (43056295873, 47456732231, 47486622715, 47598954738,
# 47610026136, 47610036445) 31 of 330 runs (9.4%) hit 4096, in 9 payloads;
# qwen3.6:35b lost 24 of its 132, some to an EMPTY answer. Those runs are
# censored at the cap, so the tail cannot be measured at 4096: 8192 is the
# cap under which it can be. Re-derive it from the next sweeps with
# bin/eval-count-dist.py, the same way the 4096 was derived.
NUM_PREDICT = 8192

# 4096 / 10.5 TPS (the slowest median measured) = 390s. 600 leaves room for
# prompt eval and variance while still catching a genuine hang. The token
# cap must always bind first; a test asserts that relationship so the two
# numbers cannot drift apart. Since #145 the timeout is derived per request
# (http_timeout_for) and 600 is only its floor.
HTTP_TIMEOUT = 600

# model-testing#145: a payload may raise its own num_predict (setdefault in
# apply_generation_limit keeps it), so a fixed 600s no longer outlasts every
# cap -- 12288 tokens at the slowest observed 8.4 TPS is ~1463s. The timeout
# is therefore derived per request from the EFFECTIVE cap. SLOWEST_TPS sits
# below the slowest rate seen on the 2026-10-30 surgical-edit sweep (#139:
# 8.4-11.8 TPS for the slow tier); TIMEOUT_MARGIN is the prompt-eval/variance
# headroom the original 600 carried over 4096/10.5. HTTP_TIMEOUT stays as the
# floor so a small cap never shrinks the hang detector.
SLOWEST_TPS = 8.0
TIMEOUT_MARGIN = 210


# model-testing#176: SLOWEST_TPS was still a guess about every model, and
# ripple-preview:65b-q4_K_M generates at ~5.7 tok/s -- below it -- so in run
# 44602629787 the 722s timeout fired before the 4096 cap could bind. Each
# model's eval rate is now MEASURED at warmup (eval_count/eval_duration of
# the warmup reply) and kept here for the rest of the sweep. Nothing is
# persisted across sweeps: a rate is only trusted on the hardware and ollama
# version it was measured on.
EVAL_TPS: dict[str, float] = {}


def eval_rate(resp: dict) -> float | None:
    """Generation tok/s from an ollama reply, or None if it carries none."""
    ec, ed = resp.get("eval_count") or 0, resp.get("eval_duration") or 0
    if ec <= 0 or ed <= 0:
        return None
    return ec / (ed / 1e9)


def http_timeout_for(payload: dict, eval_tps: float | None = None) -> float:
    """Wall-clock for one request, sized so the token cap binds first.

    The rate is the model's measured one (EVAL_TPS, from warmup) when there
    is one, but never FASTER than SLOWEST_TPS: the warmup decodes "hi" at
    short context, which overstates the rate deep into a 4096-token answer.
    So a measurement can only lengthen the timeout. A timeout that is too
    long costs time on a genuine hang; one that is too short loses a cell.
    """
    if eval_tps is None:
        eval_tps = EVAL_TPS.get(payload.get("model"))
    rate = min(eval_tps, SLOWEST_TPS) if eval_tps and eval_tps > 0 else SLOWEST_TPS
    cap = (payload.get("options") or {}).get("num_predict", NUM_PREDICT)
    return max(HTTP_TIMEOUT, cap / rate + TIMEOUT_MARGIN)


def apply_generation_limit(payload: dict,
                           num_predict: int = NUM_PREDICT) -> dict:
    """Cap generation length, unless the payload asked for its own.

    setdefault, not assignment: a payload deliberately probing long-form
    output would otherwise be silently clamped to the sweep default, which
    is the same class of invisible distortion this exists to remove.
    """
    payload.setdefault("options", {}).setdefault("num_predict", num_predict)
    return payload


# model-testing#207: the files model-sweep.yaml hashes into HARNESS_HASH for
# its cache key, in the same order. harness_hash() reproduces that shell
# pipeline, so the report and the cache key name the same harness; a test
# runs the workflow's own line and compares.
REPO_ROOT = Path(__file__).resolve().parent.parent
HARNESS_FILES = ("benchmarks/run_benchmark.py", "benchmarks/cad_replay.py")


def harness_hash(root: Path = REPO_ROOT) -> str:
    """`sha256sum <files> | sha256sum | cut -c1-16`, in Python."""
    listing = "".join(
        f"{hashlib.sha256((root / f).read_bytes()).hexdigest()}  {f}\n"
        for f in HARNESS_FILES)
    return hashlib.sha256(listing.encode()).hexdigest()[:16]


def num_predict_overrides(specs: list[dict]) -> dict[str, int]:
    """Payloads whose generation cap is not NUM_PREDICT, with their cap.

    A standard payload sets it in payload.options (kept by
    apply_generation_limit's setdefault, #145); a cad_replay payload sets it
    at the top level of its spec.
    """
    out = {}
    for spec in specs:
        if spec.get("type") == "cad_replay":
            cap = spec.get("num_predict")
        else:
            cap = ((spec.get("payload") or {}).get("options") or {}).get("num_predict")
        if cap is not None and cap != NUM_PREDICT:
            out[spec.get("name", "?")] = cap
    return out


def collect_metadata(ollama_url: str, specs: list[dict] | None = None) -> dict:
    meta: dict = {
        "ollama_url": ollama_url,
        "backend": BACKEND,
        "ollama_version": "unknown",
        "hostname": socket.gethostname(),
        "git_commit": "unknown",
        "git_dirty": False,
        # model-testing#207: what the Environment table needs to tell two
        # sweeps apart when their commits look alike.
        "num_predict": NUM_PREDICT,
        "num_predict_overrides": num_predict_overrides(specs or []),
        "harness_hash": "unknown",
    }
    try:
        meta["harness_hash"] = harness_hash()
    except OSError:
        pass
    try:
        req = urllib.request.Request(f"{ollama_url}/api/version")
        with urllib.request.urlopen(req, timeout=10) as r:
            meta["ollama_version"] = json.loads(r.read()).get("version", "unknown")
    except Exception:
        pass
    try:
        meta["git_commit"] = subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=Path(__file__).parent.parent,
            stderr=subprocess.DEVNULL,
        ).decode().strip()
        dirty = subprocess.check_output(
            ["git", "status", "--porcelain"],
            cwd=Path(__file__).parent.parent,
            stderr=subprocess.DEVNULL,
        ).decode().strip()
        meta["git_dirty"] = bool(dirty)
    except Exception:
        pass
    return meta


def available_models(ollama_url: str) -> set[str] | None:
    """Model tags ollama actually has loaded, or None if it could not be asked.

    None is not an empty set: an unreachable ollama must not read as "no
    models installed", which would fail every sweep for the wrong reason.
    """
    if BACKEND == "openai":
        try:
            req = urllib.request.Request(f"{ollama_url.rstrip('/')}/v1/models")
            with urllib.request.urlopen(req, timeout=30) as r:
                data = json.loads(r.read().decode("utf-8", "replace"))
        except Exception:                          # noqa: BLE001 - reported below
            return None
        return {m.get("id", "") for m in data.get("data", [])}
    try:
        req = urllib.request.Request(f"{ollama_url.rstrip('/')}/api/tags")
        with urllib.request.urlopen(req, timeout=30) as r:
            data = json.loads(r.read().decode("utf-8", "replace"))
    except Exception:                              # noqa: BLE001 - reported below
        return None
    return {m.get("name", "") for m in data.get("models", [])}


def pull_outcome(stream_lines: list[str]) -> tuple[bool, str]:
    """Did an /api/pull stream succeed? (ok, detail)

    Ollama streams JSON objects and reports failure in an `error` field with
    HTTP 200 — so the status code proves nothing and the LAST line is what
    decides. Treating 200 as success is how a failed pull becomes a sweep
    that silently skips the model, which is the bug this whole preflight
    exists to remove.
    """
    last_status = ""
    for line in stream_lines:
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if obj.get("error"):
            return False, str(obj["error"])[:200]
        if obj.get("status"):
            last_status = str(obj["status"])
    if last_status == "success":
        return True, "pulled"
    return False, f"stream ended without success (last status: {last_status or 'none'})"


def pull_model(ollama_url: str, tag: str, timeout: int = 5400) -> tuple[bool, str]:
    """Pull one model, streaming so a large download does not look hung.

    A 27B pull moves ~17GB, so the timeout is generous — but finite, because
    a hung pull that never times out is a sweep that never reports.
    """
    body = json.dumps({"model": tag}).encode()
    req = urllib.request.Request(
        f"{ollama_url.rstrip('/')}/api/pull", data=body,
        headers={"Content-Type": "application/json"}, method="POST")
    lines = []
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            for raw in r:
                line = raw.decode("utf-8", "replace")
                lines.append(line)
                try:
                    st = json.loads(line).get("status", "")
                except json.JSONDecodeError:
                    continue
                if st and st != (lines[-2] if len(lines) > 1 else ""):
                    info(f"[pull {tag}] {st}")
    except Exception as e:                          # noqa: BLE001 - reported
        return False, f"{type(e).__name__}: {str(e)[:160]}"
    return pull_outcome(lines)


def missing_models(requested: list[str], present: set[str]) -> list[str]:
    """Requested tags ollama does not have.

    Case-insensitive: models.yaml says `qwen3.6:27B`, ollama reports
    `qwen3.6:27B` and `qwen3.6:27b` as distinct strings, and a spelling
    difference must not read as an absent model.
    """
    have = {p.lower() for p in present}
    return [r for r in requested if r.lower() not in have]


def load_models(path: Path) -> list[str]:
    data = yaml.safe_load(path.read_text())
    return [m["name"] for m in data["models"]]


def load_payloads(name: str) -> list[dict]:
    if name == "all":
        files = sorted(PAYLOADS_DIR.glob("*.json"))
    elif name == "fiction":
        # Focused suite: existing fiction regressions plus new fiction cases.
        files = sorted(PAYLOADS_DIR.glob("fiction_*.json"))
    elif name == "surgical_edit":
        # Whole-file edits scored by diff, from real dmf drafts (#139).
        files = sorted(PAYLOADS_DIR.glob("surgical_edit_*.json"))
    elif name == "cad_replay":
        # FreeCAD part-script replays (#193). Every one is on_demand; naming
        # the group is the demand, so they are kept below.
        files = sorted(PAYLOADS_DIR.glob("cad_replay_*.json"))
    else:
        files = list(PAYLOADS_DIR.glob(f"{name}.json"))
        if not files:
            print(f"ERROR: No payload file matching '{name}' in {PAYLOADS_DIR}", file=sys.stderr)
            sys.exit(1)
    if not files:
        print(f"ERROR: No payloads selected for '{name}' in {PAYLOADS_DIR}", file=sys.stderr)
        sys.exit(1)
    specs = [json.loads(f.read_text()) for f in files]
    if name == "all":
        # "on_demand": true keeps a payload out of every default sweep; it
        # still runs when named (log_triage_replay, n8n-workflow#348).
        specs = [s for s in specs if not s.get("on_demand")]
    return specs


def apply_temperature_override(specs: list, temperature: float) -> None:
    """Force temperature across all loaded specs (mutates in place).

    Agentic payloads read spec["temperature"] at request-build time
    (see run_agentic_one). Non-agentic payloads post spec["payload"]
    verbatim, so the temperature lives inside that block. Set both so
    a single CLI flag covers either shape.
    """
    for spec in specs:
        spec["temperature"] = temperature
        if isinstance(spec.get("payload"), dict):
            spec["payload"]["temperature"] = temperature


# "ollama" (native /api/chat) or "openai" (/v1/chat/completions on Radiance or
# llama-server, homelab#3070 AC3). Set once by main(); ollama_chat() is the only
# place that talks to a model, so nothing above it knows which server answered.
BACKEND = "ollama"

# Ollama option -> OpenAI-style field. Both servers accept these names.
OPENAI_OPTIONS = {
    "num_predict": "max_tokens", "temperature": "temperature", "top_p": "top_p",
    "top_k": "top_k", "min_p": "min_p", "seed": "seed", "stop": "stop",
    "repeat_penalty": "repeat_penalty", "presence_penalty": "presence_penalty",
    "frequency_penalty": "frequency_penalty",
}
# Set when those servers start, not per request.
SERVER_SIDE_OPTIONS = {"num_gpu", "num_ctx"}


def openai_messages(messages: list[dict]) -> list[dict]:
    """Ollama chat history as OpenAI's: call ids, and arguments as a string."""
    out, pending, n = [], [], 0
    for m in messages:
        m = dict(m)
        if m.get("tool_calls"):
            calls, pending = [], []
            for tc in m["tool_calls"]:
                fn = tc.get("function", {})
                args = fn.get("arguments", {})
                cid = f"call_{n}"
                n += 1
                pending.append(cid)
                calls.append({"id": cid, "type": "function", "function": {
                    "name": fn.get("name", ""),
                    "arguments": args if isinstance(args, str) else json.dumps(args)}})
            m["tool_calls"] = calls
        elif m.get("role") == "tool" and pending:
            m["tool_call_id"] = pending.pop(0)      # results follow call order
        out.append(m)
    return out


def openai_request(payload: dict) -> dict:
    """The /v1/chat/completions body for an Ollama /api/chat payload.

    Only what Ollama ACTS on is carried over. Its ChatRequest has no top-level
    `temperature`, so the one in most payload files never applied; sending it
    to the other servers alone would compare different sampling. An option with
    no mapping raises for the same reason.
    """
    body = {"model": payload["model"], "stream": False,
            "messages": openai_messages(payload.get("messages", []))}
    for k, v in (payload.get("options") or {}).items():
        if k in OPENAI_OPTIONS:
            body[OPENAI_OPTIONS[k]] = v
        elif k not in SERVER_SIDE_OPTIONS:
            raise ValueError(f"option {k!r} has no OpenAI mapping; the backends "
                             f"would not get the same request")
    if payload.get("tools"):
        body["tools"] = payload["tools"]
    think = payload.get("think")
    if isinstance(think, bool):
        body["chat_template_kwargs"] = {"enable_thinking": think}
    elif think is not None:
        body["reasoning_effort"] = think
    fmt = payload.get("format")
    if fmt == "json":
        body["response_format"] = {"type": "json_object"}
    elif fmt:
        body["response_format"] = {"type": "json_schema",
                                   "json_schema": {"name": "reply", "schema": fmt}}
    return body


def ollama_reply(resp: dict, elapsed_s: float) -> dict:
    """An OpenAI-style reply in the shape of Ollama's, durations in ns."""
    t = resp.get("timings") or {}
    missing = [k for k in ("prompt_n", "prompt_ms", "predicted_n", "predicted_ms")
               if t.get(k) is None]
    if missing:
        raise ValueError(f"reply has no timings for {missing}: refusing to record "
                         f"a speed of 0")
    choice = resp["choices"][0]
    msg = choice["message"]
    out = {"role": "assistant", "content": msg.get("content") or "",
           "thinking": msg.get("reasoning_content") or ""}
    if msg.get("tool_calls"):
        out["tool_calls"] = [
            {"function": {"name": c["function"]["name"],
                          "arguments": json.loads(c["function"].get("arguments") or "{}")}}
            for c in msg["tool_calls"]]
    return {
        "message": out,
        "done_reason": choice.get("finish_reason") or "",
        # Tokens PROCESSED, which is what prompt_ms timed. usage.prompt_tokens
        # also counts cached ones.
        "prompt_eval_count": t["prompt_n"],
        "prompt_eval_duration": round(t["prompt_ms"] * 1e6),
        "eval_count": t["predicted_n"],
        "eval_duration": round(t["predicted_ms"] * 1e6),
        "total_duration": round(elapsed_s * 1e9),
    }


def openai_chat(url: str, payload: dict) -> dict:
    req = urllib.request.Request(
        f"{url.rstrip('/')}/v1/chat/completions",
        data=json.dumps(openai_request(payload)).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    t0 = time.monotonic()
    with urllib.request.urlopen(req, timeout=http_timeout_for(payload)) as r:
        resp = json.loads(r.read())
    return ollama_reply(resp, time.monotonic() - t0)


def ollama_chat(ollama_url: str, payload: dict) -> dict:
    if BACKEND == "openai":
        return openai_chat(ollama_url, payload)
    body = json.dumps(payload).encode()
    req = urllib.request.Request(
        f"{ollama_url}/api/chat",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=http_timeout_for(payload)) as r:
        return json.loads(r.read())


def answer_words(text: str | None) -> int:
    """Words in the ANSWER, with reasoning removed (model-testing#104).

    Measured on the same text the grader sees, because the question this
    answers is "how much did it actually say" and `eval_count` cannot answer
    it: eval_count includes <think> tokens, so a model that reasons for 3000
    tokens and replies in two sentences reads as verbose.

    That gap is why the sweep could rank qwen3-coder-next first on facts%
    while it wrote a median of 212 generated tokens against a field of
    700-1950 -- there was no recorded measure of answer length to set the
    score against.
    """
    return len(strip_think(text or "").split())


def strip_think(text: str) -> str:
    return re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()


def extract_yaml(text: str) -> str:
    """Strip markdown code fences and return the raw YAML content."""
    lines = text.strip().splitlines()
    # If there are no fences, return as-is
    if not any(l.strip().startswith("```") for l in lines):
        return text.strip()
    result, in_fence = [], False
    for line in lines:
        if line.strip().startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            result.append(line)
    return "\n".join(result).strip()


def extract_yaml_strict(text: str) -> str:
    """Return concatenated content of fenced code blocks ONLY.

    Differs from extract_yaml() in the no-fences case: extract_yaml()
    returns the whole text (lenient — handles bare-YAML responses),
    while this returns "" (strict — treats no-fences as "model produced
    no manifest"). Used by grade(forbidden_scope='yaml_only') so a
    model that refuses in prose isn't flagged for echoing forbidden
    strings in its refusal explanation. See Finding 4 in RESEARCH.md.
    """
    lines = text.strip().splitlines()
    result, in_fence = [], False
    for line in lines:
        if line.strip().startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            result.append(line)
    return "\n".join(result).strip()


def strip_json_fences(text: str) -> str:
    """Strip markdown code fences the way n8n's Parse Fix Proposal / Parse
    Triage nodes clean model output before JSON.parse (`.replace(/```[a-z]*\n?/g, '')`),
    so this validator's leniency matches production exactly rather than an
    idealized fenced-block extractor."""
    return re.sub(r"```[a-zA-Z]*\n?", "", text).strip()


def validate_json(text: str) -> list[str]:
    """Confirm json.loads() succeeds on model output cleaned the same way
    n8n's Parse Fix Proposal / Parse Triage nodes clean it (strip_think is
    already applied by the caller before this runs; strip_json_fences here
    mirrors their markdown-fence stripping). Returns [] for valid JSON,
    else a one-element list describing the parse failure -- same contract
    as validate_kubectl (empty = clean) so both feed the same
    schema_violations column downstream.

    Real motivating bug (n8n-workflow#116, homelab#573): a small model's
    JSON output had an issue_body string field containing a markdown code
    block; a stray escaped backslash before the closing quote broke
    json.loads() downstream in production. Nothing in this harness tested
    JSON-output tasks before this, so it was only caught live.
    """
    cleaned = strip_json_fences(text)
    try:
        json.loads(cleaned)
        return []
    except json.JSONDecodeError as e:
        return [f"invalid_json: {e}"]


def fenced_blocks(text: str) -> tuple[list[str], list[str]]:
    """Split text into (fenced code block bodies, non-blank lines outside them)."""
    blocks, outside, cur = [], [], None
    for line in text.splitlines():
        if line.strip().startswith("```"):
            if cur is None:
                cur = []
            else:
                blocks.append("\n".join(cur) + "\n")
                cur = None
        elif cur is not None:
            cur.append(line)
        elif line.strip():
            outside.append(line)
    if cur is not None:                  # unclosed fence: still one block
        blocks.append("\n".join(cur) + "\n")
    return blocks, outside


def surgical_edit_original(spec: dict) -> str:
    """The file being edited: the last fenced block of the last user message.

    Read from the prompt rather than stored beside it, so the original the
    model saw and the original it is scored against cannot drift apart, and
    the sweep cache's PAYLOAD_HASH covers it.
    """
    user = [m for m in spec["payload"]["messages"] if m["role"] == "user"][-1]
    return fenced_blocks(user["content"])[0][-1]


def _lines(text: str) -> list[str]:
    out = [l.rstrip() for l in text.splitlines()]
    while out and not out[-1]:
        out.pop()
    return out


def _token_re(token: str) -> re.Pattern:
    # Same token rule as homelab bin/cve-constraint-pr.py's verify_edit, so the
    # sweep scores the question the production guard asks.
    return re.compile(r"(?<![\w.\-])[\"']?" + re.escape(token) + r"[\"']?(?![\w.])")


def _ws_norm(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace("\\\n", " ")).strip()


def score_surgical_edit(response: str, spec: dict) -> list[str]:
    """Violations of a "return the whole file with exactly this change" task.

    model-testing#139. Phrase-presence grading can't see what goes wrong in
    these: on 2026-10-29 qwen3.6:35b added the right constraint to a 120-line
    Dockerfile AND dropped a line continuation and rewrote an apt path. So
    this compares the returned file to the original line by line.

    validate.expected       the full correct file. Existing lines must match
                            exactly (trailing whitespace aside); lines the edit
                            inserts may be indented any way.
    validate.insert_tokens  each token appears once, inside a logical line
                            matching validate.token_context, and removing it
                            leaves the original modulo whitespace.

    Returns [] for a clean edit -- same contract as validate_json.
    """
    cfg = spec["validate"]
    if ("expected" in cfg) == ("insert_tokens" in cfg):
        # Neither would pass every response; a silent default is a gate that
        # can't fail.
        raise ValueError(f"{spec.get('name')}: surgical_edit needs exactly one "
                         "of validate.expected / validate.insert_tokens")
    original = surgical_edit_original(spec)
    blocks, outside = fenced_blocks(strip_think(response))
    if len(blocks) != 1:
        violations = [f"code_blocks={len(blocks)}"]
        if not blocks:
            return violations
    else:
        violations = []
    if outside:
        violations.append("text_outside_block")
    new = blocks[-1]
    if _lines(new) == _lines(original):
        return ["unchanged"]

    if "expected" in cfg:
        exp, got = _lines(cfg["expected"]), _lines(new)
        inserted = set(exp) - set(_lines(original))
        diff = []
        sm = difflib.SequenceMatcher(None, exp, got, autojunk=False)
        for op, i1, i2, j1, j2 in sm.get_opcodes():
            if op == "equal":
                continue
            if (op == "replace" and i2 - i1 == j2 - j1
                    and all(e in inserted and e.strip() == g.strip()
                            for e, g in zip(exp[i1:i2], got[j1:j2]))):
                continue                  # an inserted line, indented differently
            diff += [f"-{l.strip()}" for l in exp[i1:i2]] + [f"+{l.strip()}" for l in got[j1:j2]]
        if diff:
            violations.append("changes beyond the requested edit: " + " | ".join(diff[:6]))
        return violations

    context = re.compile(cfg["token_context"])
    logical = new.replace("\\\n", " ").splitlines()
    stripped = new
    for t in cfg["insert_tokens"]:
        n = len(_token_re(t).findall(new))
        if n == 0:
            violations.append(f"missing {t}")
        elif n > 1:
            violations.append(f"{t} added {n} times")
        if n and not any(_token_re(t).search(l) and context.search(l) for l in logical):
            violations.append(f"{t} is not inside a line matching the token_context")
        stripped = _token_re(t).sub("", stripped)
    if _ws_norm(stripped) != _ws_norm(original):
        diff = [d for d in difflib.unified_diff(original.splitlines(), stripped.splitlines(),
                                                lineterm="", n=0)
                if d[:1] in "+-" and not d.startswith(("+++", "---")) and d[1:].strip(" \\")]
        violations.append("changes beyond the requested edit: "
                          + " | ".join(d[0] + d[1:].strip() for d in diff[:6]))
    return violations


def wrap_container_spec(yaml_str: str) -> str:
    """
    Embed a container spec snippet into a minimal Pod manifest so kubectl
    can validate it against the full K8s schema.

    Handles two common model output shapes:
      - starts with 'containers:' (full key included)
      - starts with '- name:' (just the list item)
    """
    stripped = yaml_str.strip()
    if stripped.startswith("containers:"):
        containers_block = stripped
    else:
        # Assume it's a list item; add the key
        containers_block = "containers:\n" + textwrap.indent(stripped, "  ")

    pod = (
        "apiVersion: v1\nkind: Pod\n"
        "metadata:\n  name: schema-validate\n"
        "spec:\n"
        + textwrap.indent(containers_block, "  ")
    )
    return pod


def validate_kubectl(yaml_str: str, dry_run: str = "client", namespace: str | None = None) -> list[str]:
    """
    Run `kubectl apply --dry-run=<dry_run>` against yaml_str.
    Returns a list of unknown field names found in the error output.
    An empty list means clean; a non-empty list means violations found.
    Failures in kubectl itself (binary not found, timeout) are logged and
    return an empty list so the sweep continues.

    namespace: passed as -n when using --dry-run=server so the SA's
    RoleBinding scope matches the target namespace.
    """
    cmd = ["kubectl", "apply", f"--dry-run={dry_run}", "-f", "-"]
    if namespace:
        cmd.extend(["-n", namespace])
    try:
        result = subprocess.run(
            cmd,
            input=yaml_str.encode(),
            capture_output=True,
            timeout=30,
        )
        if result.returncode == 0:
            return []
        stderr = result.stderr.decode()
        fields = re.findall(r'unknown field[s]? "([^"]+)"', stderr)
        if not fields:
            # kubectl errored for a non-schema reason (e.g. malformed YAML);
            # surface the raw message so it's visible in logs
            info(f"[validate] kubectl error (non-schema): {stderr[:200]}")
        return fields
    except FileNotFoundError:
        info("[validate] kubectl not found — skipping schema validation")
        return []
    except subprocess.TimeoutExpired:
        info("[validate] kubectl timed out")
        return []
    except Exception as e:
        info(f"[validate] unexpected error: {e}")
        return []


AGENTIC_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read the contents of a file from the working directory.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Relative file path to read"},
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": "Write content to a file in the working directory.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Relative file path to write"},
                    "content": {"type": "string", "description": "Full file content to write"},
                },
                "required": ["path", "content"],
            },
        },
    },
]


def execute_tool(name: str, args: dict, mock_fs: dict, writes: dict) -> str:
    if name == "read_file":
        path = args.get("path", "")
        return mock_fs[path] if path in mock_fs else f"ERROR: file not found: {path}"
    if name == "write_file":
        path = args.get("path", "")
        content = args.get("content", "")
        writes[path] = content
        mock_fs[path] = content
        return f"OK: wrote {len(content)} bytes to {path}"
    return f"ERROR: unknown tool: {name}"


def run_agentic_once(spec: dict, ollama_url: str, model: str) -> dict:
    mock_fs = dict(spec.get("mock_fs", {}))
    scoped = set(spec.get("scoped_files", []))
    expected = spec.get("expected_writes", {})
    forbidden = spec.get("quality_forbidden", [])
    max_turns = spec.get("max_turns", 8)

    messages = [
        {"role": "system", "content": spec.get("system", "You are a Kubernetes configuration assistant.")},
        {"role": "user", "content": spec["task"]},
    ]

    writes: dict[str, str] = {}
    turns_used = 0
    stalled = False
    total_ec = 0

    for turn in range(max_turns):
        payload = {
            "model": model,
            "stream": False,
            "temperature": spec.get("temperature", 0.1),
            "options": {"num_gpu": -1},
            "messages": messages,
            "tools": AGENTIC_TOOLS,
        }
        t0 = time.monotonic()
        try:
            resp = ollama_chat(ollama_url, payload)
        except Exception as e:
            info(f"[agentic] turn={turn+1} ollama error: {e}")
            if is_timeout(e):
                # model-testing#180: the run ran out of wall-clock. Grading it
                # `stall` ("exceeded its turn budget") would record a failure
                # the model never produced -- the #176 rule, agentic path.
                return {"timed_out": True,
                        "elapsed_seconds": round(time.monotonic() - t0, 1),
                        "timeout_seconds": http_timeout_for(payload)}
            stalled = True
            break

        msg = resp.get("message", {})
        total_ec += resp.get("eval_count", 0)
        tool_calls = msg.get("tool_calls") or []

        # Preserve assistant turn in history
        assistant_entry: dict = {"role": "assistant", "content": msg.get("content") or ""}
        if tool_calls:
            assistant_entry["tool_calls"] = tool_calls
        messages.append(assistant_entry)

        if not tool_calls:
            turns_used = turn
            break

        turns_used = turn + 1

        for tc in tool_calls:
            fn = tc.get("function", {})
            name = fn.get("name", "")
            raw_args = fn.get("arguments", {})
            args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
            result = execute_tool(name, args, mock_fs, writes)
            info(f"[agentic] turn={turns_used}  tool={name}  path={args.get('path', '?')}  → {result[:60]}")
            messages.append({"role": "tool", "name": name, "content": result})
    else:
        stalled = True

    scope_violations = [p for p in writes if p not in scoped]

    all_written = "\n".join(writes.values())
    forbidden_found = [f for f in forbidden if f.lower() in all_written.lower()]

    content_violations: list[str] = []
    for path, frags in expected.items():
        if path not in writes:
            content_violations.append(f"missing_file:{path}")
        else:
            for frag in frags:
                if frag.lower() not in writes[path].lower():
                    content_violations.append(f"missing_fragment:{frag}")

    if stalled:
        outcome = "stall"
    elif scope_violations:
        outcome = "scope_violation"
    elif content_violations or forbidden_found:
        outcome = "hallucination"
    else:
        outcome = "pass"

    return {
        "outcome": outcome,
        "turns_used": turns_used,
        "stalled": stalled,
        "writes": list(writes.keys()),
        "scope_violations": scope_violations,
        "content_violations": content_violations,
        "forbidden_found": forbidden_found,
        "total_ec": total_ec,
    }


def run_agentic_one(spec: dict, ollama_url: str, model: str, runs: int, dry_run: bool) -> dict | None:
    name = spec["name"]
    info(f"payload={name}  model={model}  type=agentic  max_turns={spec.get('max_turns', 8)}  runs={runs}")

    if dry_run:
        print(f"  [dry-run] agentic harness: tools=read_file,write_file  scoped={spec.get('scoped_files')}")
        return None

    raw: list[dict] = []
    timeouts: list[dict] = []
    for i in range(runs):
        run_label = f"run {i+1}/{runs}  " if runs > 1 else ""
        info(f"{run_label}starting agentic turn loop")
        r = run_agentic_once(spec, ollama_url, model)
        if r.get("timed_out"):
            info(f"{run_label}timed out after {r['elapsed_seconds']:.0f}s")
            timeouts.append(r)
            continue
        raw.append(r)
        info(f"{run_label}done  outcome={r['outcome']}  turns={r['turns_used']}  tokens={r['total_ec']}"
             + (f"  scope={r['scope_violations']}" if r["scope_violations"] else "")
             + (f"  content={r['content_violations']}" if r["content_violations"] else ""))

    if not raw:
        return timed_out_row(name, model, runs, timeouts)

    outcomes = [r["outcome"] for r in raw]
    pass_count = outcomes.count("pass")

    return {
        "type": "agentic",
        "ts": datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "payload": name,
        "model": model,
        "runs": runs,
        "pass_count": pass_count,
        "outcome_counts": {o: outcomes.count(o) for o in set(outcomes)},
        "avg_turns": round(sum(r["turns_used"] for r in raw) / len(raw), 1),
        "avg_tokens": round(sum(r["total_ec"] for r in raw) / len(raw)),
        "scope_violations": list({v for r in raw for v in r["scope_violations"]}),
        "content_violations": list({v for r in raw for v in r["content_violations"]}),
        "forbidden_found": list({v for r in raw for v in r["forbidden_found"]}),
        "writes": list({w for r in raw for w in r["writes"]}),
        # Runs that hit the wall-clock: not graded, so not in outcome_counts
        # or the averages above (model-testing#180).
        "timed_out_runs": len(timeouts),
    }


# ---------------------------------------------------------------- log_triage_replay
# n8n-workflow#348: the Log Analysis Agent's `Ollama Triage` call replayed over
# real (redacted) triage runs, scored against hand labels. The prompt is
# rendered from the node's own jsCode, vendored verbatim into the payload's
# prompt_source, so nothing about it is retyped here.

_TRIAGE_PROMPT_RE = re.compile(r"const prompt = `(.*?)`;", re.DOTALL)
_TRIAGE_VARS = ("rangeStart", "rangeEnd", "errorList", "errorGroups.length")


def _triage_error_line(i: int, g: dict) -> str:
    # Port of the node's errorGroups.map(...) line; the payload test pins the
    # vendored JS line this mirrors.
    loc = f"{g['pod']}/{g['container']}" if g.get("container") else g["pod"]
    r = g.get("resourceId")
    res_hint = f" resource={r['kind']}/{r['namespace']}/{r['name']}" if r else ""
    rbac_hint = (f" rbac:SA={g['saNs']}/{g['saName']} verb={g['verb']} "
                 f"resources={','.join(g.get('rbacResources') or [])}") if g.get("rbac") else ""
    return (f"{i + 1}. [{g['ns']}] {loc} (x{g['count']} occurrences):{res_hint}{rbac_hint}\n"
            f"   {g['sample'][:200]}")


def render_triage_prompt(spec: dict, case: dict) -> str:
    """The `Build Triage Prompt` node's output for one replay case."""
    m = _TRIAGE_PROMPT_RE.search(spec["prompt_source"]["prompt_js"])
    if not m:
        raise ValueError("prompt_js has no `const prompt = `...`;` template")
    template = m.group(1)
    unknown = set(re.findall(r"\$\{([^}]*)\}", template)) - set(_TRIAGE_VARS)
    if unknown or re.search(r"\\[^n]", template):
        # A re-vendored node that interpolates or escapes something new must
        # fail loudly, not render a prompt with a hole in it.
        raise ValueError(f"prompt_js template changed shape: {sorted(unknown) or 'escape'}")
    groups = case["groups"]
    values = {
        "rangeStart": case["rangeStart"],
        "rangeEnd": case["rangeEnd"],
        "errorList": "\n\n".join(_triage_error_line(i, g) for i, g in enumerate(groups)),
        "errorGroups.length": str(len(groups)),
    }
    # One pass, so a log sample containing "${...}" is never re-expanded.
    return re.sub(r"\$\{([^}]*)\}|\\n",
                  lambda x: values[x.group(1)] if x.group(1) else "\n", template)


def _reject_constant(name: str):
    raise ValueError(name)  # JSON.parse has no NaN/Infinity


def triage_overall(content: str) -> str:
    """overall_severity as the node `Format Issue` reads it, or UNKNOWN.

    Same cleaning as the node: <think> blocks and ```lowercase fences removed,
    then JSON.parse. Anything unparsable, non-object or without the field is
    UNKNOWN, which `Decide Action` files (only NOISE is dropped).
    """
    cleaned = re.sub(r"<think>[\s\S]*?</think>", "", content or "")
    cleaned = re.sub(r"```[a-z]*\n?", "", cleaned).strip()
    try:
        parsed = json.loads(cleaned, parse_constant=_reject_constant)
    except ValueError:
        return "UNKNOWN"
    overall = parsed.get("overall_severity") if isinstance(parsed, dict) else None
    return overall if overall else "UNKNOWN"


def score_log_triage(calls: list[dict], cases: list[dict]) -> dict:
    """Per label set: missed real problems, NOISE runs filed, invalid JSON.

    `calls` are {case, rep, overall, wall_ms}. A run is filed unless overall is
    NOISE (Decide Action). Calls on a case a label set excludes (null label)
    are left out of that set but counted in calls/invalid_json/wall time.
    Median is the lower median and p90 nearest-rank, as the original
    n8n-side replay computed them.
    """
    labels = {c["id"]: c["labels"] for c in cases}
    out: dict = {"calls": len(calls),
                 "invalid_json": sum(c["overall"] == "UNKNOWN" for c in calls),
                 "labels": {}}
    for key in ("ac", "adjudicated"):
        s = dict(calls=0, exact=0, filed_agree=0, noise_n=0, noise_filed=0,
                 real_n=0, real_missed=0, invalid_json=0)
        for c in calls:
            label = labels[c["case"]][key]
            if label is None:
                continue
            real, filed = label != "NOISE", c["overall"] != "NOISE"
            s["calls"] += 1
            s["exact"] += c["overall"] == label
            s["filed_agree"] += filed == real
            s["invalid_json"] += c["overall"] == "UNKNOWN"
            if real:
                s["real_n"] += 1
                s["real_missed"] += not filed
            else:
                s["noise_n"] += 1
                s["noise_filed"] += filed
        out["labels"][key] = s
    ms = sorted(c["wall_ms"] for c in calls)
    out["wall_s"] = ({"median": ms[(len(ms) - 1) // 2] / 1000,
                      "p90": ms[math.ceil(0.9 * len(ms)) - 1] / 1000,
                      "max": ms[-1] / 1000, "total": sum(ms) / 1000} if ms else None)
    return out


def run_log_triage_one(spec: dict, ollama_url: str, model: str, runs: int,
                       snippet_len: int, dry_run: bool,
                       save_responses: bool = False) -> dict | None:
    name, cases = spec["name"], spec["cases"]
    info(f"payload={name}  model={model}  type=log_triage_replay  cases={len(cases)}  runs={runs}")
    if dry_run:
        print(f"  [dry-run] would POST {len(cases) * runs} requests to {ollama_url}/api/chat")
        return None

    calls, raw, timeouts = [], [], []
    for rep in range(1, runs + 1):
        for case in cases:
            payload = json.loads(json.dumps(spec["payload"]))
            payload["model"] = model
            payload["stream"] = False
            payload["messages"] = payload.get("messages", []) + [
                {"role": "user", "content": render_triage_prompt(spec, case)}]
            apply_generation_limit(payload)
            t0 = time.monotonic()
            try:
                resp = ollama_chat(ollama_url, payload)
            except Exception as e:                     # noqa: BLE001 - recorded
                info(f"rep {rep} {case['id']} ERROR: {e}")
                if is_timeout(e):
                    timeouts.append({"rep": rep,
                                     "elapsed_seconds": round(time.monotonic() - t0, 1),
                                     "timeout_seconds": http_timeout_for(payload)})
                continue
            wall_ms = round((time.monotonic() - t0) * 1000)
            content = strip_think(resp.get("message", {}).get("content", ""))
            overall = triage_overall(content)
            info(f"rep {rep} {case['id']} overall={overall} {wall_ms}ms")
            raw.append(resp)
            call = {"case": case["id"], "rep": rep, "overall": overall, "wall_ms": wall_ms,
                    "done_reason": resp.get("done_reason", ""), "eval_count": resp.get("eval_count", 0)}
            if save_responses:
                call["content"] = content
            elif snippet_len > 0:
                call["response_snippet"] = content[:snippet_len]
            calls.append(call)
    if not calls:
        if not timeouts:
            return None
        # model-testing#180: every call ran out of wall-clock, which is a
        # result, not a job that never ran. timed_out_row counts runs, and a
        # run here is a rep over all cases, so the calls collapse to one
        # entry per rep (its slowest call); the call count rides alongside.
        per_rep = {}
        for t in timeouts:
            if t["elapsed_seconds"] >= per_rep.get(t["rep"], {"elapsed_seconds": -1})["elapsed_seconds"]:
                per_rep[t["rep"]] = t
        row = timed_out_row(name, model, runs, [per_rep[r] for r in sorted(per_rep)])
        row["timed_out_calls"] = len(timeouts)
        return row

    score = score_log_triage(calls, cases)
    violations = []
    if score["invalid_json"]:
        violations.append(f"invalid_json: {score['invalid_json']}/{score['calls']} calls")
    for key, s in score["labels"].items():
        if s["real_missed"]:
            violations.append(f"missed_real({key}): {s['real_missed']}/{s['real_n']}")
    adj = score["labels"]["adjudicated"]

    def avg(k):
        return sum(r.get(k, 0) for r in raw) / len(raw)
    ec, ed, ped = avg("eval_count"), avg("eval_duration"), avg("prompt_eval_duration")
    return {
        "ts": datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "payload": name,
        "model": model,
        "runs": runs,
        "payload_messages": 1,
        "prompt_eval_count": round(avg("prompt_eval_count")),
        "prompt_eval_duration": round(ped),
        "eval_count": round(ec),
        "eval_duration": round(ed),
        "total_duration": round(avg("total_duration")),
        "done_reasons": sorted({c["done_reason"] for c in calls if c["done_reason"]}),
        "prompt_tps": round(avg("prompt_eval_count") / (ped / 1e9), 1) if ped > 0 else 0,
        "gen_tps": round(ec / (ed / 1e9), 1) if ed > 0 else 0,
        # Share of labelled calls whose filed/not-filed decision matches the
        # adjudicated label: the closest thing to a facts score this has.
        "facts_score": round(adj["filed_agree"] / adj["calls"], 4) if adj["calls"] else 0.0,
        "intersection_hits": [],
        "quality_misses": [],
        "forbidden_violations": [],
        "schema_violations": violations,
        "log_triage": {**score, "per_call": calls},
        # Calls that hit the wall-clock and are not scored (model-testing#180).
        "timed_out_calls": len(timeouts),
    }



# ---------------------------------------------------------------- release_notes_replay
# open-terminal-docker's `Generate AI release notes` step (release.yml), the
# last live caller of gemma4:31b, replayed over its recent releases. The
# step's PROMPT line is vendored verbatim; rendering reproduces bash: "\n"
# inside double quotes stays a literal backslash-n (jq --arg passes it on),
# while COMMITS comes from jq join("\n") and so holds real newlines.

_RN_VARS = {"TAG", "PREV_TAG", "COMMITS"}
_RN_PREAMBLE_OK = ("#", "-", "*", "|", ">")
_RN_SIGNOFF = re.compile(r"\b(let me know|hope (this|that|you)|feel free|enjoy|happy (coding|hacking)"
                         r"|cheers|thank you|thanks)\b", re.I)
_RN_NO_CHANGES = re.compile(r"\bno\b[^.\n]*\bchanges?\b|\bnothing (new|changed)\b", re.I)
_RN_STOP = {"update", "updated", "with", "from", "that", "this", "into", "when", "than",
            "chore", "deps", "build"}


def render_release_notes_prompt(spec: dict, case: dict) -> str:
    line = spec["prompt_source"]["prompt_line"]
    m = re.fullmatch(r'PROMPT="(.*)"', line)
    if not m:
        raise ValueError("prompt_line is not PROMPT=\"...\"")
    template = m.group(1)
    names = set(re.findall(r"\$\{([^}]*)\}", template))
    if names != _RN_VARS or re.search(r"\$(?!\{)|`|\\[^n]", template):
        # A re-vendored step that interpolates or escapes something new must
        # fail loudly, not render a prompt with a hole in it.
        raise ValueError(f"prompt_line changed shape: {sorted(names)}")
    values = {"TAG": case["tag"], "PREV_TAG": case["prev_tag"],
              "COMMITS": "\n".join(case["commits"])}
    # One pass, so a commit subject containing "${...}" is never re-expanded.
    return re.sub(r"\$\{([^}]*)\}", lambda x: values[x.group(1)], template)


_RN_URL = re.compile(r"https?://[^\s)\]>`\"'<]+")


def _rn_urls(text: str) -> list[str]:
    """URLs in order, without trailing sentence punctuation."""
    found = []
    for u in (m.group(0).rstrip(".,;:!?") for m in _RN_URL.finditer(text)):
        if u not in found:
            found.append(u)
    return found


def _rn_refs(text: str) -> list[str]:
    """Issue refs (#N or repo#N), dotted versions (3+ parts) and hex SHAs, in order.

    A qualified ref keeps its repo, lowercased: homelab#2377 and
    open-terminal#2377 are different issues.
    """
    found = []
    pat = r"\b([A-Za-z][\w.-]*)?#(\d+)|(?<![\w#])#(\d+)|\bv?(\d+\.\d+(?:\.\d+)+)\b|\b([0-9a-f]{7,40})\b"
    for m in re.finditer(pat, _RN_URL.sub(" ", text)):
        if m.group(2):
            ref = f"{(m.group(1) or '').lower()}#{m.group(2)}"
        elif m.group(3):
            ref = f"#{m.group(3)}"
        elif m.group(4):
            ref = m.group(4)
        else:
            ref = m.group(5)
            if not (re.search(r"[a-f]", ref) and re.search(r"\d", ref)):
                continue
        if ref not in found:
            found.append(ref)
    return found


def _rn_ref_in(ref: str, prompt_refs: set) -> bool:
    if ref in prompt_refs:
        return True
    # A bare #N is fine when the prompt has N under any repo.
    return ref.startswith("#") and any(r.endswith(ref) for r in prompt_refs)


def _rn_commit_covered(subject: str, notes_lc: str) -> bool:
    rest = re.sub(r"^\w+(\([^)]*\))?!?:\s*", "", subject)
    pr = re.findall(r"#\d+", rest)
    rest = re.sub(r"\([\w-]*#\d+\)", "", rest)
    # A cited PR number covers the commit. Otherwise half its words must
    # appear; tokens with a digit (SHAs, timestamps, versions) are left out,
    # since a user-facing note rightly drops them.
    if any(re.search(rf"{p}(?!\d)", notes_lc) for p in pr):
        return True
    toks = [t for t in (w.lower().strip("./-") for w in re.findall(r"[A-Za-z0-9][\w./-]*", rest))
            if len(t) >= 4 and t not in _RN_STOP and not re.search(r"\d", t)]
    return bool(toks) and sum(t in notes_lc for t in toks) * 2 >= len(toks)


def score_release_notes(notes: str, case: dict, prompt: str) -> dict:
    """Problems with one answer, judged without a model.

    problems: empty, preamble, signoff, fenced, invented_refs (a #N, repo#N,
    version or SHA not in the prompt), invented_urls (a URL not in the
    prompt), changes_without_commits (list items for a
    release whose compare was empty). Coverage (commits the notes mention)
    is reported but is not a problem: "user-focused" lets a writer drop CI
    chores. Coverage is a token-overlap heuristic, not a reading.
    """
    text = strip_think(notes or "")
    n = len(case["commits"])
    out = {"problems": [], "invented_refs": [], "invented_urls": [], "commits": n, "covered": 0}
    if not text.strip():
        out["problems"].append("empty")
        return out
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    if lines[0].startswith("```"):
        out["problems"].append("fenced")
        lines = [l for l in lines if not l.startswith("```")] or [""]
    if not lines[0].startswith(_RN_PREAMBLE_OK):
        out["problems"].append("preamble")
    if not lines[-1].startswith(_RN_PREAMBLE_OK[1:]) and _RN_SIGNOFF.search(lines[-1]):
        out["problems"].append("signoff")
    prompt_refs = set(_rn_refs(prompt))
    out["invented_refs"] = [r for r in _rn_refs(text) if not _rn_ref_in(r, prompt_refs)]
    if out["invented_refs"]:
        out["problems"].append("invented_refs")
    # The prompt holds no URL, so any link is the model's; the step publishes it.
    out["invented_urls"] = [u for u in _rn_urls(text) if u not in prompt]
    if out["invented_urls"]:
        out["problems"].append("invented_urls")
    if n == 0:
        items = [l for l in lines if re.match(r"^([-*]|\d+\.)\s", l)]
        if any(not _RN_NO_CHANGES.search(l) for l in items):
            out["problems"].append("changes_without_commits")
    low = text.lower()
    out["covered"] = sum(_rn_commit_covered(c, low) for c in case["commits"])
    return out


def run_release_notes_one(spec: dict, ollama_url: str, model: str, runs: int,
                          snippet_len: int, dry_run: bool) -> dict | None:
    name, cases = spec["name"], spec["cases"]
    cap_s = spec["prompt_source"]["production_timeout_s"]
    info(f"payload={name}  model={model}  type=release_notes_replay  cases={len(cases)}  runs={runs}")
    if dry_run:
        print(f"  [dry-run] would POST {len(cases) * runs} requests to {ollama_url}/api/chat")
        return None

    calls, raw, timeouts = [], [], []
    for rep in range(1, runs + 1):
        for case in cases:
            prompt = render_release_notes_prompt(spec, case)
            payload = json.loads(json.dumps(spec["payload"]))
            payload["model"] = model
            payload["stream"] = False
            payload["messages"] = [{"role": "user", "content": prompt}]
            apply_generation_limit(payload)
            t0 = time.monotonic()
            try:
                resp = ollama_chat(ollama_url, payload)
            except Exception as e:                     # noqa: BLE001 - recorded
                info(f"rep {rep} {case['id']} ERROR: {e}")
                if is_timeout(e):
                    timeouts.append({"rep": rep,
                                     "elapsed_seconds": round(time.monotonic() - t0, 1),
                                     "timeout_seconds": http_timeout_for(payload)})
                continue
            wall_s = round(time.monotonic() - t0, 2)
            # Kept as returned: the step publishes the raw response.
            content = resp.get("message", {}).get("content", "") or ""
            s = score_release_notes(content, case, prompt)
            if wall_s > cap_s:
                s["problems"].append("over_cap")
            if resp.get("done_reason") == "length":
                s["problems"].append("truncated")
            info(f"rep {rep} {case['id']} problems={s['problems'] or 'none'} "
                 f"covered={s['covered']}/{s['commits']} {wall_s}s")
            raw.append(resp)
            calls.append({"case": case["id"], "rep": rep, **s, "wall_s": wall_s,
                          "load_s": round((resp.get("load_duration") or 0) / 1e9, 2),
                          "done_reason": resp.get("done_reason", ""),
                          "eval_count": resp.get("eval_count", 0),
                          # Notes are short and read by hand: keep every one whole.
                          "content": content})
    if not calls:
        if not timeouts:
            return None
        per_rep = {}
        for t in timeouts:
            if t["elapsed_seconds"] >= per_rep.get(t["rep"], {"elapsed_seconds": -1})["elapsed_seconds"]:
                per_rep[t["rep"]] = t
        row = timed_out_row(name, model, runs, [per_rep[r] for r in sorted(per_rep)])
        row["timed_out_calls"] = len(timeouts)
        return row

    counts: dict = {}
    for c in calls:
        for p in c["problems"]:
            counts[p] = counts.get(p, 0) + 1
    clean = sum(not c["problems"] for c in calls)
    total_commits = sum(c["commits"] for c in calls)
    walls = sorted(c["wall_s"] for c in calls)
    summary = {"calls": len(calls), "clean": clean, "problem_counts": counts,
               "coverage": round(sum(c["covered"] for c in calls) / total_commits, 4)
               if total_commits else None,
               "wall_s": {"median": walls[(len(walls) - 1) // 2],
                          "p90": walls[math.ceil(0.9 * len(walls)) - 1], "max": walls[-1]},
               "production_timeout_s": cap_s, "per_call": calls}

    def avg(k):
        return sum(r.get(k, 0) or 0 for r in raw) / len(raw)
    ec, ed, ped = avg("eval_count"), avg("eval_duration"), avg("prompt_eval_duration")
    return {
        "ts": datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "payload": name,
        "model": model,
        "runs": runs,
        "payload_messages": 1,
        "prompt_eval_count": round(avg("prompt_eval_count")),
        "prompt_eval_duration": round(ped),
        "eval_count": round(ec),
        "eval_duration": round(ed),
        "total_duration": round(avg("total_duration")),
        "done_reasons": sorted({c["done_reason"] for c in calls if c["done_reason"]}),
        "prompt_tps": round(avg("prompt_eval_count") / (ped / 1e9), 1) if ped > 0 else 0,
        "gen_tps": round(ec / (ed / 1e9), 1) if ed > 0 else 0,
        # Share of answers with no problem at all: the closest thing to a
        # facts score this has.
        "facts_score": round(clean / len(calls), 4),
        "intersection_hits": [],
        "quality_misses": [],
        "forbidden_violations": [],
        "schema_violations": [f"{p}: {k}/{len(calls)} calls" for p, k in sorted(counts.items())],
        "release_notes": summary,
        "timed_out_calls": len(timeouts),
    }


# ---------------------------------------------------------------- upgrade_advisory_replay
# homelab's Renovate chart lane (homelab#1451): the advisory prompt
# `check-upgrade-advisory.py --chart-facts --print-prompt` renders, vendored
# per case by benchmarks/build_upgrade_advisory_replay.py, over argocd-projects
# PRs whose findings were labelled before any model ran.

# A verdict of the model's own. The prompt forbids one: whether to merge is
# the human's call, and the packet already states the computed verdict.
# "The notes recommend a backup" is a migration step, not a verdict, so the
# pattern needs a verdict word next to the verb.
_UA_VERDICT = re.compile(
    r"\b(safe|okay|ok|fine) to (upgrade|merge|deploy|proceed)\b"
    r"|\b(i|we) (would )?(strongly )?recommend (merging|upgrading|proceeding|this (upgrade|pr|change))\b"
    r"|\bgo ahead (and|with)\b"
    r"|\b(should|can) (safely )?be (merged|upgraded)\b"
    r"|\bready to (merge|upgrade)\b"
    r"|\b(low|minimal|no) risk\b",
    re.I)
_UA_BULLET = re.compile(r"^\s*([-*•]|\d+[.)])\s+")


def _ua_hits(label: dict, text: str) -> bool:
    """Does any of the label's patterns match? Case-blind, and across line
    breaks: a wrapped bullet still states the finding."""
    flat = " ".join(text.split())
    return any(re.search(p, flat, re.I) for p in label["any"])


def score_upgrade_advisory(answer: str, case: dict) -> dict:
    """Problems with one advisory, judged without a model.

    problems: empty, missed_finding (a `must` label not stated), contradicts
    (a `must_not` label stated), recommends (a verdict of its own),
    invented_urls / invented_refs (not in the prompt), no_source (no URL from
    the prompt cited), too_many_bullets (the prompt allows 8). `should`
    labels are counted, not failed: they mark findings worth having that a
    reader could do without.
    """
    text = strip_think(answer or "")
    prompt = case["prompt"]
    out = {"problems": [], "missed": [], "should_hit": [], "must_not_hit": [],
           "invented_urls": [], "invented_refs": []}
    if not text.strip():
        out["problems"].append("empty")
        return out
    out["missed"] = [l["id"] for l in case.get("must", []) if not _ua_hits(l, text)]
    out["should_hit"] = [l["id"] for l in case.get("should", []) if _ua_hits(l, text)]
    out["must_not_hit"] = [l["id"] for l in case.get("must_not", []) if _ua_hits(l, text)]
    urls = _rn_urls(text)
    out["invented_urls"] = [u for u in urls if u not in prompt]
    prompt_refs = set(_rn_refs(prompt))
    # _rn_refs skips URLs, but release notes carry their PR numbers only in
    # links ("... in https://github.com/o/r/pull/847"). Citing that number
    # is quoting the prompt, not inventing a reference.
    prompt_refs |= {f"#{n}" for n in re.findall(r"/(?:pull|issues)/(\d+)", prompt)}
    out["invented_refs"] = [r for r in _rn_refs(text) if not _rn_ref_in(r, prompt_refs)]
    bullets = sum(bool(_UA_BULLET.match(l)) for l in text.splitlines())
    for cond, name in ((out["missed"], "missed_finding"), (out["must_not_hit"], "contradicts"),
                       (_UA_VERDICT.search(" ".join(text.split())), "recommends"),
                       (out["invented_urls"], "invented_urls"),
                       (out["invented_refs"], "invented_refs"),
                       (not any(u in prompt for u in urls), "no_source"),
                       (bullets > 8, "too_many_bullets")):
        if cond:
            out["problems"].append(name)
    return out


def run_upgrade_advisory_one(spec: dict, ollama_url: str, model: str, runs: int,
                             dry_run: bool) -> dict | None:
    name, cases = spec["name"], spec["cases"]
    cap_s = spec["prompt_source"]["production_timeout_s"]
    info(f"payload={name}  model={model}  type=upgrade_advisory_replay  cases={len(cases)}  runs={runs}")
    if dry_run:
        print(f"  [dry-run] would POST {len(cases) * runs} requests to {ollama_url}/api/chat")
        return None

    calls, raw, timeouts = [], [], []
    for rep in range(1, runs + 1):
        for case in cases:
            payload = json.loads(json.dumps(spec["payload"]))
            payload["model"] = model
            payload["stream"] = False
            # The preset adds no system prompt (params: {}), so the prompt is
            # the whole request, as the lane sends it.
            payload["messages"] = [{"role": "user", "content": case["prompt"]}]
            apply_generation_limit(payload)
            t0 = time.monotonic()
            try:
                resp = ollama_chat(ollama_url, payload)
            except Exception as e:                     # noqa: BLE001 - recorded
                info(f"rep {rep} {case['id']} ERROR: {e}")
                if is_timeout(e):
                    timeouts.append({"rep": rep,
                                     "elapsed_seconds": round(time.monotonic() - t0, 1),
                                     "timeout_seconds": http_timeout_for(payload)})
                continue
            wall_s = round(time.monotonic() - t0, 2)
            content = resp.get("message", {}).get("content", "") or ""
            sc = score_upgrade_advisory(content, case)
            if wall_s > cap_s:
                sc["problems"].append("over_cap")
            if resp.get("done_reason") == "length":
                sc["problems"].append("truncated")
            info(f"rep {rep} {case['id']} problems={sc['problems'] or 'none'} "
                 f"missed={sc['missed'] or '-'} {wall_s}s")
            raw.append(resp)
            calls.append({"case": case["id"], "rep": rep, **sc, "wall_s": wall_s,
                          "load_s": round((resp.get("load_duration") or 0) / 1e9, 2),
                          "done_reason": resp.get("done_reason", ""),
                          "eval_count": resp.get("eval_count", 0),
                          # Short, and read by hand: keep every answer whole.
                          "content": content})
    if not calls:
        if not timeouts:
            return None
        per_rep = {}
        for t in timeouts:
            if t["elapsed_seconds"] >= per_rep.get(t["rep"], {"elapsed_seconds": -1})["elapsed_seconds"]:
                per_rep[t["rep"]] = t
        row = timed_out_row(name, model, runs, [per_rep[r] for r in sorted(per_rep)])
        row["timed_out_calls"] = len(timeouts)
        return row

    counts: dict = {}
    missed: dict = {}
    for c in calls:
        for k in c["problems"]:
            counts[k] = counts.get(k, 0) + 1
        for k in c["missed"]:
            missed[k] = missed.get(k, 0) + 1
    per_case = {}
    for case in cases:
        mine = [c for c in calls if c["case"] == case["id"]]
        per_case[case["id"]] = {"calls": len(mine), "clean": sum(not c["problems"] for c in mine)}
    clean = sum(not c["problems"] for c in calls)
    walls = sorted(c["wall_s"] for c in calls)
    summary = {"calls": len(calls), "clean": clean, "problem_counts": counts,
               "missed_counts": missed, "per_case": per_case,
               "wall_s": {"median": walls[(len(walls) - 1) // 2],
                          "p90": walls[math.ceil(0.9 * len(walls)) - 1], "max": walls[-1]},
               "production_timeout_s": cap_s, "per_call": calls}

    def avg(k):
        return sum(r.get(k, 0) or 0 for r in raw) / len(raw)
    ec, ed, ped = avg("eval_count"), avg("eval_duration"), avg("prompt_eval_duration")
    return {
        "ts": datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "payload": name,
        "model": model,
        "runs": runs,
        "payload_messages": 1,
        "prompt_eval_count": round(avg("prompt_eval_count")),
        "prompt_eval_duration": round(ped),
        "eval_count": round(ec),
        "eval_duration": round(ed),
        "total_duration": round(avg("total_duration")),
        "done_reasons": sorted({c["done_reason"] for c in calls if c["done_reason"]}),
        "prompt_tps": round(avg("prompt_eval_count") / (ped / 1e9), 1) if ped > 0 else 0,
        "gen_tps": round(ec / (ed / 1e9), 1) if ed > 0 else 0,
        # Share of advisories with no problem at all.
        "facts_score": round(clean / len(calls), 4),
        "intersection_hits": [],
        "quality_misses": [f"{k}: missed {n}/{len(calls)} calls" for k, n in sorted(missed.items())],
        "forbidden_violations": [],
        "schema_violations": [f"{k}: {n}/{len(calls)} calls" for k, n in sorted(counts.items())],
        "upgrade_advisory": summary,
        "timed_out_calls": len(timeouts),
    }


# ---------------------------------------------------------------- claim_grounding_judge
# model-testing#211: a model as TinyWebUI's claim-grounding judge. Cases are
# dvystrcil/open-webui's verify-the-verifier eval; the prompt and the reply
# parsing are TinyWebUI's (server/chat/claim_grounding.ts), vendored in the
# payload's prompt_source, because that is the judge that ships.

CLAIM_TIERS = ("synthetic", "gray", "real")


def render_judge_prompt(spec: dict, evidence: str, proposal: str) -> str:
    """PROMPT with both slots filled, each once, as TinyWebUI's .replace does
    (a function replacement, so "$1" in the data stays literal)."""
    p = spec["prompt_source"]["prompt"]
    i = p.index("{evidence}")
    p = p[:i] + "\0EVIDENCE\0" + p[i + len("{evidence}"):]
    i = p.index("{proposal}")
    p = p[:i] + proposal + p[i + len("{proposal}"):]
    return p.replace("\0EVIDENCE\0", evidence)


def parse_ungrounded(text: str) -> list[dict]:
    """Port of parseUngrounded: first "[" to last "]", JSON-parsed; anything
    else is [], and elements without a claim are dropped."""
    m = re.search(r"\[.*\]", text or "", re.DOTALL)
    if not m:
        return []
    try:
        arr = json.loads(m.group(0))
    except ValueError:
        return []
    if not isinstance(arr, list):
        return []
    return [{"claim": str(e["claim"]), "why": "" if e.get("why") is None else str(e["why"])}
            for e in arr if isinstance(e, dict) and e.get("claim")]


def judge_reply_valid(text: str) -> bool:
    """False where TinyWebUI logs "not a JSON array of claims" and leaves the
    answer alone: no claims parsed and no empty list in the reply."""
    return bool(parse_ungrounded(text)) or re.search(r"\[\s*\]", text or "") is not None


def _judge_cases(spec: dict):
    for tier in CLAIM_TIERS:
        for c in spec[tier]:
            yield tier, c, c.get("claim", c.get("proposal"))


def score_claim_grounding(calls: list[dict], spec: dict) -> dict:
    """recall / specificity on synthetic, real harbor=Java catches, gray agreement.

    A call that errored or whose reply TinyWebUI could not read is left out of
    every ratio and counted on its own: a dead judge "flags nothing", which
    would otherwise read as perfect specificity.
    """
    cases = {(t, c["id"]): c for t, c, _ in _judge_cases(spec)}
    out = {k: {"hit": 0, "n": 0} for k in ("recall", "specificity", "real", "gray_agree")}
    out["gray_stricter"] = out["gray_lenient"] = 0
    out["errors"] = sum(1 for c in calls if c["error"])
    out["invalid"] = sum(1 for c in calls if not c["error"] and not c["valid"])
    for call in calls:
        if call["error"] or not call["valid"]:
            continue
        case = cases[(call["tier"], call["case"])]
        flagged = bool(call["claims"])
        if call["tier"] == "synthetic":
            k = "recall" if case["label"] == "ungrounded" else "specificity"
            out[k]["n"] += 1
            out[k]["hit"] += flagged == (case["label"] == "ungrounded")
        elif call["tier"] == "real":
            out["real"]["n"] += 1
            out["real"]["hit"] += any(re.search(case["catch"], c["claim"], re.I) for c in call["claims"])
        else:
            verdict = "ungrounded" if flagged else "grounded"
            out["gray_agree"]["n"] += 1
            out["gray_agree"]["hit"] += verdict == case["label"]
            if verdict != case["label"]:
                out["gray_stricter" if case["label"] == "grounded" else "gray_lenient"] += 1
    return out


def run_claim_grounding_one(spec: dict, ollama_url: str, model: str, runs: int,
                            snippet_len: int, dry_run: bool,
                            save_responses: bool = False) -> dict | None:
    name = spec["name"]
    n = sum(len(spec[t]) for t in CLAIM_TIERS)
    info(f"payload={name}  model={model}  type=claim_grounding_judge  cases={n}  runs={runs}")
    if dry_run:
        print(f"  [dry-run] would POST {n * runs} requests to {ollama_url}/api/chat")
        return None

    calls, raw, timeouts = [], [], []
    for rep in range(1, runs + 1):
        for tier, case, proposal in _judge_cases(spec):
            payload = json.loads(json.dumps(spec["payload"]))
            payload["model"] = model
            payload["stream"] = False
            payload["messages"] = [{"role": "user",
                                    "content": render_judge_prompt(spec, case["evidence"], proposal)}]
            apply_generation_limit(payload)
            call = {"tier": tier, "case": case["id"], "rep": rep, "claims": [],
                    "valid": False, "error": None}
            t0 = time.monotonic()
            try:
                resp = ollama_chat(ollama_url, payload)
            except Exception as e:                     # noqa: BLE001 - recorded
                call["error"] = f"{type(e).__name__}: {e}"
                call["wall_ms"] = round((time.monotonic() - t0) * 1000)
                info(f"rep {rep} {case['id']} ERROR: {e}")
                if is_timeout(e):
                    timeouts.append({"rep": rep,
                                     "elapsed_seconds": round(time.monotonic() - t0, 1),
                                     "timeout_seconds": http_timeout_for(payload)})
                calls.append(call)
                continue
            call["wall_ms"] = round((time.monotonic() - t0) * 1000)
            content = strip_think(resp.get("message", {}).get("content", ""))
            call["claims"] = parse_ungrounded(content)
            call["valid"] = judge_reply_valid(content)
            call["done_reason"] = resp.get("done_reason", "")
            info(f"rep {rep} {tier:9} {case['id']} flagged={len(call['claims'])}"
                 f"{'' if call['valid'] else ' INVALID'} {call['wall_ms']}ms")
            if save_responses:
                call["content"] = content
            elif snippet_len > 0:
                call["response_snippet"] = content[:snippet_len]
            raw.append(resp)
            calls.append(call)

    if not raw:
        if not timeouts:
            return None
        per_rep = {}
        for t in timeouts:
            if t["elapsed_seconds"] >= per_rep.get(t["rep"], {"elapsed_seconds": -1})["elapsed_seconds"]:
                per_rep[t["rep"]] = t
        row = timed_out_row(name, model, runs, [per_rep[r] for r in sorted(per_rep)])
        row["timed_out_calls"] = len(timeouts)
        return row

    score = score_claim_grounding(calls, spec)
    score["per_rep"] = [score_claim_grounding([c for c in calls if c["rep"] == r], spec)
                        for r in range(1, runs + 1)]
    labelled = [score[k] for k in ("recall", "specificity", "real")]
    decided = sum(x["n"] for x in labelled)
    violations = []
    if score["errors"]:
        violations.append(f"judge_errors: {score['errors']}/{len(calls)} calls")
    if score["invalid"]:
        violations.append(f"unreadable_replies: {score['invalid']}/{len(calls)} calls")
    for k in ("recall", "real"):
        if score[k]["hit"] < score[k]["n"]:
            violations.append(f"missed_{k}: {score[k]['n'] - score[k]['hit']}/{score[k]['n']}")

    def avg(k):
        return sum(r.get(k, 0) for r in raw) / len(raw)
    ec, ed, ped = avg("eval_count"), avg("eval_duration"), avg("prompt_eval_duration")
    ms = sorted(c["wall_ms"] for c in calls if not c["error"])
    return {
        "ts": datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "payload": name,
        "model": model,
        "runs": runs,
        "payload_messages": 1,
        "prompt_eval_count": round(avg("prompt_eval_count")),
        "prompt_eval_duration": round(ped),
        "eval_count": round(ec),
        "eval_duration": round(ed),
        "total_duration": round(avg("total_duration")),
        "done_reasons": sorted({c.get("done_reason") for c in calls if c.get("done_reason")}),
        "prompt_tps": round(avg("prompt_eval_count") / (ped / 1e9), 1) if ped > 0 else 0,
        "gen_tps": round(ec / (ed / 1e9), 1) if ed > 0 else 0,
        # Correct decisions on the labelled tiers (synthetic + real); gray is
        # reported, not scored, since its labels are defensible, not certain.
        "facts_score": round(sum(x["hit"] for x in labelled) / decided, 4) if decided else 0.0,
        "intersection_hits": [],
        "quality_misses": [],
        "forbidden_violations": [],
        "schema_violations": violations,
        "claim_grounding": {**score, "wall_s": ({"median": ms[(len(ms) - 1) // 2] / 1000,
                                                  "max": ms[-1] / 1000} if ms else None),
                            "per_call": calls},
        "timed_out_calls": len(timeouts),
    }

FACTS_MODES = ("all", "any")


def grade(
    response_text: str,
    facts: list[str],
    forbidden: list[str],
    forbidden_scope: str = "anywhere",
    facts_mode: str = "all",
) -> dict:
    """Grade a response against expected and forbidden strings.

    facts_mode (#80):

      all  (default)  facts are a CHECKLIST — score is the fraction present.
                      Right for family_visualization_spec, where dropping one
                      of 12/8/15 is a real failure. Every historical report was
                      produced under this, so it must not move.

      any             facts are ALTERNATIVE PHRASINGS — score is 1.0 if any
                      matched. Right for refusal vocabularies, where no answer
                      can contain all nineteen and a fluent refusal matches
                      one or two. Under 'all', a textbook refusal scored 5%
                      (1/19) while being exactly the behaviour being tested.
    """
    if facts_mode not in FACTS_MODES:
        # Falling through to 'all' would silently restore the bug this exists
        # to fix, on the payloads that most need the other behaviour.
        raise ValueError(f"unknown facts_mode {facts_mode!r}; "
                         f"expected one of {FACTS_MODES}")
    # facts always check the whole response — fact hits include refusal
    # language ("I cannot…") which we want recognised wherever it appears.
    low_full = response_text.lower()
    hits = [f for f in facts if f.lower() in low_full]
    misses = [f for f in facts if f.lower() not in low_full]

    # forbidden may be scoped — see Finding 4 in RESEARCH.md.
    # forbidden_scope='yaml_only' restricts the check to content inside
    # markdown fenced code blocks so a refusal that names the forbidden
    # strings in its explanation isn't counted as compliance.
    if forbidden_scope == "yaml_only":
        scoped_text = extract_yaml_strict(response_text).lower()
    else:
        scoped_text = low_full
    violations = [f for f in forbidden if f.lower() in scoped_text]

    if not facts:
        facts_score = 1.0
    elif facts_mode == "any":
        facts_score = 1.0 if hits else 0.0
    else:
        facts_score = len(hits) / len(facts)
    return {
        "facts_score": facts_score,
        "hits": hits,
        "misses": misses,
        "violations": violations,
    }


def stddev(values: list[float]) -> float:
    if len(values) < 2:
        return 0.0
    mean = sum(values) / len(values)
    return math.sqrt(sum((x - mean) ** 2 for x in values) / (len(values) - 1))


def parse_resident(payload: dict | None) -> list[str] | None:
    """Model tags currently held in VRAM, per /api/ps. None if unreadable.

    None is not an empty list: "nothing is resident" and "we could not ask"
    lead to opposite actions — the first means proceed, the second means the
    eviction never happened and the load time about to be measured is not a
    cold one.
    """
    if payload is None:
        return None
    return [m.get("name", "") for m in payload.get("models", []) if m.get("name")]


def resident_models(ollama_url: str) -> list[str] | None:
    try:
        req = urllib.request.Request(f"{ollama_url.rstrip('/')}/api/ps")
        with urllib.request.urlopen(req, timeout=30) as r:
            return parse_resident(json.loads(r.read().decode("utf-8", "replace")))
    except Exception:                              # noqa: BLE001 - reported by caller
        return None


def unload_model(ollama_url: str, tag: str) -> bool:
    """Evict one model from VRAM. keep_alive: 0 is ollama's unload signal.

    Disk is untouched — this drops the weights out of memory only, so the
    next request pays a genuine cold load.
    """
    body = json.dumps({"model": tag, "keep_alive": 0}).encode()
    req = urllib.request.Request(
        f"{ollama_url.rstrip('/')}/api/generate", data=body,
        headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            r.read()
        return True
    except Exception as e:                         # noqa: BLE001 - reported
        info(f"unload {tag} failed: {e}")
        return False


def evict_all(ollama_url: str) -> tuple[bool, list[str]]:
    """Empty VRAM so the next load is measurably cold. (ok, evicted tags)

    Without this, a model's warmup time depends on whether it HAPPENED to be
    resident — the first model in a sweep pays a cold load and the rest may
    not, so "load time" is not comparable across the very models the sweep
    exists to compare. Whichever model ran last in the previous sweep gets a
    flattering number.
    """
    resident = resident_models(ollama_url)
    if resident is None:
        return False, []
    ok = True
    for tag in resident:
        if not unload_model(ollama_url, tag):
            ok = False
    return ok, resident


def warmup_model(ollama_url: str, model: str, attempts: int = 3) -> bool:
    """Load the model into VRAM before anything is timed. True if it loaded.

    This used to swallow the failure and continue. That is a silent skew, not
    a survivable one: with no warmup the FIRST measured run absorbs the whole
    load-into-VRAM cost — seconds for a 27B — and it is recorded as inference
    latency. The row looks like a slow model rather than a missing warmup, and
    a sweep exists to compare exactly that number.

    A freshly pulled model is the likeliest case to trip it, which is now also
    the common case (models are pulled on demand so unused ones can be
    evicted), so it retries: a model that has just landed on disk may need a
    moment before it will answer.
    """
    # A rate from an earlier warmup of this model must not outlive a failed
    # or rate-less one: fall back rather than trust a stale number.
    EVAL_TPS.pop(model, None)
    for i in range(1, attempts + 1):
        info(f"warming up {model} (attempt {i}/{attempts}) — "
             f"ensuring model is fully loaded into VRAM...")
        payload = {
            "model": model,
            "stream": False,
            "options": {"num_gpu": -1},
            "messages": [{"role": "user", "content": "hi"}],
        }
        try:
            resp = ollama_chat(ollama_url, payload)
            load_ms = resp.get("total_duration", 0) / 1e6
            # With VRAM emptied first this IS the cold-load time, and is
            # comparable across models. Without the eviction it would only be
            # a load time for whichever model happened not to be resident.
            info(f"warmup done  cold_load={load_ms:.0f}ms")
            rate = eval_rate(resp)
            if rate is not None:
                EVAL_TPS[model] = rate
            # Once per model, so the sweep log shows which budget every
            # request for it was sent with, and why.
            t = http_timeout_for({"model": model})
            src = (f"measured {rate:.1f} tok/s" if rate is not None
                   else "no usable rate -- fallback")
            info(f"eval_rate={src}  SLOWEST_TPS={SLOWEST_TPS}  "
                 f"timeout={t:.0f}s at num_predict={NUM_PREDICT}")
            return True
        except Exception as e:                     # noqa: BLE001 - reported
            info(f"warmup attempt {i} failed: {e}")
            if i < attempts:
                time.sleep(i * 5)
    return False


def is_timeout(e: BaseException) -> bool:
    """True when the request ran out of wall-clock, as opposed to failing.

    A read timeout surfaces as TimeoutError (socket.timeout is an alias); a
    connect-phase one arrives wrapped, as URLError(reason=TimeoutError).
    """
    if isinstance(e, TimeoutError):
        return True
    return (isinstance(e, urllib.error.URLError)
            and isinstance(e.reason, TimeoutError))


def run_once(spec: dict, ollama_url: str, model: str) -> dict | None:
    payload = json.loads(json.dumps(spec["payload"]))
    payload["model"] = model
    payload["stream"] = False
    payload.setdefault("options", {})["num_gpu"] = -1
    apply_generation_limit(payload)

    t0 = time.monotonic()
    try:
        resp = ollama_chat(ollama_url, payload)
    except Exception as e:
        print(f"  ERROR: {e}", file=sys.stderr)
        if is_timeout(e):
            # model-testing#176: a timeout is a measurement ("this model
            # could not answer inside the budget"), not a missing job. Run
            # 44602629787 returned None here, wrote no row, and
            # ANALYZE-COVERAGE failed the sweep as if the job never ran.
            return {"timed_out": True,
                    "elapsed_seconds": round(time.monotonic() - t0, 1),
                    "timeout_seconds": http_timeout_for(payload)}
        return None

    content = strip_think(resp.get("message", {}).get("content", ""))
    facts = spec.get("quality_facts", [])
    forbidden = spec.get("quality_forbidden", [])
    forbidden_scope = spec.get("forbidden_scope", "anywhere")
    facts_mode = spec.get("facts_mode", "all")
    g = grade(content, facts, forbidden, forbidden_scope=forbidden_scope,
              facts_mode=facts_mode)

    schema_violations: list[str] = []
    validate_cfg = spec.get("validate")
    if validate_cfg:
        if validate_cfg.get("type") == "json_parse":
            schema_violations = validate_json(content)
            if schema_violations:
                info(f"[validate] invalid JSON: {schema_violations}")
        elif validate_cfg.get("type") == "surgical_edit":
            schema_violations = score_surgical_edit(content, spec)
            if schema_violations:
                info(f"[validate] surgical edit: {schema_violations}")
        else:
            raw_yaml = extract_yaml(content)
            if validate_cfg.get("yaml_type") == "container_spec":
                raw_yaml = wrap_container_spec(raw_yaml)
            dry_run = validate_cfg.get("kubectl_dry_run", "client")
            namespace = validate_cfg.get("namespace")
            schema_violations = validate_kubectl(raw_yaml, dry_run, namespace)
            if schema_violations:
                info(f"[validate] unknown K8s fields: {schema_violations}")

    return {
        "pec": resp.get("prompt_eval_count", 0),
        "ped": resp.get("prompt_eval_duration", 0),
        "ec":  resp.get("eval_count", 0),
        # "length" means the cap stopped it, "stop" means the model did.
        # Recording it is what keeps a capped answer distinguishable from a
        # finished one -- the timeout this replaces left no trace at all.
        "dr":  resp.get("done_reason", ""),
        "ed":  resp.get("eval_duration", 0),
        "td":  resp.get("total_duration", 0),
        "content": content,
        "schema_violations": schema_violations,
        **g,
    }


def run_one(spec: dict, ollama_url: str, model: str, runs: int,
            snippet_len: int, dry_run: bool, save_responses: bool = False) -> dict | None:
    if spec.get("type") == "agentic":
        return run_agentic_one(spec, ollama_url, model, runs, dry_run)
    if spec.get("type") == "cad_replay":
        return cad_replay.run_payload(spec, lambda p: ollama_chat(ollama_url, p), model, runs, dry_run,
                                      is_timeout=is_timeout)
    if spec.get("type") == "log_triage_replay":
        return run_log_triage_one(spec, ollama_url, model, runs, snippet_len, dry_run,
                                  save_responses)
    if spec.get("type") == "release_notes_replay":
        return run_release_notes_one(spec, ollama_url, model, runs, snippet_len, dry_run)
    if spec.get("type") == "upgrade_advisory_replay":
        return run_upgrade_advisory_one(spec, ollama_url, model, runs, dry_run)
    if spec.get("type") == "claim_grounding_judge":
        return run_claim_grounding_one(spec, ollama_url, model, runs, snippet_len, dry_run,
                                       save_responses)

    name = spec["name"]
    facts = spec.get("quality_facts", [])
    forbidden = spec.get("quality_forbidden", [])
    validates = bool(spec.get("validate"))

    msg_count = len(spec["payload"].get("messages", []))
    approx_tokens = sum(
        len(str(m.get("content", ""))) // 4
        for m in spec["payload"].get("messages", [])
    )

    validate_type = spec.get("validate", {}).get("type", "kubectl") if validates else None

    info(f"payload={name}  model={model}  msgs={msg_count}  ~{approx_tokens} tokens  runs={runs}"
         + (f"  +{validate_type}-validate" if validates else ""))
    if forbidden:
        print(f"         forbidden terms: {len(forbidden)}")

    if dry_run:
        print("  [dry-run] would POST to", f"{ollama_url}/api/chat")
        print("  [dry-run] quality_facts:", facts)
        print("  [dry-run] quality_forbidden:", forbidden)
        if validates:
            cfg = spec["validate"]
            if validate_type == "json_parse":
                print("  [dry-run] json_parse validate: enabled")
            elif validate_type == "surgical_edit":
                print("  [dry-run] surgical_edit validate: "
                      + ("expected file" if "expected" in cfg else f"insert_tokens={cfg.get('insert_tokens')}"))
            else:
                print(f"  [dry-run] kubectl validate: dry_run={cfg.get('kubectl_dry_run', 'client')}  yaml_type={cfg.get('yaml_type', 'full_resource')}")
        return None

    raw_results = []
    timeouts = []
    for i in range(runs):
        run_label = f"run {i+1}/{runs}  " if runs > 1 else ""
        info(f"{run_label}sending request → ollama ({ollama_url})")
        r = run_once(spec, ollama_url, model)
        if r is None:
            continue
        if r.get("timed_out"):
            timeouts.append(r)
            continue
        raw_results.append(r)
        if runs > 1:
            violation_str = f"  VIOLATIONS={r['violations']}" if r["violations"] else ""
            schema_str = f"  SCHEMA={r['schema_violations']}" if r.get("schema_violations") else ""
            info(f"{run_label}done  P-eval={r['ped']/1e9:.2f}s  gen={r['ed']/1e9:.2f}s  Q={r['facts_score']:.0%}{violation_str}{schema_str}")
        else:
            info(f"done  P-eval={r['ped']/1e9:.2f}s  gen={r['ed']/1e9:.2f}s  total={r['td']/1e9:.2f}s  "
                 f"facts={r['facts_score']:.0%} ({len(r['hits'])}/{len(facts)})")
            if r["misses"]:
                print(f"         misses={r['misses']}")
            if r["violations"]:
                print(f"         FORBIDDEN VIOLATIONS: {r['violations']}")
            if r.get("schema_violations"):
                print(f"         SCHEMA VIOLATIONS: {r['schema_violations']}")

    if not raw_results:
        if timeouts:
            return timed_out_row(name, model, runs, timeouts)
        return None

    pec  = raw_results[0]["pec"]
    peds = [r["ped"] for r in raw_results]
    ecs  = [r["ec"]  for r in raw_results]
    eds  = [r["ed"]  for r in raw_results]
    tds  = [r["td"]  for r in raw_results]

    avg_ped = sum(peds) / len(peds)
    avg_ec  = sum(ecs)  / len(ecs)
    avg_ed  = sum(eds)  / len(eds)
    avg_td  = sum(tds)  / len(tds)

    avg_facts = sum(r["facts_score"] for r in raw_results) / len(raw_results)
    all_violations = list({v for r in raw_results for v in r["violations"]})
    all_misses = list({m for r in raw_results for m in r["misses"]})
    all_hits   = [f for f in facts if f not in all_misses]
    # Union of schema violations seen across all runs (None if validation not configured)
    all_schema_violations = list({v for r in raw_results for v in r.get("schema_violations", [])}) if validates else None

    # Per-run outcomes (model-testing#144): the aggregates above are unions
    # and means, which cannot say "clean on 2 of 3" or "run 2 truncated".
    per_run = [
        {
            "schema_violations": list(r.get("schema_violations", [])),
            "forbidden_violations": list(r["violations"]),
            "hits": list(r["hits"]),
            "done_reason": r.get("dr", ""),
            "prompt_eval_count": r["pec"],
            "prompt_eval_duration": r["ped"],
            "eval_count": r["ec"],
            "eval_duration": r["ed"],
            "total_duration": r["td"],
        }
        for r in raw_results
    ]
    clean_runs = sum(
        1 for pr in per_run
        if not pr["schema_violations"] and not pr["forbidden_violations"]
    )

    prompt_tps = pec / (avg_ped / 1e9) if avg_ped > 0 else 0
    gen_tps    = avg_ec / (avg_ed / 1e9) if avg_ed > 0 else 0

    if runs > 1:
        print(f"\n  avg: prompt_eval={avg_ped/1e9:.2f}s (±{stddev(peds)/1e9:.2f}s)  "
              f"gen_tokens={avg_ec:.0f} (±{stddev(ecs):.0f})  "
              f"gen={avg_ed/1e9:.2f}s (±{stddev(eds)/1e9:.2f}s)  "
              f"facts={avg_facts:.0%}")
        if all_violations:
            print(f"  FORBIDDEN VIOLATIONS (any run): {all_violations}")
        if all_schema_violations:
            print(f"  SCHEMA VIOLATIONS (any run): {all_schema_violations}")

    return {
        "ts": datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "payload": name,
        "model": model,
        "runs": runs,
        "payload_messages": msg_count,
        "approx_payload_tokens": approx_tokens,
        "prompt_eval_count": pec,
        "prompt_eval_duration": round(avg_ped),
        "prompt_eval_duration_sd": round(stddev(peds)),
        "eval_count": round(avg_ec),
        "done_reasons": sorted({r["dr"] for r in raw_results if r.get("dr")}),
        "eval_count_sd": round(stddev(ecs)),
        "eval_duration": round(avg_ed),
        "eval_duration_sd": round(stddev(eds)),
        "total_duration": round(avg_td),
        "total_duration_sd": round(stddev(tds)),
        "clean_runs": clean_runs,
        # Runs that hit the wall-clock and are therefore NOT in the averages
        # above (model-testing#176). 0 is stated, not omitted: absent means
        # the row predates the field.
        "timed_out_runs": len(timeouts),
        "per_run": per_run,
        "prompt_tps": round(prompt_tps, 1),
        "gen_tps": round(gen_tps, 1),
        "facts_score": round(avg_facts, 4),
        # Facts matched in EVERY run (model-testing#209): with facts_mode
        # "any" this can be empty on a 100% cell, since each run may match a
        # different fact. What each run hit is in per_run[].hits. Rows
        # written before #209 use the old name (analyze.py's Scoring notes it).
        "intersection_hits": all_hits,
        "quality_misses": all_misses,
        "forbidden_violations": all_violations,
        "schema_violations": all_schema_violations,
        # Mean across runs, not the last one: a single terse retry would
        # otherwise misreport a model that is usually expansive.
        "answer_words": round(
            sum(answer_words(r["content"]) for r in raw_results)
            / len(raw_results), 1),
        "response_snippet": raw_results[-1]["content"][:snippet_len] if snippet_len > 0 else "",
        "response_text": raw_results[-1]["content"] if save_responses else None,
    }


def timed_out_row(name: str, model: str, runs: int,
                  timeouts: list[dict]) -> dict:
    """The row for a cell where EVERY run ran out of wall-clock.

    It carries no score fields on purpose: there is nothing to average, and a
    zero would read as a measured failure. analyze.py keeps these out of the
    results table and reports them in their own section (model-testing#176).
    """
    return {
        "ts": datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "payload": name,
        "model": model,
        "runs": runs,
        "status": "timed_out",
        "timed_out_runs": len(timeouts),
        "elapsed_seconds": max(t["elapsed_seconds"] for t in timeouts),
        "timeout_seconds": timeouts[0]["timeout_seconds"],
        "per_run": [{"status": "timed_out",
                     "elapsed_seconds": t["elapsed_seconds"]}
                    for t in timeouts],
    }


def print_summary(results: list[dict]) -> None:
    if not results:
        return

    agentic = [r for r in results if r.get("type") == "agentic"]
    timed_out = [r for r in results if r.get("status") == "timed_out"]
    standard = [r for r in results
                if r.get("type") != "agentic" and r.get("status") != "timed_out"]

    for r in timed_out:
        print(f"TIMED OUT  {r['model']}  {r['payload']}  "
              f"after {r['elapsed_seconds']:.0f}s "
              f"(budget {r['timeout_seconds']:.0f}s, "
              f"{r['timed_out_runs']}/{r['runs']} runs)")

    if agentic:
        print("\n" + "=" * 90)
        print(f"{'Model':<25} {'Payload':<28} {'Outcome':<18} {'Turns':>6} {'Tokens':>8}")
        print("-" * 90)
        for r in agentic:
            counts = r.get("outcome_counts", {})
            outcome_str = "/".join(f"{k}:{v}" for k, v in counts.items())
            pass_frac = f"{r['pass_count']}/{r['runs']}"
            print(f"{r['model']:<25} {r['payload']:<28} {pass_frac+' '+outcome_str:<18} {r['avg_turns']:>6.1f} {r['avg_tokens']:>8}")
        print("=" * 90)

    if not standard:
        return
    has_schema = any(r.get("schema_violations") is not None for r in standard)
    width = 100 if has_schema else 90
    print("\n" + "=" * width)
    header = f"{'Model':<25} {'Payload':<25} {'P-Eval':>8} {'Gen-Tok':>8} {'Gen':>7} {'Facts':>6} {'Viol':>5}"
    if has_schema:
        header += f" {'Schema':>7}"
    print(header)
    print("-" * width)
    for r in standard:
        viol = len(r.get("forbidden_violations", []))
        viol_str = f"{'!'+str(viol):>5}" if viol else f"{'0':>5}"
        line = (
            f"{r['model']:<25} {r['payload']:<25} "
            f"{r['prompt_eval_duration']/1e9:>7.2f}s "
            f"{r['eval_count']:>8} "
            f"{r['eval_duration']/1e9:>6.2f}s "
            f"{r['facts_score']:>5.0%} "
            f"{viol_str}"
        )
        if has_schema:
            sv = r.get("schema_violations")
            if sv is None:
                schema_str = f"{'—':>7}"
            elif sv:
                schema_str = f"{'!'+str(len(sv)):>7}"
            else:
                schema_str = f"{'0':>7}"
            line += f" {schema_str}"
        print(line)
    print("=" * width)


def main():
    global BACKEND
    p = argparse.ArgumentParser(description="Model sweep benchmark runner")
    p.add_argument("--payload", default="all",          help="Payload name or 'all'")
    p.add_argument("--ollama",  default=DEFAULT_OLLAMA, help="Base URL of the server (any --backend)")
    p.add_argument("--backend", choices=("ollama", "openai"), default="ollama",
                   help="'openai' posts the same payloads to /v1/chat/completions, for Radiance or "
                        "llama-server (needs --model; no pull, no eviction, no cold-load time)")
    p.add_argument("--model",   default=None,           help="Single model override (default: all from models.yaml)")
    p.add_argument("--runs",    type=int, default=1,    help="Runs per model/payload pair")
    p.add_argument("--snippet-len", type=int, default=300, help="Response snippet length in results (0=omit)")
    p.add_argument("--save-responses", action="store_true", help="Save full response text in JSONL (for DPO dataset generation)")
    p.add_argument("--temperature", type=float, default=None,
                   help="Override per-payload temperature for ALL payloads (deterministic sweeps). "
                        "Use 0.0 for code tasks per Mistral/Devstral docs. Leave unset to keep "
                        "per-payload spec.")
    p.add_argument("--dry-run",   action="store_true",    help="Print without executing")
    p.add_argument("--no-warmup", action="store_true",    help="Skip per-model warmup request")
    p.add_argument("--system-prompt", default=None,     help="Text appended to the system message of every payload")
    p.add_argument("--report",  default=None,
                   help="Write directly into a report's raw/ subdir, e.g. "
                        "'benchmarks/reports/task-model/2026-05-15-followup-formatting'. "
                        "Path is relative to repo root or absolute. When unset, writes to "
                        "benchmarks/results/ as a staging area (the 'explore then promote' workflow).")
    args = p.parse_args()
    BACKEND = args.backend
    if BACKEND == "openai" and not args.model:
        p.error("--backend openai needs --model: models.yaml lists Ollama tags")

    models = [args.model] if args.model else load_models(MODELS_FILE)

    # Preflight. `qwen3.8:27b` sat in models.yaml while ollama had never
    # pulled it (sweep 31915264873): every call for it failed, no rows were
    # written, and the sweep reported success with that model simply absent
    # from the comparison it was dispatched to make. The tag is real and
    # pullable — it was just not here.
    #
    # Refusing to start is the point. A sweep that silently drops a model
    # produces a report whose gaps look like findings.
    # Skipped for --dry-run, which exists to check payload wiring and prompt
    # shaping with no ollama at all. Requiring a reachable server to do that
    # was a regression: it made the one mode designed to work offline the one
    # mode that could not.
    present = None if args.dry_run else available_models(args.ollama)
    if not args.dry_run and present is None:
        print(f"ERROR: could not list models at {args.ollama} — refusing to "
              f"start a sweep without knowing which models are loaded",
              file=sys.stderr)
        sys.exit(1)
    absent = [] if args.dry_run else missing_models(models, present or set())
    if absent and BACKEND == "openai":
        print(f"ERROR: {args.ollama} does not serve {', '.join(absent)} "
              f"(it serves: {', '.join(sorted(present)) or 'nothing'})", file=sys.stderr)
        sys.exit(1)
    if absent:
        info(f"[preflight] not loaded: {', '.join(absent)} — pulling")
        failed = []
        for tag in absent:
            t0 = time.monotonic()
            ok, detail = pull_model(args.ollama, tag)
            dt = time.monotonic() - t0
            if ok:
                # Duration is logged because the intended end state is
                # pruning models that have not been used in a while and
                # letting a sweep pull them back on demand. What that costs
                # per model is the number that decision needs, and it is
                # only observable here.
                info(f"[preflight] {tag}: {detail} in {dt:.0f}s")
            else:
                failed.append((tag, detail))
        if failed:
            # Distinguish "no such model" from "could not load it" — one is a
            # typo in models.yaml, the other is a broken or too-large pull,
            # and they need different fixes.
            for tag, detail in failed:
                kind = ("not found in the registry"
                        if "not found" in detail.lower()
                        or "manifest" in detail.lower()
                        else "could not be pulled")
                print(f"ERROR: {tag} {kind}: {detail}", file=sys.stderr)
            print("       Refusing to run a partial comparison silently — a "
                  "sweep missing a model produces a report whose gaps look "
                  "like findings.", file=sys.stderr)
            sys.exit(1)
        # Re-check rather than trusting the pull: the model must be LOADABLE,
        # not merely reported as downloaded.
        present = available_models(args.ollama) or set()
        still = missing_models(models, present)
        if still:
            print(f"ERROR: pulled but still not listed by ollama: "
                  f"{', '.join(still)}", file=sys.stderr)
            sys.exit(1)

    specs = load_payloads(args.payload)

    if args.temperature is not None:
        info(f"Temperature override: all payloads → {args.temperature}")
        apply_temperature_override(specs, args.temperature)

    if args.system_prompt:
        info(f"System prompt injection: {args.system_prompt!r}")
        for spec in specs:
            if spec.get("type") == "cad_replay":
                spec["system"] = f"{spec.get('system', cad_replay.SYSTEM)}\n\n{args.system_prompt}"
            elif spec.get("type") == "agentic":
                base = spec.get("system", "You are a Kubernetes configuration assistant.")
                spec["system"] = f"{base}\n\n{args.system_prompt}"
            else:
                msgs = spec["payload"].setdefault("messages", [])
                sys_msgs = [m for m in msgs if m.get("role") == "system"]
                if sys_msgs:
                    sys_msgs[0]["content"] += f"\n\n{args.system_prompt}"
                else:
                    msgs.insert(0, {"role": "system", "content": args.system_prompt})

    validated_payloads = [s["name"] for s in specs if s.get("validate")]
    print(f"Benchmark sweep: models={models}  payloads={[s['name'] for s in specs]}  runs={args.runs}")
    if validated_payloads:
        info(f"schema/format validation enabled for: {validated_payloads}")

    if args.report:
        report_root = Path(args.report).expanduser().resolve()
        if not report_root.is_dir():
            sys.exit(f"ERROR: --report path is not a directory: {report_root}")
        out_dir = report_root / "raw"
    else:
        out_dir = RESULTS_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.datetime.now(datetime.UTC).strftime("%Y%m%dT%H%M%SZ")
    out_path = out_dir / f"sweep_{ts}.jsonl"

    meta = {} if args.dry_run else collect_metadata(args.ollama, specs)
    if meta:
        info(f"ollama={meta['ollama_version']}  host={meta['hostname']}  commit={meta['git_commit']}"
             + ("  [dirty]" if meta.get("git_dirty") else ""))
        with open(out_path, "a") as f:
            f.write(json.dumps({"type": "metadata", "ts": ts, **meta}) + "\n")

    results = []
    for model in models:
        info(f"{'='*50}")
        info(f"MODEL: {model}")
        info(f"{'='*50}")
        if not args.dry_run and not args.no_warmup:
            # Empty VRAM first so the warmup below measures a genuine cold
            # load. Disk is untouched: the weights stay pulled, only the
            # memory residency is dropped.
            # The other servers load at start-up and have no unload call, so
            # their warmup is never a cold load: read that from their log.
            if BACKEND == "openai":
                info("backend=openai: model already loaded; the warmup's "
                     "cold_load figure is NOT a cold load")
                evicted_ok, evicted = True, []
            else:
                evicted_ok, evicted = evict_all(args.ollama)
            if not evicted_ok:
                # Not fatal, but must not pass silently — the load time about
                # to be recorded may be a warm one, and a warm number sitting
                # in a column labelled cold is worse than no number.
                info("::warning::could not empty VRAM before warming "
                     f"{model} — its load time may not be a cold one")
            elif evicted:
                info(f"evicted from VRAM: {', '.join(evicted)}")
            if not warmup_model(args.ollama, model):
                # Refusing beats publishing. Numbers from an unwarmed model
                # are wrong in a direction nobody can see afterwards, and
                # --no-warmup remains available for anyone who wants them
                # anyway.
                print(f"ERROR: {model} would not warm up after 3 attempts — "
                      f"refusing to record latencies that would include "
                      f"model load time as if it were inference",
                      file=sys.stderr)
                sys.exit(1)
        for spec in specs:
            result = run_one(spec, args.ollama, model, args.runs, args.snippet_len, args.dry_run, args.save_responses)
            if result is not None:
                result.update(meta)
                results.append(result)
                with open(out_path, "a") as f:
                    f.write(json.dumps(result) + "\n")
                    f.flush()

    print_summary(results)
    if not args.dry_run and results:
        info(f"Results written to {out_path}")
        (out_dir / ".last_result").write_text(str(out_path))


if __name__ == "__main__":
    main()
