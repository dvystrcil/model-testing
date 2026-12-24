#!/usr/bin/env python3
"""Pure-function tests for bin/rolling-issue.py.

The decision table is the whole point: a lane that only ever opens issues
turns detection into noise, so a healthy result must close what is open.
"""
import importlib.util
import io
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

BIN = Path(__file__).resolve().parent.parent / "bin"
_s = importlib.util.spec_from_file_location("ri", BIN / "rolling-issue.py")
ri = importlib.util.module_from_spec(_s)
sys.modules["ri"] = ri
_s.loader.exec_module(ri)


class DecideTest(unittest.TestCase):
    def test_breach_with_nothing_open_creates(self):
        self.assertEqual(ri.decide([], breached=True), ("create", None))

    def test_breach_with_issue_open_updates_it(self):
        self.assertEqual(ri.decide([7], breached=True), ("update", 7))

    def test_healthy_closes_the_open_issue(self):
        self.assertEqual(ri.decide([7], breached=False), ("close", 7))

    def test_healthy_with_nothing_open_does_nothing(self):
        self.assertEqual(ri.decide([], breached=False), ("none", None))

    def test_several_open_acts_on_the_oldest(self):
        self.assertEqual(ri.decide([12, 7, 9], breached=True), ("update", 7))


class CommentFileTest(unittest.TestCase):
    """--comment-file: the lane collects reports, one comment each. An update
    that replaced the body would lose the previous report."""

    def run_main(self, open_issues, fail_on=None):
        calls = []

        def fake(method, path, token, body=None):
            calls.append((method, path, body))
            if fail_on and fail_on in path and method == "POST":
                raise OSError("api down")
            if method == "GET" and "/issues?" in path:
                return open_issues
            if path.endswith("/issues"):
                return {"number": 9}
            if path.endswith("/comments"):
                return {"html_url": "https://github.com/o/r/issues/x#issuecomment-1"}
            return {}

        d = Path(tempfile.mkdtemp())
        (d / "body").write_text("STANDING")
        (d / "comment").write_text("REPORT")
        old_call, old_argv, old_env = ri._call, sys.argv, dict(ri.os.environ)
        ri._call = fake
        ri.os.environ["GH_TOKEN"] = "t"
        sys.argv = ["x", "--repo", "o/r", "--lane", "sweep-reports", "--title", "T", "--breached", "yes",
                    "--body-file", str(d / "body"), "--comment-file", str(d / "comment")]
        out = io.StringIO()
        try:
            with redirect_stdout(out):
                ri.main()
        finally:
            ri._call, sys.argv = old_call, old_argv
            ri.os.environ.clear()
            ri.os.environ.update(old_env)
        return [c for c in calls if c[0] != "GET"], out.getvalue()

    def test_an_open_issue_gets_a_comment_and_keeps_its_body(self):
        writes, out = self.run_main([{"number": 7}])
        self.assertEqual(writes, [("POST", "/repos/o/r/issues/7/comments", {"body": "REPORT"})])
        self.assertIn("https://github.com/o/r/issues/x#issuecomment-1", out)

    def test_with_none_open_it_creates_the_issue_then_comments(self):
        writes, _ = self.run_main([])
        self.assertEqual([w[1] for w in writes], ["/repos/o/r/issues", "/repos/o/r/issues/9/comments"])
        self.assertIn("STANDING", writes[0][2]["body"])
        self.assertEqual(writes[1][2], {"body": "REPORT"})

    def test_a_failed_comment_is_an_error_not_a_silent_loss(self):
        with self.assertRaises(OSError):
            self.run_main([{"number": 7}], fail_on="/comments")


if __name__ == "__main__":
    unittest.main()
