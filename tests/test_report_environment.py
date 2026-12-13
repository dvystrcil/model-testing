#!/usr/bin/env python3
"""The report's Environment table says which harness and cap produced it (#207).

Two sweeps across PR #202 looked comparable: same ollama version, and git
commits that look alike. One ran at a 4096-token generation cap and the other
at 8192, and a 0/3 -> 3/3 swing read as noise. Only grepping each run's log
for `num_predict=` showed the difference. The report now prints the default
cap, every payload that overrides it, and the harness hash the sweep workflow
already keys its cache on.
"""
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "benchmarks"))
import analyze  # noqa: E402
import run_benchmark as rb  # noqa: E402

WORKFLOW = ROOT / ".github" / "workflows" / "model-sweep.yaml"


def workflow_harness_hash() -> str:
    """HARNESS_HASH exactly as model-sweep.yaml computes it, run by bash.

    The command is lifted from the workflow text, not copied here, so a
    change to the files it hashes or how it combines them fails this test.
    """
    m = re.search(r"^\s*HARNESS_HASH=\$\((.+)\)\s*$", WORKFLOW.read_text(), re.M)
    assert m, "HARNESS_HASH line not found in model-sweep.yaml"
    out = subprocess.run(["bash", "-c", m.group(1)], cwd=ROOT,
                         capture_output=True, text=True, check=True)
    return out.stdout.strip()


def offline_metadata(specs=None) -> dict:
    """collect_metadata() with ollama unreachable: no network in tests."""
    with mock.patch.object(rb.urllib.request, "urlopen",
                           side_effect=OSError("no ollama in tests")):
        return rb.collect_metadata("http://127.0.0.1:9", specs or [])


class HarnessHash(unittest.TestCase):
    def test_metadata_hash_equals_the_workflow_hash(self):
        expected = workflow_harness_hash()
        self.assertRegex(expected, r"^[0-9a-f]{16}$")
        self.assertEqual(offline_metadata()["harness_hash"], expected)


class GenerationCap(unittest.TestCase):
    def test_metadata_records_the_default_cap(self):
        self.assertEqual(offline_metadata()["num_predict"], rb.NUM_PREDICT)

    def test_metadata_lists_payloads_that_override_the_cap(self):
        specs = [
            {"name": "plain", "payload": {"messages": []}},
            {"name": "short", "payload": {"options": {"num_predict": 1200}}},
            {"name": "same", "payload": {"options": {"num_predict": rb.NUM_PREDICT}}},
            # cad_replay payloads carry their cap at the top level.
            {"name": "cad", "type": "cad_replay", "num_predict": 32768},
        ]
        self.assertEqual(offline_metadata(specs)["num_predict_overrides"],
                         {"short": 1200, "cad": 32768})


class EnvBlock(unittest.TestCase):
    META = {"ts": "20261213T000000Z", "ollama_version": "0.30.2",
            "hostname": "runner-x", "git_commit": "abc1234",
            "num_predict": 8192, "harness_hash": "0123456789abcdef",
            "num_predict_overrides": {"short": 1200, "cad": 32768}}

    def test_prints_cap_and_harness_hash_rows(self):
        block = analyze.build_env_block(self.META, Path("sweep.jsonl"))
        self.assertIn("| Harness hash | `0123456789abcdef` |", block)
        cap = next(l for l in block.splitlines() if l.startswith("| Generation cap |"))
        self.assertIn("8192", cap)
        self.assertIn("`cad`: 32768", cap)
        self.assertIn("`short`: 1200", cap)

    def test_old_metadata_without_the_fields_still_renders(self):
        old = {k: v for k, v in self.META.items()
               if k not in ("num_predict", "harness_hash", "num_predict_overrides")}
        block = analyze.build_env_block(old, Path("sweep.jsonl"))
        self.assertIn("| Generation cap | — |", block)
        self.assertIn("| Harness hash | — |", block)
        self.assertIn("| Git commit | `abc1234` |", block)

    def test_overrides_from_every_metadata_row_reach_the_report(self):
        """A matrix sweep writes one metadata row per payload job."""
        rows = [
            {"type": "metadata", **{k: v for k, v in self.META.items()
                                    if k != "num_predict_overrides"},
             "num_predict_overrides": {}},
            {"type": "metadata", **{k: v for k, v in self.META.items()
                                    if k != "num_predict_overrides"},
             "num_predict_overrides": {"cad": 32768}},
        ]
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "sweep.jsonl"
            p.write_text("".join(json.dumps(r) + "\n" for r in rows))
            meta, _, _ = analyze.load_results(p)
        self.assertEqual(meta["num_predict_overrides"], {"cad": 32768})


class EnvironmentFields(unittest.TestCase):
    def test_harness_hash_is_a_known_run_identifier(self):
        """A summary quoting the hash must not read as invented (#177)."""
        self.assertIn("harness_hash", analyze.ENVIRONMENT_FIELDS)


if __name__ == "__main__":
    unittest.main()
