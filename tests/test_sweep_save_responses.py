#!/usr/bin/env python3
"""model-sweep exposes run_benchmark.py's --save-responses (model-testing#210).

Without it, the artifacts carry only a 300-char `response_snippet`, so
diagnosing a low score (qwen3.6:35b at 33% on family_citation_discipline)
meant re-running the payload locally just to read what the model said.

These tests RUN the workflow's own shell, not a regex over it: the `Run sweep`
and `Generate cache key` step bodies are rendered with the given inputs and
executed under bash, with `python` stubbed to print its argv. That checks the
flag is passed when asked, is absent otherwise, and -- the part a regex would
miss -- that the cache key tells the two apart. The key's own comment says it:
anything that changes what a run PRODUCES has to be part of what identifies
it. Without that, a save_responses=true sweep restores a cached false run and
the text it was asked for never exists.

`github.event.inputs.*` values are strings ("true"/"false"), and a dispatch
that omits the input (resweep-on-upgrade.yaml) must behave like false.

Run: python3 -m pytest tests/test_sweep_save_responses.py
"""
from __future__ import annotations

import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
SWEEP = yaml.safe_load((ROOT / ".github/workflows/model-sweep.yaml").read_text())
PAYLOAD = "family_citation_discipline"


def _step(name_prefix: str) -> dict:
    for job in SWEEP["jobs"].values():
        for step in job.get("steps", []):
            if str(step.get("name", "")).startswith(name_prefix):
                return step
    raise AssertionError(f"step {name_prefix!r} not found")


def _render(text: str, inputs: dict[str, str]) -> str:
    """Evaluate the `${{ }}` forms these steps use. An absent input renders
    as '' -- what GitHub gives `github.event.inputs.X` when X is not set."""
    def expr(m: re.Match) -> str:
        e = m.group(1).strip()
        if e == "matrix.payload":
            return PAYLOAD
        if e == "steps.ollama.outputs.version":
            return "0.0.0-test"
        fm = re.fullmatch(r"github\.event\.inputs\.(\w+)(?:\s*\|\|\s*'([^']*)')?", e)
        if fm:
            return inputs.get(fm.group(1), "") or (fm.group(2) or "")
        raise AssertionError(f"test does not know how to render ${{{{ {e} }}}}")
    return re.sub(r"\$\{\{(.*?)\}\}", expr, text)


def _run(step_prefix: str, inputs: dict[str, str]) -> tuple[str, str]:
    """Execute a step's `run:` with its rendered `env:`; return (stdout,
    GITHUB_OUTPUT contents)."""
    step = _step(step_prefix)
    with tempfile.TemporaryDirectory() as tmp:
        stub = Path(tmp, "python")
        stub.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
        stub.chmod(0o755)
        out = Path(tmp, "github_output")
        out.touch()
        env = {k: v for k, v in os.environ.items() if k in ("HOME", "LANG")}
        env["PATH"] = f"{tmp}:{os.environ['PATH']}"
        env["GITHUB_OUTPUT"] = str(out)
        for k, v in (step.get("env") or {}).items():
            env[k] = _render(str(v), inputs)
        proc = subprocess.run(["bash", "-e", "-c", _render(step["run"], inputs)],
                              cwd=ROOT, env=env, capture_output=True, text=True)
        self_out = out.read_text()
    assert proc.returncode == 0, proc.stderr
    return proc.stdout, self_out


def _argv(inputs: dict[str, str]) -> list[str]:
    return _run("Run sweep", inputs)[0].splitlines()


def _key(inputs: dict[str, str]) -> str:
    m = re.search(r"^key=(.*)$", _run("Generate cache key", inputs)[1], re.M)
    assert m, "cache key step wrote no key"
    return m.group(1)


class SaveResponsesInputTest(unittest.TestCase):

    def test_the_input_is_an_optional_boolean_defaulting_to_false(self):
        spec = SWEEP[True]["workflow_dispatch"]["inputs"]["save_responses"]
        self.assertEqual(spec["type"], "boolean")
        self.assertIs(spec["default"], False)
        self.assertFalse(spec.get("required", False))

    def test_true_passes_the_flag(self):
        self.assertIn("--save-responses", _argv({"save_responses": "true"}))

    def test_false_passes_nothing(self):
        self.assertNotIn("--save-responses", _argv({"save_responses": "false"}))

    def test_an_absent_input_passes_nothing(self):
        """resweep-on-upgrade.yaml dispatches without naming it."""
        self.assertNotIn("--save-responses", _argv({}))

    def test_the_other_arguments_are_unchanged(self):
        """Guard the guard: the stub really is seeing run_benchmark.py's
        argv, so the assertions above are not passing on empty output."""
        argv = _argv({"save_responses": "true", "runs": "5"})
        self.assertEqual(argv[0], "benchmarks/run_benchmark.py")
        self.assertIn(PAYLOAD, argv)
        self.assertEqual(argv[argv.index("--runs") + 1], "5")


class SaveResponsesCacheKeyTest(unittest.TestCase):

    def test_true_and_false_never_share_a_cache_entry(self):
        self.assertNotEqual(_key({"save_responses": "true"}),
                            _key({"save_responses": "false"}))

    def test_false_and_absent_keep_the_existing_key(self):
        """Every sweep before #210 ran without the flag. Keeping that key
        unchanged for false means existing cache entries stay valid instead
        of forcing a full re-sweep the first time this lands."""
        self.assertEqual(_key({"save_responses": "false"}), _key({}))
        self.assertNotIn("save", _key({}).lower())


if __name__ == "__main__":
    unittest.main()
