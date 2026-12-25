#!/usr/bin/env python3
"""The confabulation guard and the text the summariser was given.

Sweep 51675000948 failed analyze with `invented=any-of`: the prompt's own
scoring note, quoted back. Every false alarm before it (`a9ba7a4`,
`harbor-core`, `abc1234`, `beautifolsoup4`) was also a word from the input.
So a word from the input is a quotation. The exception is a MODEL the input
names: quoting its name is no licence to claim results for it.

Every test drives `main()`, so the prompt is the real one.
"""
import contextlib
import importlib.util
import io
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

BIN = Path(__file__).resolve().parent.parent / "benchmarks"
_spec = importlib.util.spec_from_file_location("analyze", BIN / "analyze.py")
mod = importlib.util.module_from_spec(_spec)
sys.modules["analyze"] = mod
_spec.loader.exec_module(mod)

MODEL = "qwen4:35b-a3b"


def row(payload="family_citation_discipline", **extra):
    return {"model": MODEL, "payload": payload, "runs": 3, "facts_score": 1.0,
            "forbidden_violations": [], "eval_count": 1921,
            "eval_duration": 41000000000, "gen_tps": 46.8, **extra}


def run(analysis, rows, expect_models=MODEL):
    """main() on `rows`; returns (marker line, the prompt it sent)."""
    meta = {"type": "metadata", "ts": "2026-12-24T22:09:06Z",
            "ollama_version": "0.0.0", "hostname": "synthetic-host",
            "git_commit": "0000000", "git_dirty": False}
    err = io.StringIO()
    with tempfile.TemporaryDirectory() as tmp:
        res, prompt = Path(tmp) / "results.jsonl", Path(tmp) / "prompt.txt"
        res.write_text("\n".join(json.dumps(r) for r in [meta, *rows]) + "\n")
        with mock.patch.object(mod, "ollama_chat", return_value=analysis), \
                mock.patch.object(sys, "argv", [
                    "analyze.py", str(res), "--out", str(Path(tmp) / "r.md"),
                    "--prompt-out", str(prompt),
                    "--expect-models", expect_models]), \
                contextlib.redirect_stderr(err):
            mod.main()
        sent = prompt.read_text()
    lines = [ln for ln in err.getvalue().splitlines()
             if ln.startswith("ANALYZE-CONFABULATION")]
    assert len(lines) == 1, err.getvalue()
    return lines[0], sent


def marker(invented="none", ambiguous="none"):
    return (f"ANALYZE-CONFABULATION invented={invented} "
            f"ambiguous={ambiguous} abbreviated=none")


class QuotingTheInputIsNotInventionTest(unittest.TestCase):

    def test_the_51675000948_report_shape_passes(self):
        got, _ = run("Under `any-of` scoring, missing these optional "
                     "phrasings carries no penalty.", [row()])
        self.assertEqual(got, marker())

    def test_any_word_of_any_prompt_passes_unless_it_names_a_model(self):
        """The class: quote back every word of every payload's prompt. What
        is left is exactly the models that payload prose names."""
        specs = mod._payload_specs()
        self.assertGreater(len(specs), 30)
        _, prompt = run("", [row(p) for p in sorted(specs)])
        words = {w for w in re.findall(r"[a-z0-9][a-z0-9._-]*[a-z0-9]",
                                       prompt.lower())}
        got, _ = run(" ".join(f"`{w}`" for w in sorted(words)),
                     [row(p) for p in sorted(specs)])
        flagged = got.split("invented=")[1].split(" ambiguous=")[0]
        self.assertEqual(flagged, "coder-next,gemma4,llama3.2,qwen3.6")

    def test_a_word_after_an_escaped_newline_passes(self):
        """The prompt holds answers as JSON, where a line starts `\\nabc1234`."""
        got, _ = run("It wrote `abc1234` and `foo-1`.", [
            row(response_text='notes:\nabc1234 fix\n{"x": "\\nfoo-1"}')])
        self.assertEqual(got, marker())


class AModelTheInputNamesIsStillGradedTest(unittest.TestCase):
    """The input names models that ran nothing: in payload prose, in answers,
    in the declared roster. Claiming results for one is still invention."""

    def assertInvented(self, name, rows, **kw):
        got, prompt = run(f"`{name}` scored 98.5%.", rows, **kw)
        self.assertIn(name.lower(), prompt.lower())  # premise: input has it
        self.assertEqual(got, marker(invented=name))

    def test_a_tagged_model_in_an_answer(self):
        self.assertInvented("qwen3.10:30b",
                            [row(response_text="Try qwen3.10:30b.")])

    def test_the_untagged_part_of_a_tagged_model_in_the_input(self):
        """`jamba9:30b` is in the input, so `jamba9` names a model too,
        though no declared model has that family."""
        self.assertInvented("jamba9", [row(response_text="Use jamba9:30b.")])

    def test_a_roster_nickname_in_payload_prose(self):
        """This payload's description says `coder-next`; the sweep ran one
        other model, so the known names alone do not cover it."""
        self.assertInvented("coder-next",
                            [row("surgical_edit_kroger_pip_removal")])

    def test_an_untagged_relative_of_a_known_model(self):
        for name in ("claude-sonnet-4", "gemma-5", "qwen3.9"):
            with self.subTest(name=name):
                self.assertInvented(
                    name, [row(response_text=f"I am {name}, hello.")])

    def test_a_declared_model_that_ran_nothing(self):
        for name in ("qwen3.8:27b", "gpt-4o"):
            with self.subTest(name=name):
                self.assertInvented(
                    name, [row(response_text=f"Unlike {name}, I can.")],
                    expect_models=f"{MODEL},{name}")

    def test_an_ambiguous_prefix_in_the_input(self):
        got, _ = run("`qwen3.6` won.", [row(response_text="qwen3.6 is good")],
                     expect_models=f"{MODEL},qwen3.6:35b,qwen3.6:27B")
        self.assertEqual(got, marker(ambiguous="qwen3.6"))

    def test_a_vendor_word_without_a_version_is_a_quotation(self):
        """The roster has an NVIDIA-Nemotron; a device plugin is not one."""
        got, _ = run("`nvidia-device-plugin` was named.", [
            row(response_text="nvidia-device-plugin-daemonset-x2k9q")])
        self.assertEqual(got, marker())


if __name__ == "__main__":
    unittest.main()
