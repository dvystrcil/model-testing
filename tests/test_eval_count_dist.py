#!/usr/bin/env python3
"""Tests for bin/eval-count-dist.py (model-testing#199).

The tool re-derives the generation cap from real sweeps, the way #99 did by
hand. Its one subtle job is censoring: a run that stopped at the cap
(done_reason=length) only says "at least the cap", so a percentile that
lands on a censored run must be reported as such, not as a measured value.
"""
import importlib.util
import json
import sys
import unittest
from pathlib import Path

BIN = Path(__file__).resolve().parent.parent / "bin"
_s = importlib.util.spec_from_file_location("ecd", BIN / "eval-count-dist.py")
ecd = importlib.util.module_from_spec(_s)
sys.modules["ecd"] = ecd
_s.loader.exec_module(ecd)


def prompt(rows):
    """The shape analyze.py writes to prompt-local.txt."""
    return "# report\n\n## Full data\n```json\n" + json.dumps(
        {"standard": rows, "agentic": []}, indent=2) + "\n```\n\ntrailer\n"


def row(payload, model, *runs):
    return {"payload": payload, "model": model,
            "per_run": [{"eval_count": ec, "done_reason": dr} for ec, dr in runs]}


class ParseTest(unittest.TestCase):
    def test_reads_every_run_from_the_full_data_block(self):
        text = prompt([row("a", "m1", (100, "stop"), (4096, "length")),
                       row("b", "m1", (50, "stop"))])
        self.assertEqual(ecd.runs_from_prompt(text), [
            ("a", "m1", 100, "stop"), ("a", "m1", 4096, "length"),
            ("b", "m1", 50, "stop")])

    def test_a_run_without_eval_count_is_skipped(self):
        """A timed-out run carries no eval_count; it is not a 0-token run."""
        text = prompt([{"payload": "a", "model": "m",
                        "per_run": [{"done_reason": None}, {"eval_count": 7, "done_reason": "stop"}]}])
        self.assertEqual(ecd.runs_from_prompt(text), [("a", "m", 7, "stop")])

    def test_no_full_data_block_is_an_error_not_zero_runs(self):
        with self.assertRaises(ValueError):
            ecd.runs_from_prompt("# report with no data\n")


class SummaryTest(unittest.TestCase):
    def test_truncation_rate_counts_done_reason_length(self):
        runs = [("a", "m", 10, "stop")] * 8 + [("a", "m", 4096, "length")] * 2
        s = ecd.summarize(runs)
        self.assertEqual((s["runs"], s["truncated"]), (10, 2))
        self.assertAlmostEqual(s["truncated_rate"], 0.2)

    def test_a_percentile_on_a_censored_run_is_marked_as_a_lower_bound(self):
        runs = [("a", "m", n, "stop") for n in range(1, 91)] + \
               [("a", "m", 4096, "length")] * 10
        s = ecd.summarize(runs)
        self.assertEqual(s["percentiles"]["p50"], "51")
        self.assertEqual(s["percentiles"]["p95"], ">=4096")

    def test_per_payload_rows_are_worst_first(self):
        runs = [("calm", "m", 100, "stop"), ("long", "m", 4096, "length"),
                ("long", "m", 3000, "stop")]
        rows = ecd.per_payload(runs)
        self.assertEqual([r["payload"] for r in rows], ["long", "calm"])
        self.assertEqual(rows[0]["truncated"], 1)
        self.assertEqual(rows[0]["max_stop"], 3000)


if __name__ == "__main__":
    unittest.main()
