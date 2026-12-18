import contextlib
import hashlib
import io
import json
from pathlib import Path
from subprocess import CompletedProcess
import tempfile
import unittest
from unittest.mock import patch

import watch


def fixture(time="04:10:00", observed="04:09:30", status="pass"):
    row = {"check": "Site A routing neighbor", "status": status, "expected": "established",
           "observed": "idle" if status == "fail" else "established",
           "reason": "Matches expectation" if status == "pass" else "Check did not pass",
           "observed_at": f"2026-12-20T{observed}Z"}
    return {"status": "ready_to_file" if status == "pass" else "keep_open",
            "restored_at": "2026-12-20T04:00:00Z", "evaluated_at": f"2026-12-20T{time}Z",
            "approval_verdict_sha256": "a" * 64, "approved_baseline_sha256": "b" * 64,
            "checks": [row], "report_changes": []}


class WatchTests(unittest.TestCase):
    def setUp(self):
        self.closed = ("c" * 64, fixture())
        self.closeout = {**self.closed[1], "status": "ready_to_close", "stability": {"status": "stable"},
                         "stability_evaluated_at": self.closed[1]["evaluated_at"],
                         "latest_evaluated_at": self.closed[1]["evaluated_at"],
                         "evaluated_manifest_sha256": self.closed[0], "latest_manifest_sha256": self.closed[0]}

    def assess(self, *snapshots):
        return watch.assess(self.closeout, self.closed, [("d" * 64, row) for row in snapshots], 300, 180)

    def test_watching_until_complete_with_fresh_evidence(self):
        first = fixture("04:12:00", "04:11:30")
        final = fixture("04:15:00", "04:14:30")
        self.assertEqual(self.assess()["status"], "watching")
        self.assertEqual(self.assess(first)["status"], "watching")
        report = self.assess(first, final)
        self.assertEqual(report["status"], "watch_complete")
        self.assertEqual(report["findings"], [])

    def test_failed_check_requires_reopen_even_after_later_pass(self):
        failed = fixture("04:12:00", "04:11:30", "fail")
        report = self.assess(failed, fixture("04:15:00", "04:14:30"))
        self.assertEqual(report["status"], "reopen_required")
        self.assertEqual(report["findings"][0]["check"], "Site A routing neighbor")

    def test_pending_and_reused_observations_require_follow_up(self):
        for later, expected in ((fixture("04:12:00", "04:10:00"), "reused_observation"),
                                (fixture("04:12:00", "04:11:00", "pending"), "pending_check")):
            with self.subTest(kind=expected):
                report = self.assess(later)
                self.assertEqual(report["status"], "follow_up_required")
                self.assertEqual(report["findings"][0]["kind"], expected)

    def test_gap_never_counts_as_a_completed_watch(self):
        report = self.assess(fixture("04:15:00", "04:14:30"))
        self.assertEqual(report["status"], "follow_up_required")
        self.assertEqual(report["findings"][0]["kind"], "gap")

    def test_baseline_drift_lists_changes_and_requires_reopen(self):
        later = fixture("04:12:00", "04:11:30")
        later["report_changes"] = [{"change": "modified", "report": "summary.json"}]
        report = self.assess(later)
        self.assertEqual(report["status"], "reopen_required")
        self.assertIn("Modified: summary.json", watch.markdown(report))

    def test_rejects_mixed_or_out_of_order_evidence(self):
        with self.assertRaisesRegex(ValueError, "strictly after"):
            self.assess(fixture())
        later = fixture("04:12:00", "04:11:30")
        later["restored_at"] = "2026-12-20T04:00:01Z"
        with self.assertRaisesRegex(ValueError, "different restore"):
            self.assess(later)
        self.closeout["latest_manifest_sha256"] = "e" * 64
        with self.assertRaisesRegex(ValueError, "does not match"):
            self.assess()

    def test_cli_verifies_inputs_and_exports_exact_verdict(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            closed, first, final = (root / name for name in ("closed", "first", "final"))
            for folder in (closed, first, final):
                folder.mkdir()
                (folder / "SHA256SUMS").write_bytes(b"fixture manifest\n")
            digest = hashlib.sha256(b"fixture manifest\n").hexdigest()
            approval = root / "closeout.json"
            approval.write_text(json.dumps({**self.closeout, "latest_manifest_sha256": digest,
                                            "evaluated_manifest_sha256": digest}), encoding="utf-8")
            snapshots = [fixture(), fixture("04:12:00", "04:11:30"), fixture("04:15:00", "04:14:30")]
            results = [CompletedProcess([], 0, json.dumps(row), "") for row in snapshots]
            output = root / "result"
            args = ["--verifier", str(root / "verifier.py"), "--closeout", str(approval),
                    "--closed-pack", str(closed), "--pack", str(first), "--pack", str(final), "--output", str(output)]
            with patch.object(watch.subprocess, "run", side_effect=results) as verifier:
                with contextlib.redirect_stdout(io.StringIO()) as stdout:
                    self.assertEqual(watch.main(args), 0)
                self.assertEqual(verifier.call_count, 3)
                for call, folder in zip(verifier.call_args_list, (closed, first, final)):
                    self.assertEqual(call.args[0][-4:], ["--pack", str(folder), "--manifest-sha256", digest])
            self.assertEqual(json.loads(stdout.getvalue()), json.loads((output / "verdict.json").read_bytes()))
            self.assertIn("No findings.", (output / "ticket-update.md").read_text())
            with contextlib.redirect_stdout(io.StringIO()) as stdout:
                self.assertEqual(watch.main(args), 2)
            self.assertIn("output must be new", json.loads(stdout.getvalue())["error"])

    def test_rejects_verifier_failure_and_conflicting_exit_status(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "SHA256SUMS").write_text("fixture", encoding="utf-8")
            for code, reported, reason in [
                (2, "invalid_evidence", "offline evidence verification failed"),
                (0, "keep_open", "inconsistent verifier verdict"),
            ]:
                with self.subTest(reason=reason), patch.object(
                    watch.subprocess, "run",
                    return_value=CompletedProcess([], code, json.dumps({"status": reported}), ""),
                ):
                    with self.assertRaisesRegex(ValueError, reason):
                        watch.read_pack(root / "verifier.py", root)

    def test_rejects_ambiguous_timestamps_duplicate_keys_and_policy(self):
        for value in (None, "2026-12-20T04:12:00"):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "UTC offset"):
                watch.timestamp(value)
        with self.assertRaisesRegex(ValueError, "duplicate JSON key"):
            json.loads('{"status":"watch_complete","status":"watching"}', object_pairs_hook=watch.unique_keys)
        for duration, gap in ((0, 180), (300, 0)):
            with self.subTest(duration=duration, gap=gap), self.assertRaisesRegex(ValueError, "must be positive"):
                watch.assess(self.closeout, self.closed, [], duration, gap)

    def test_rejects_different_expectations_and_inconsistent_passing_observation(self):
        later = fixture("04:12:00", "04:11:30")
        later["checks"][0]["expected"] = "idle"
        with self.assertRaisesRegex(ValueError, "different site checks"):
            self.assess(later)
        later["checks"][0]["expected"] = "established"
        later["checks"][0]["observed"] = "idle"
        with self.assertRaisesRegex(ValueError, "passing check contradicts"):
            self.assess(later)

    def test_failed_json_write_removes_partial_output(self):
        report = self.assess()
        write_text = Path.write_text

        def fail_json(path, data, **kwargs):
            if path.name == "verdict.json":
                raise OSError("simulated write failure")
            return write_text(path, data, **kwargs)

        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "out"
            with patch.object(Path, "write_text", fail_json):
                with self.assertRaisesRegex(OSError, "simulated write failure"):
                    watch.write_reports(output, report)
            self.assertFalse(output.exists())
