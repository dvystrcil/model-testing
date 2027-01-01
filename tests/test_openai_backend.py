#!/usr/bin/env python3
"""The sweep against an OpenAI-style server (homelab#3070 AC3).

AC3 compares one model on Ollama, Radiance and llama-server with the SAME
payloads. Payload files are written for Ollama's native /api/chat, so the
runner translates at one seam, `ollama_chat`, and every scorer above it stays
unchanged. What these tests protect is the comparison, not just the plumbing:
a setting that reaches one server and not another makes the numbers unequal
without any error.

Both servers return llama.cpp's `timings` object on /v1/chat/completions
(Radiance 2.14.0: core/server/oai.cpp timings_json).

Run: python3 -m pytest tests/test_openai_backend.py
"""
import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "benchmarks"))
import run_benchmark as rb  # noqa: E402

TIMINGS = {"cache_n": 10, "prompt_n": 90, "prompt_ms": 45.0,
           "predicted_n": 20, "predicted_ms": 400.0}


def reply(message=None, timings=TIMINGS, finish="stop"):
    out = {"choices": [{"finish_reason": finish,
                        "message": message or {"role": "assistant", "content": "hi"}}],
           "usage": {"prompt_tokens": 100, "completion_tokens": 20}}
    if timings is not None:
        out["timings"] = timings
    return out


@pytest.fixture
def server(monkeypatch):
    """Capture the request; answer with `server["reply"]`."""
    state = {"reply": reply()}

    class _Resp:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self): return json.dumps(state["reply"]).encode()

    def fake_urlopen(req, timeout):
        state["url"] = req.full_url
        state["body"] = json.loads(req.data) if req.data else None
        state["timeout"] = timeout
        return _Resp()

    monkeypatch.setattr(rb.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(rb, "BACKEND", "openai")
    return state


def chat(**payload):
    return rb.ollama_chat("http://srv/", {"model": "m", "messages": [], **payload})


# --- the default is untouched ------------------------------------------------

def test_default_backend_is_ollama_and_posts_native(server, monkeypatch):
    monkeypatch.setattr(rb, "BACKEND", "ollama")
    p = {"model": "m", "messages": [], "options": {"num_predict": 7}}
    rb.ollama_chat("http://srv", p)
    assert server["url"] == "http://srv/api/chat"
    assert server["body"] == p


def test_module_default_is_ollama():
    assert rb.BACKEND == "ollama"


# --- request: send what Ollama acts on, nothing else --------------------------

def test_posts_to_chat_completions_with_the_same_timeout(server):
    p = {"model": "m", "messages": [], "options": {"num_predict": 12288}}
    rb.ollama_chat("http://srv/", p)
    assert server["url"] == "http://srv/v1/chat/completions"
    assert server["timeout"] == rb.http_timeout_for(p)


def test_options_become_openai_fields(server):
    chat(options={"num_predict": 4096, "temperature": 0.2, "top_k": 20,
                  "top_p": 0.9, "min_p": 0.1, "seed": 3, "stop": ["x"],
                  "num_gpu": -1, "num_ctx": 8192})
    b = server["body"]
    assert b["max_tokens"] == 4096
    assert (b["temperature"], b["top_k"], b["top_p"]) == (0.2, 20, 0.9)
    assert (b["min_p"], b["seed"], b["stop"]) == (0.1, 3, ["x"])
    assert b["stream"] is False
    for k in ("options", "num_gpu", "num_ctx", "num_predict"):
        assert k not in b


def test_top_level_temperature_is_dropped_because_ollama_ignores_it(server):
    """api/types.go ChatRequest has no `temperature`: Ollama never applied
    the top-level one in the payload files. Sending it to the other servers
    only would compare different sampling."""
    chat(temperature=0.1)
    assert "temperature" not in server["body"]


def test_unknown_option_is_an_error_not_a_silent_difference(server):
    with pytest.raises(ValueError, match="mirostat"):
        chat(options={"mirostat": 2})


@pytest.mark.parametrize("think,want", [
    (False, {"chat_template_kwargs": {"enable_thinking": False}}),
    (True, {"chat_template_kwargs": {"enable_thinking": True}}),
    ("low", {"reasoning_effort": "low"}),
])
def test_think(server, think, want):
    chat(think=think)
    for k, v in want.items():
        assert server["body"][k] == v
    assert "think" not in server["body"]


def test_format(server):
    chat(format="json")
    assert server["body"]["response_format"] == {"type": "json_object"}
    chat(format={"type": "object"})
    assert server["body"]["response_format"] == {
        "type": "json_schema",
        "json_schema": {"name": "reply", "schema": {"type": "object"}}}
    assert "format" not in server["body"]


def test_tool_history_gets_ids_and_string_arguments(server):
    """Ollama's history has dict arguments and no ids; OpenAI needs both."""
    history = [
        {"role": "user", "content": "go"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"function": {"name": "a", "arguments": {"p": 1}}},
            {"function": {"name": "b", "arguments": {}}}]},
        {"role": "tool", "content": "ra"},
        {"role": "tool", "content": "rb"},
    ]
    before = json.dumps(history)
    chat(messages=history, tools=[{"type": "function"}])
    m = server["body"]["messages"]
    calls = m[1]["tool_calls"]
    assert [json.loads(c["function"]["arguments"]) for c in calls] == [{"p": 1}, {}]
    assert all(c["type"] == "function" for c in calls)
    assert len({c["id"] for c in calls}) == 2
    assert [x["tool_call_id"] for x in m[2:]] == [c["id"] for c in calls]
    assert server["body"]["tools"] == [{"type": "function"}]
    assert json.dumps(history) == before, "the caller's history must not change"


# --- response: the shape every scorer already reads ---------------------------

def test_response_maps_to_ollama_fields(server):
    r = chat()
    assert r["message"]["content"] == "hi"
    assert r["done_reason"] == "stop"
    # Rate = tokens PROCESSED / time. usage.prompt_tokens includes cached
    # tokens and would overstate it.
    assert (r["prompt_eval_count"], r["prompt_eval_duration"]) == (90, 45_000_000)
    assert (r["eval_count"], r["eval_duration"]) == (20, 400_000_000)
    assert r["total_duration"] > 0
    assert rb.eval_rate(r) == pytest.approx(50.0)


def test_truncation_is_still_visible(server):
    server["reply"] = reply(finish="length")
    assert chat()["done_reason"] == "length"


def test_reasoning_is_kept_out_of_the_answer(server):
    server["reply"] = reply({"content": None, "reasoning_content": "hmm"})
    m = chat()["message"]
    assert (m["content"], m["thinking"]) == ("", "hmm")


def test_tool_calls_come_back_with_dict_arguments(server):
    server["reply"] = reply({"content": None, "tool_calls": [
        {"id": "1", "type": "function",
         "function": {"name": "a", "arguments": '{"p": 1}'}}]})
    assert chat()["message"]["tool_calls"][0]["function"] == {
        "name": "a", "arguments": {"p": 1}}


def test_missing_timings_is_an_error_not_zero_speed(server):
    server["reply"] = reply(timings=None)
    with pytest.raises(ValueError, match="timings"):
        chat()


# --- around the request --------------------------------------------------------

def test_models_come_from_v1_models(server):
    server["reply"] = {"data": [{"id": "qwen4:35b-a3b"}]}
    assert rb.available_models("http://srv") == {"qwen4:35b-a3b"}
    assert server["url"] == "http://srv/v1/models"


def _main(monkeypatch, *argv):
    monkeypatch.setattr(sys, "argv", ["run_benchmark.py", *argv])
    monkeypatch.setattr(rb, "BACKEND", "ollama")
    rb.main()


def test_openai_backend_needs_a_named_model(monkeypatch, capsys):
    with pytest.raises(SystemExit):
        _main(monkeypatch, "--backend", "openai", "--dry-run")
    assert "--model" in capsys.readouterr().err


def test_openai_backend_never_pulls(server, monkeypatch, capsys):
    server["reply"] = {"data": [{"id": "other"}]}
    monkeypatch.setattr(rb, "pull_model",
                        lambda *a, **k: pytest.fail("tried to pull"))
    with pytest.raises(SystemExit):
        _main(monkeypatch, "--backend", "openai", "--model", "m",
              "--payload", "factual_recall")
    assert "does not serve" in capsys.readouterr().err


def test_metadata_names_the_backend(server):
    meta = rb.collect_metadata("http://srv", [])
    assert meta["backend"] == "openai"


# --- the workflow ---------------------------------------------------------------

WF = (ROOT / ".github/workflows/model-sweep.yaml").read_text()


def _step(name):
    m = re.search(rf"\n      - name: {re.escape(name)}(.*?)(?=\n      - |\n  \w)", WF, re.S)
    assert m, f"step {name!r} not found"
    return m.group(1)


def test_workflow_offers_the_three_backends():
    m = re.search(r"\n      backend:\n(.*?)(?=\n      \w+:\n|\n\n)", WF, re.S)
    assert m, "no backend input"
    for b in ("ollama", "radiance", "llama-server"):
        assert re.search(rf"- {b}\n", m.group(1) + "\n"), b
    assert "default: ollama" in m.group(1)


@pytest.mark.parametrize("step", ["Probe ollama version", "Generate cache key",
                                  "Restore cached results", "Save results to cache"])
def test_other_backends_never_touch_the_cache(step):
    """The key names the OLLAMA version. A Radiance run keyed on it would be
    served Ollama's numbers, or the reverse."""
    assert "env.BACKEND == 'ollama'" in _step(step)


def test_sweep_step_passes_the_backend():
    s = _step("Run sweep — ${{ matrix.payload }}")
    assert "--backend openai" in s
    for host in ("radiance.ollama.svc", "llama-server.ollama.svc"):
        assert host in s


def test_prompt_timing_is_kept_per_run(server):
    """Repeat runs hit the prompt cache, so the averaged prompt_tps mixes a
    cold prompt with cached ones. AC3 compares run 1; the row must keep it."""
    spec = {"name": "p", "payload": {"messages": [{"role": "user", "content": "x"}]}}
    row = rb.run_one(spec, "http://srv", "m", runs=2, snippet_len=0, dry_run=False)
    assert [(r["prompt_eval_count"], r["prompt_eval_duration"])
            for r in row["per_run"]] == [(90, 45_000_000)] * 2
