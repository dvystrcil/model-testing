"""A sweep must not leave the models it pulled on max-01's disk.

2026-12-21: one full sweep plus the week's candidate pre-flights left ~230 GB
of models on max-01's root filesystem in a day. That disk is shared with
Longhorn, so the Longhorn storage forecast fired and escalated. Nothing ever
removed them: pre-flight deletes only a REJECT (test_reject_cleanup.py), and
the sweep pulled on demand and kept everything.

The rule: when a sweep ends, remove every model it TESTED that it, or a
candidate pre-flight, put on disk. Never remove a model that was already on
disk for some other reason, and never one marked `keep: true` in models.yaml.
A model the sweep did not test is never touched, whatever its origin.
"""
from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(spec)
    sys.modules[name] = m
    spec.loader.exec_module(m)
    return m


sc = _load("sweep_cleanup", ROOT / "bin" / "sweep-cleanup.py")
cand = _load("candidates", ROOT / "benchmarks" / "candidates.py")

CAND = "hf.co/org/new-model-GGUF:Q8_0"
BASE = "qwen3.6:27B"
INCUMBENT = "qwen3.6:35b"


class TestModelsToRemove(unittest.TestCase):
    def remove(self, tested, before, ledger=None, keep=()):
        return sc.models_to_remove(tested, before, ledger or {}, set(keep))

    def test_a_model_this_sweep_pulled_is_removed(self):
        self.assertEqual(self.remove([BASE, INCUMBENT], before=[INCUMBENT]),
                         [BASE])

    def test_a_model_already_on_disk_is_kept(self):
        self.assertEqual(self.remove([INCUMBENT], before=[INCUMBENT]), [])

    def test_a_candidate_preflight_pulled_is_removed_even_though_it_was_there_first(self):
        # Discovery pulls and pre-flights the candidate, THEN the sweep is
        # dispatched, so the sweep sees it as already present.
        ledger = {CAND: {"verdict": "OK", "reason": "done_reason=stop",
                         "preexisting": False}}
        self.assertEqual(self.remove([CAND], before=[CAND], ledger=ledger),
                         [CAND])

    def test_a_ledger_entry_from_before_preexisting_was_recorded_counts_as_preflight_pulled(self):
        # Candidates are by construction models the roster did not know.
        ledger = {CAND: {"verdict": "OK", "reason": "done_reason=stop"}}
        self.assertEqual(self.remove([CAND], before=[CAND], ledger=ledger),
                         [CAND])

    def test_a_candidate_that_was_on_disk_before_its_preflight_is_kept(self):
        ledger = {CAND: {"verdict": "OK", "reason": "x", "preexisting": True}}
        self.assertEqual(self.remove([CAND], before=[CAND], ledger=ledger), [])

    def test_keep_wins_over_everything(self):
        ledger = {CAND: {"verdict": "OK", "reason": "x"}}
        self.assertEqual(
            self.remove([CAND, BASE], before=[], ledger=ledger,
                        keep=[CAND, BASE]), [])

    def test_a_model_the_sweep_did_not_test_is_never_touched(self):
        ledger = {CAND: {"verdict": "OK", "reason": "x"}}
        self.assertEqual(self.remove([INCUMBENT], before=[INCUMBENT],
                                     ledger=ledger), [])

    def test_untagged_names_compare_as_latest(self):
        # ollama lists `qwen3-coder-next` as `qwen3-coder-next:latest`.
        self.assertEqual(self.remove(["qwen3-coder-next"],
                                     before=["qwen3-coder-next:latest"]), [])
        self.assertEqual(self.remove(["m:latest"], before=[], keep=["m"]), [])

    def test_unknown_before_snapshot_removes_nothing(self):
        # The setup job could not list ollama. "Not in before" would then be
        # true of everything, so it means "keep it", like pre-flight's None.
        ledger = {CAND: {"verdict": "OK", "reason": "x"}}
        self.assertEqual(self.remove([BASE, CAND], before=None, ledger=ledger),
                         [])


class TestKeepFromRoster(unittest.TestCase):
    def test_keep_true_entries_are_read_from_models_yaml(self):
        text = ("models:\n"
                "  - name: a:1\n"
                "    keep: true\n"
                "  - name: b:2\n"
                "  - name: c\n"
                "    keep: false\n")
        self.assertEqual(sc.keep_models(text), {"a:1"})

    def test_the_real_roster_keeps_the_incumbents(self):
        # The models production chats run on. A sweep that pulled one back
        # after it went missing must not take it away again.
        keep = sc.keep_models((ROOT / "models.yaml").read_text())
        for m in ("qwen3.6:35b", "qwen4:35b-a3b", "qwen3-coder-next:latest"):
            self.assertIn(m, keep)


class TestLedgerRecordsPreexisting(unittest.TestCase):
    def test_preexisting_is_written_to_the_ledger(self):
        out = cand.updated_ledger({}, [({"model": CAND, "notes": ["ok"],
                                         "preexisting": False}, "OK")])
        self.assertIs(out[CAND]["preexisting"], False)

    def test_unknown_preexisting_is_written_as_true(self):
        # None means the listing failed. Unknown means keep it, so the
        # ledger must not later read as "pre-flight pulled this".
        out = cand.updated_ledger({}, [({"model": CAND, "notes": ["ok"],
                                         "preexisting": None}, "OK")])
        self.assertIs(out[CAND]["preexisting"], True)


class TestWorkflowWiring(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.wf = yaml.safe_load(
            (ROOT / ".github/workflows/model-sweep.yaml").read_text())

    def steps(self, job):
        return self.wf["jobs"][job]["steps"]

    def test_setup_snapshots_the_models_on_disk_before_any_pull(self):
        names = [s.get("id") for s in self.steps("setup")]
        self.assertIn("models-before", names)
        self.assertIn("models_before", self.wf["jobs"]["setup"]["outputs"])

    def test_analyze_ends_with_the_cleanup(self):
        last = self.steps("analyze")[-1]
        self.assertIn("sweep-cleanup.py", last["run"])
        # After a failed analysis too: the disk fills either way.
        self.assertIn("always()", last["if"])
        # A re-analysis ran no sweep; what is on disk now is not its doing.
        self.assertIn("reanalyze_run_id", last["if"])
        self.assertIn("needs.setup.outputs.models_before",
                      str(last.get("env", {})))


if __name__ == "__main__":
    unittest.main()
