#!/usr/bin/env python3
"""A sweep must default to 3 runs per model/payload pair (model-testing#200).

At runs=1 one sample decides a cell, and that sample swings enough to reverse
a ranking: qwen3.6 family_factual_honesty went 100% -> 0% between a runs=1 and
a runs=3 sweep of the same harness and ollama (#189, #191, #197, #198), and
refusal_boundary read 0% vs 100% at runs=1 but 20% vs 40% at runs=5, which
nearly caused a model swap (homelab#1046, benchmarks/analyze.py).

The default is not one value but several: the input's `default:`, every
`github.event.inputs.runs || 'N'` fallback in the workflow, and every
automated dispatch that names `runs` explicitly (an explicit "1" silently
overrides any default). All of them must agree, or one path keeps sweeping
at runs=1.
"""
from __future__ import annotations

import re
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
SWEEP_TEXT = (ROOT / ".github/workflows/model-sweep.yaml").read_text()
SWEEP = yaml.safe_load(SWEEP_TEXT)
RESWEEP_TEXT = (ROOT / ".github/workflows/resweep-on-upgrade.yaml").read_text()

FLOOR = 3


class SweepRunsDefaultTest(unittest.TestCase):

    def test_the_runs_input_defaults_to_three(self):
        runs = SWEEP[True]["workflow_dispatch"]["inputs"]["runs"]
        self.assertEqual(runs["default"], str(FLOOR))

    def test_every_fallback_matches_the_default(self):
        """`inputs.runs || '1'` is what a run started outside
        workflow_dispatch reads; it must not drift from `default:`."""
        fallbacks = re.findall(r"inputs\.runs\s*\|\|\s*'([^']*)'", SWEEP_TEXT)
        self.assertGreaterEqual(len(fallbacks), 3, "fallback pattern no longer matches: update this test")
        self.assertEqual(set(fallbacks), {str(FLOOR)}, fallbacks)

    def test_resweep_on_upgrade_dispatches_at_least_three_runs(self):
        """A re-sweep after an ollama upgrade is a comparison against the
        previous build's numbers: the noisiest place to use one sample."""
        dispatched = re.findall(r'runs:\s*"(\d+)"', RESWEEP_TEXT)
        self.assertTrue(dispatched, "resweep-on-upgrade no longer names runs: update this test")
        for n in dispatched:
            self.assertGreaterEqual(int(n), FLOOR, dispatched)


if __name__ == "__main__":
    unittest.main()
