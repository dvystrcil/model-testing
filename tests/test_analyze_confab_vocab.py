#!/usr/bin/env python3
"""The confabulation guard and the run's inputs and answers (model-testing#225).

Two sweeps failed analyze on correct reports:

  * Run 48389465049 (log_triage_replay) was flagged for
    `argocd-image-updater` and `longhorn-csi-snapshotter`. The payload names
    both, but only inside longer identifiers such as pod names
    (`<component>-controller-<hash>`), so the whole-word vocabulary of
    model-testing#216 did not contain them.
  * Run 48384090579 (release_notes_replay) was flagged for `abc1234`, a
    placeholder SHA the MODEL wrote in its answer. The summary quoted the
    answer it was describing.

The fixtures here are synthetic: a made-up payload and made-up answers with
the same shape. `_payload_specs` is replaced so the test owns the payload.
"""
import contextlib
import importlib.util
import io
import json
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

MODEL = "qwen3.6:35b"

# A payload shaped like log_triage_replay: components appear only inside
# pod and container names, never as a word of their own.
SYNTH_PAYLOAD = {
    "description": "Triage synthetic cluster logs.",
    "groups": [
        {"lines": [
            {"pod": "widget-sync-controller-7c4d9f8b6-x2k9q",
             "container": "widget-sync-controller",
             "message": "reconcile failed"},
            {"pod": "gizmo-csi-snapshotter-0",
             "container": "gizmo-csi-snapshotter-sidecar",
             "message": "snapshot timed out"},
        ]},
    ],
}


def _row(payload, **extra):
    return {"model": MODEL, "payload": payload, "runs": 3, "facts_score": 0.8,
            "forbidden_violations": [], "eval_count": 600,
            "eval_duration": 10_000_000_000, "gen_tps": 56.0, **extra}


def confab_marker(rows, analysis, specs=None):
    """Run analyze.py's main() on synthetic rows; return its marker line."""
    meta = {"type": "metadata", "ts": "2026-12-09T21:07:06Z",
            "ollama_version": "0.0.0", "hostname": "synthetic-host",
            "git_commit": "0000000", "git_dirty": False}
    err = io.StringIO()
    with tempfile.TemporaryDirectory() as tmp:
        res = Path(tmp) / "results.jsonl"
        res.write_text("\n".join(json.dumps(r) for r in [meta, *rows]) + "\n")
        with mock.patch.object(mod, "ollama_chat", return_value=analysis), \
                mock.patch.object(mod, "_payload_specs",
                                  return_value=specs or {}), \
                mock.patch.object(sys, "argv", [
                    "analyze.py", str(res), "--out", str(Path(tmp) / "r.md")]), \
                contextlib.redirect_stderr(err):
            mod.main()
    lines = [ln for ln in err.getvalue().splitlines()
             if ln.startswith("ANALYZE-CONFABULATION")]
    assert len(lines) == 1, err.getvalue()
    return lines[0]


CLEAN = ("ANALYZE-CONFABULATION invented=none ambiguous=none "
         "abbreviated=none")


class PayloadComponentsAreNotInventionTest(unittest.TestCase):
    """AC1/AC2: a component named only inside a longer payload identifier."""

    def test_the_48389465049_report_shape_passes(self):
        analysis = (f"`{MODEL}` flagged `widget-sync` and "
                    "`gizmo-csi-snapshotter` correctly.")
        self.assertEqual(
            confab_marker([_row("synth_triage")], analysis,
                          {"synth_triage": SYNTH_PAYLOAD}),
            CLEAN)


class AnswerTextIsNotInventionTest(unittest.TestCase):
    """AC1: identifiers the models wrote in their answers are the report's
    subject. Run 48384090579's summary quoted a placeholder SHA the model
    invented, as an example of its `invented_refs` failure."""

    def test_the_48384090579_report_shape_passes(self):
        row = _row("synth_notes", release_notes={"per_call": [
            {"content": "## Changes\n- fix the thing (abc1234)"}]})
        analysis = (f"`{MODEL}` hallucinates placeholder SHAs (`abc1234`) "
                    "when the commit list is empty.")
        self.assertEqual(confab_marker([row], analysis), CLEAN)

    def test_a_component_only_an_answer_names_passes(self):
        """The triage answers can name a component the payload never does."""
        row = _row("synth_triage", log_triage={"per_call": [
            {"content": '{"component": "gizmo-csi-resizer-0"}'}]})
        self.assertEqual(
            confab_marker([row], "`gizmo-csi-resizer` was missed.",
                          {"synth_triage": SYNTH_PAYLOAD}),
            CLEAN)


class ViolationTextIsNotInventionTest(unittest.TestCase):
    """A surgical-edit violation quotes the lines the model changed. Run
    49741186611's paired summary quoted the typo `beautifolsoup4` from one."""

    def test_a_typo_quoted_from_a_violation_passes(self):
        row = _row("synth_edit", schema_violations=[
            "changes beyond the requested edit: -requests beautifulsoup4 | "
            "+requests beautifolsoup4"])
        self.assertEqual(
            confab_marker([row], "One run wrote `beautifolsoup4`."), CLEAN)


class IssueAC1EquivalentTest(unittest.TestCase):
    """The issue's AC1 Verify line calls `classify_named_models(rows, payload,
    answers)`; the real signature is `(analysis, known, computed,
    environment)`. This is the same check against the real interface."""

    def test_payload_and_answer_strings_are_not_invented(self):
        vocab = (mod.identifier_spans(json.dumps(
                     {"group": ["argocd-image-updater-controller-9f69f"]}))
                 | mod.answer_tokens([{"x": {"per_call": [
                     {"content": "abc1234"}]}}]))
        invented, ambiguous, _ = mod.classify_named_models(
            "`argocd-image-updater` and `abc1234`", [MODEL],
            computed=[MODEL], environment=vocab)
        self.assertEqual((invented, ambiguous), ([], []))


class RealInventionStillFailsTest(unittest.TestCase):
    """AC3: the vocabulary never excuses a model the run did not have."""

    def setUp(self):
        self.specs = {"synth_triage": {**SYNTH_PAYLOAD,
                                       "notes": "foo bar foo-bar"}}
        self.row = _row("synth_triage", log_triage={"per_call": [
            {"content": "foo and bar, also foo.bar"}]})

    def test_an_invented_tag_is_flagged_end_to_end(self):
        """`foo` and `bar` are both in the payload and the answers; the
        tag `foo2:bar` is in neither, and ":" never enters the vocabulary."""
        self.assertEqual(
            confab_marker([self.row], "`foo2:bar` scored 99%.", self.specs),
            "ANALYZE-CONFABULATION invented=foo2:bar "
            "ambiguous=none abbreviated=none")

    def test_an_answer_naming_a_tagged_model_does_not_excuse_it(self):
        row = _row("synth_triage", log_triage={"per_call": [
            {"content": "I am qwen3.10:30b."}]})
        self.assertEqual(
            confab_marker([row], "`qwen3.10:30b` scored 99%.", self.specs),
            "ANALYZE-CONFABULATION invented=qwen3.10:30b "
            "ambiguous=none abbreviated=none")

    def test_a_longer_name_around_a_payload_component_is_flagged(self):
        """Only runs of whole components are excused, not names that merely
        contain one."""
        self.assertEqual(
            confab_marker([self.row], "`widget-sync-7b` scored 99%.",
                          self.specs),
            "ANALYZE-CONFABULATION invented=widget-sync-7b "
            "ambiguous=none abbreviated=none")

    def test_identifier_spans_cut_only_at_component_boundaries(self):
        spans = mod.identifier_spans("argocd-image-updater-controller-9f69f")
        self.assertIn("argocd-image-updater", spans)
        self.assertIn("image-updater", spans)
        self.assertNotIn("argocd-imag", spans)
        self.assertFalse(any(":" in s for s in
                             mod.identifier_spans("qwen3.10:30b")))

    def test_metadata_and_scores_are_not_answers(self):
        """Only answer fields count; a row's other strings do not."""
        toks = mod.answer_tokens([_row("synth", notes="gizmo-9000")])
        self.assertNotIn("gizmo-9000", toks)


class SeparatorSpellingTest(unittest.TestCase):
    """Runs 44602633444 and 50943582684 failed analyze with
    `invented=multi-constraint`. The payload is `stress_multi_constraint`;
    the summary wrote part of its name the English way, with a hyphen.
    `-` and `_` are the same separator when a run identifier is quoted."""

    PAYLOAD = "stress_multi_constraint"

    def marker(self, analysis, rows=None):
        return confab_marker(rows or [_row(self.PAYLOAD)], analysis,
                             mod._payload_specs())

    def test_the_50943582684_report_shape_passes(self):
        self.assertEqual(self.marker(
            "`stress_constraint_extreme` (89%) outperforms `hard` (56%) and "
            "`multi-constraint` (53%)."), CLEAN)

    def test_any_separator_spelling_of_any_payload_name_passes(self):
        """The class, not the word: every payload, whole and in part."""
        names = list(mod._payload_specs())
        self.assertGreater(len(names), 30)
        for n in names:
            vocab = mod.payload_tokens([n])
            for form in {n.replace("_", "-"),
                         "-".join(n.split("_")[1:]) or n,
                         "-".join(n.split("_")[:2])}:
                with self.subTest(form=form):
                    self.assertEqual(mod.classify_named_models(
                        f"`{form}` scored 53%", [MODEL], environment=vocab),
                        ([], [], {}))

    def test_an_underscore_spelling_of_a_hyphenated_component_passes(self):
        self.assertEqual(mod.classify_named_models(
            "`widget_sync2` failed", [MODEL],
            environment={"widget-sync2"}), ([], [], {}))

    def test_the_50735105210_nickname_is_still_invented(self):
        """A real catch: `nemotron-lightning` is not the name of the model
        that ran, whatever the sweep's vocabulary holds."""
        known = [MODEL, "nemotron-3.5-lightning:30b-a3b-q4_K_M"]
        vocab = mod.payload_tokens(mod._payload_specs())
        invented, _, _ = mod.classify_named_models(
            "`nemotron-lightning` at 78.5 gen_tps invents DOIs", known,
            environment=vocab)
        self.assertEqual(invented, ["nemotron-lightning"])

    def test_a_respelled_part_of_a_real_model_name_is_still_graded(self):
        """Folding must reach the model-name rule too: `coder_next` in a
        payload cannot excuse the nickname `coder-next`."""
        for word in ("coder-next", "coder_next"):
            with self.subTest(word=word):
                invented, _, _ = mod.classify_named_models(
                    "`coder-next` won", ["qwen3-coder-next:latest"],
                    environment={word})
                self.assertEqual(invented, ["coder-next"])

    def test_no_real_model_name_is_excused_by_the_whole_vocabulary(self):
        """Folding widens the vocabulary; it must not reach model names."""
        vocab = mod.payload_tokens(mod._payload_specs())
        for name in ("claude-sonnet-4", "gpt-4o-mini", "gemini-pro",
                     "glm-4-flash", "jamba-1.5-large", "phi-4-mini",
                     "qwen3.10:30b", "Qwen3-Coder-30B-A3A-Instruct-GGUF:Q8_0"):
            with self.subTest(name=name):
                invented, _, _ = mod.classify_named_models(
                    f"`{name}` scored 98.5%", [MODEL], environment=vocab)
                self.assertEqual(invented, [name])


if __name__ == "__main__":
    unittest.main()
