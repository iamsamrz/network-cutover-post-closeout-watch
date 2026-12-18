import unittest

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
