#!/usr/bin/env python3
"""The sweep cache key must change when the HARNESS changes.

Sweep 33831285722 ran for nine hours across 25 payloads and produced no
`answer_words` at all, so ANALYZE-TERSENESS reported `terse=none` and the
whole point of model-testing#104 silently did not happen.

The results were never generated. Every JSONL on the PVC carried an mtime
inside the same minute (`Sep 4 02:56`) for a nine-hour sweep, and the
truncation counts came back byte-identical to the previous run:

    truncated=gemma4:26b-a4b-it-qat:2,glm-4.7-flash:q4_K_M:1,
              nemotron-3.5-lightning:30b-a3b-q4_K_M:4,qwen3.5:27B:8,
              qwen3.6:27B:2,qwen3.6:35b:2

They were restored from cache. The key is built from the payload file,
models.yaml, runs, model override, system prompt and the ollama version --
and NOT from `run_benchmark.py`. #104 changed what the harness records
without touching any of those, so the key was unchanged and stale results
were served in place of the run.

This is the same class the ollama version was added for. test-cache.yaml
says so in its own words:

    an ollama 0.24 -> 0.30.2 upgrade silently hit cache because the
    version was not part of the key

Same shape, different input: anything that changes what a run PRODUCES
must be part of what identifies it.

Run: python3 -m pytest tests/test_sweep_cache_key.py
"""
from __future__ import annotations

import re
import unittest
from pathlib import Path

WF = (Path(__file__).resolve().parent.parent
      / ".github/workflows/model-sweep.yaml").read_text()


def _key_step() -> str:
    """The `Generate cache key` step's shell body."""
    m = re.search(r"name: Generate cache key(.*?)\n      - name: ", WF, re.S)
    assert m, "Generate cache key step not found"
    return m.group(1)


class CacheKeyCoversTheHarnessTest(unittest.TestCase):

    def test_the_step_still_exists(self):
        """Guard the guard: if the step is renamed, every assertion below
        would fail loudly rather than pass vacuously."""
        self.assertIn("KEY=", _key_step())

    def test_the_harness_is_hashed_into_the_key(self):
        """The actual fix. Without this, changing what run_benchmark.py
        RECORDS leaves the key identical and the cache serves results from
        before the change."""
        step = _key_step()
        self.assertIn("run_benchmark.py", step,
                      "cache key does not depend on the benchmark harness")

    def test_the_harness_hash_is_actually_used_in_the_key(self):
        """Computing a hash and forgetting to concatenate it would look
        entirely correct in review and change nothing at all."""
        step = _key_step()
        m = re.search(r"HARNESS_HASH=\$\(sha256sum ([^\)]*run_benchmark\.py)", step)
        self.assertIsNotNone(m, "no HARNESS_HASH computed from run_benchmark.py")
        key_line = next(l for l in step.splitlines() if l.strip().startswith("KEY="))
        self.assertIn("HARNESS_HASH", key_line,
                      "HARNESS_HASH is computed but never used in KEY")

    def test_the_inputs_that_already_mattered_are_still_there(self):
        """Adding one input must not quietly drop another -- each of these
        was added because omitting it served stale results once."""
        key_line = next(l for l in _key_step().splitlines()
                        if l.strip().startswith("KEY="))
        for token in ("PAYLOAD_HASH", "MODELS_HASH", "RUNS",
                      "SYSPROMPT_HASH", "OLLAMA_VERSION"):
            with self.subTest(token=token):
                self.assertIn(token, key_line)


# --- temperature (#231) ---------------------------------------------------
#
# `temperature` overrides the sampling temperature for EVERY payload, so it
# changes what a run PRODUCES. A temperature=0.0 sweep must not restore a
# temperature=1.0 sweep's results. The tests below RUN the step's shell body
# (with the ${{ }} expressions rendered the way Actions would) rather than
# grep it, so they check the key that is actually produced.

import os
import subprocess
import tempfile

REPO = Path(__file__).resolve().parent.parent
PAYLOAD = "agentic_imageupdater"


def _step_env() -> dict[str, str]:
    """The step's `env:` block, as {NAME: expression}."""
    m = re.search(r"\n        env:\n(.*?)\n        run: \|", _key_step(), re.S)
    assert m, "Generate cache key step has no env: block"
    env = {}
    for line in m.group(1).splitlines():
        mm = re.match(r"\s+([A-Z_]+):\s*(.*)$", line)
        if mm:
            env[mm.group(1)] = mm.group(2)
    return env


def _run_body() -> str:
    m = re.search(r"\n        run: \|\n(.*)", _key_step(), re.S)
    assert m, "Generate cache key step has no run: block"
    return m.group(1)


def _render(expr: str, inputs: dict[str, str]) -> str:
    """Evaluate the small subset of Actions expressions this step uses."""
    def one(m: re.Match) -> str:
        e = m.group(1).strip()
        default = ""
        dm = re.match(r"(.*?)\s*\|\|\s*'([^']*)'$", e)
        if dm:
            e, default = dm.group(1).strip(), dm.group(2)
        if e == "matrix.payload":
            return PAYLOAD
        if e == "steps.ollama.outputs.version":
            return "0.30.2"
        if e.startswith("github.event.inputs."):
            return inputs.get(e.removeprefix("github.event.inputs."), "") or default
        raise AssertionError(f"unhandled expression in key step: {e}")
    return re.sub(r"\$\{\{(.*?)\}\}", one, expr)


def _key(**inputs: str) -> str:
    env = {k: _render(v, inputs) for k, v in _step_env().items()}
    script = _render(_run_body(), inputs)
    with tempfile.NamedTemporaryFile("r") as out:
        res = subprocess.run(
            ["bash", "-euo", "pipefail", "-c", script], cwd=REPO,
            env={"PATH": os.environ["PATH"], "GITHUB_OUTPUT": out.name, **env},
            capture_output=True, text=True, check=True)
        lines = [l for l in Path(out.name).read_text().splitlines()
                 if l.startswith("key=")]
    assert len(lines) == 1, res.stdout + res.stderr
    return lines[0].removeprefix("key=")


class CacheKeyCoversTemperatureTest(unittest.TestCase):

    def test_different_temperatures_give_different_keys(self):
        self.assertNotEqual(_key(temperature="0.0"), _key(temperature="1.0"))

    def test_a_set_temperature_differs_from_the_per_payload_default(self):
        self.assertNotEqual(_key(temperature="0.0"), _key(temperature=""))

    def test_blank_temperature_keeps_todays_key(self):
        """Blank = per-payload spec, what every earlier sweep ran with: its
        key must not change, so existing caches still hit."""
        key = _key(temperature="")
        # Today's key ends at the harness hash when save_responses is unset.
        self.assertRegex(key, r"-o0\.30\.2-h[0-9a-f]{16}$")

    def test_temperature_reaches_the_script_through_env_only(self):
        """Interpolating a free-text input into the shell body is script
        injection; it must arrive as an environment variable."""
        self.assertIn("github.event.inputs.temperature",
                      " ".join(_step_env().values()))
        self.assertNotIn("inputs.temperature", _run_body())
