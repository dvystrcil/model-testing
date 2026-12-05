#!/usr/bin/env python3
"""Pure-function tests for bin/resweep-on-upgrade.py.

No network. Release records are the shape GitHub's
GET /repos/ollama/ollama/releases returns (tag_name, body, draft,
prerelease); the v0.40.21 body line is quoted from the real release.
"""
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

BIN = Path(__file__).resolve().parent.parent / "bin"
SCRIPT = BIN / "resweep-on-upgrade.py"
_s = importlib.util.spec_from_file_location("rou", SCRIPT)
rou = importlib.util.module_from_spec(_s)
sys.modules["rou"] = rou
_s.loader.exec_module(rou)


def rel(tag, body="", draft=False, prerelease=False):
    return {"tag_name": tag, "body": body, "draft": draft, "prerelease": prerelease}


QWEN4_BODY = "## Qwen4-35B-A3B \n\nAlibaba's new Qwen4-35B-A3B is now available."
WATCH = [{"model": "qwen4:35b-a3b", "match": r"qwen[ -]?4"}]


class ParseVersion(unittest.TestCase):
    def test_plain_and_v_prefixed(self):
        self.assertEqual(rou.parse_version("0.40.21"), (0, 40, 21))
        self.assertEqual(rou.parse_version("v0.40.21"), (0, 40, 21))

    def test_rc_and_junk_are_none(self):
        self.assertIsNone(rou.parse_version("v0.40.21-rc0"))
        self.assertIsNone(rou.parse_version("nightly"))


class ReleasesBetween(unittest.TestCase):
    RELS = [rel("v0.40.23"), rel("v0.40.22-rc1"), rel("v0.40.22"),
            rel("v0.40.21"), rel("v0.40.20"), rel("v0.40.24", draft=True),
            rel("v0.40.22", prerelease=True)]

    def test_half_open_range_excludes_last_includes_current(self):
        tags = [r["tag_name"] for r in rou.releases_between(self.RELS, "0.40.21", "0.40.23")]
        self.assertEqual(sorted(tags), ["v0.40.22", "v0.40.23"])

    def test_same_version_is_empty(self):
        self.assertEqual(rou.releases_between(self.RELS, "0.40.21", "0.40.21"), [])

    def test_downgrade_is_empty(self):
        self.assertEqual(rou.releases_between(self.RELS, "0.40.23", "0.40.21"), [])


class ModelsToSweep(unittest.TestCase):
    def test_match_in_body_is_case_insensitive(self):
        hits = rou.models_to_sweep(WATCH, [rel("v0.40.22", "Fixed qwen4 tool calling")])
        self.assertEqual([h["model"] for h in hits], ["qwen4:35b-a3b"])
        self.assertEqual(hits[0]["releases"], ["v0.40.22"])

    def test_real_release_body_matches(self):
        hits = rou.models_to_sweep(WATCH, [rel("v0.40.21", QWEN4_BODY)])
        self.assertEqual([h["model"] for h in hits], ["qwen4:35b-a3b"])

    def test_other_model_does_not_match(self):
        # qwen3.4 / qwen40 must not trip a qwen4 watch.
        self.assertEqual(rou.models_to_sweep(WATCH, [rel("v0.40.22", "qwen3.4 and qwen40 fixes")]), [])

    def test_no_releases_no_sweep(self):
        self.assertEqual(rou.models_to_sweep(WATCH, []), [])


class Decide(unittest.TestCase):
    RELS = [rel("v0.40.22", "Improved qwen4 thinking parser"), rel("v0.40.21", QWEN4_BODY)]

    def test_first_run_records_baseline_without_sweeping(self):
        d = rou.decide(WATCH, self.RELS, last=None, current="0.40.22")
        self.assertEqual(d["sweeps"], [])
        self.assertEqual(d["record"], "0.40.22")

    def test_upgrade_with_matching_notes_sweeps(self):
        d = rou.decide(WATCH, self.RELS, last="0.40.21", current="0.40.22")
        self.assertEqual([s["model"] for s in d["sweeps"]], ["qwen4:35b-a3b"])
        self.assertEqual(d["record"], "0.40.22")

    def test_upgrade_without_matching_notes_records_only(self):
        d = rou.decide(WATCH, [rel("v0.40.22", "llama.cpp bump")], last="0.40.21", current="0.40.22")
        self.assertEqual(d["sweeps"], [])
        self.assertEqual(d["record"], "0.40.22")

    def test_unchanged_does_nothing(self):
        d = rou.decide(WATCH, self.RELS, last="0.40.22", current="0.40.22")
        self.assertEqual(d["sweeps"], [])
        self.assertIsNone(d["record"])


class Cli(unittest.TestCase):
    def run_cli(self, last, current, releases):
        with tempfile.TemporaryDirectory() as t:
            rp, wp = Path(t) / "r.json", Path(t) / "w.yaml"
            rp.write_text(json.dumps(releases))
            wp.write_text("watch:\n  - model: qwen4:35b-a3b\n    match: 'qwen[ -]?4'\n")
            args = [sys.executable, str(SCRIPT), "--releases", str(rp), "--watch", str(wp),
                    "--current", current] + (["--last", last] if last else [])
            return subprocess.run(args, capture_output=True, text=True)

    def test_prints_sweep_lines_and_completion_marker(self):
        p = self.run_cli("0.40.21", "0.40.22", [rel("v0.40.22", "qwen4 fix")])
        self.assertEqual(p.returncode, 0, p.stderr)
        lines = p.stdout.splitlines()
        self.assertIn("SWEEP qwen4:35b-a3b", lines)
        self.assertIn("RECORD 0.40.22", lines)
        self.assertTrue(lines[-1].startswith("RESWEEP-CHECK-COMPLETE"))

    def test_unparseable_current_version_fails(self):
        p = self.run_cli("0.40.21", "garbage", [])
        self.assertNotEqual(p.returncode, 0)
        self.assertNotIn("RESWEEP-CHECK-COMPLETE", p.stdout)

    def test_shipped_watch_file_is_valid(self):
        watch = rou.load_watch(BIN.parent / "benchmarks" / "resweep-watch.yaml")
        self.assertTrue(watch)
        for w in watch:
            self.assertTrue(w["model"] and w["match"])


if __name__ == "__main__":
    unittest.main()
