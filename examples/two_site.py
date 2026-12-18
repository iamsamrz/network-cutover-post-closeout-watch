"""Rebuild the fictional closeout and verify four post-closeout decisions."""

import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys

WATCH = Path(__file__).resolve().parents[1] / "watch.py"


def run(script, *args, code=0):
    result = subprocess.run([sys.executable, str(script), *map(str, args)], text=True,
                            capture_output=True, check=False)
    if result.returncode != code:
        raise RuntimeError(f"{script.name}: expected {code}, got {result.returncode}\n{result.stdout}\n{result.stderr}")
    return result.stdout


def replay(args):
    root = args.output
    root.mkdir()
    demo = root / "closeout"
    run(args.closeout.parent / "examples/two_site.py",
        "--verifier", args.verifier, "--stability", args.stability, "--tracker", args.tracker,
        "--reconciler", args.reconciler, "--analyzer", args.analyzer,
        "--evaluator", args.evaluator, "--output", demo)
    closed = demo / "history/healthy-end"
    reference = args.analyzer.parent / "examples/label-only/restore/restored-baseline"
    drift = root / "changed-baseline"
    shutil.copytree(reference, drift)
    (drift / "summary.json").write_text('{"report_title":"Unexpected post-closeout revision"}\n', encoding="utf-8")

    def pack(name, minute, active, code):
        observations = root / f"{name}-observations.json"
        observations.write_text(json.dumps({
            "site_a_bgp": {"value": "established", "observed_at": f"2026-12-20T04:{minute - 1:02d}:45Z"},
            "site_b_optics": {"value": "up", "observed_at": f"2026-12-20T04:{minute - 1:02d}:50Z"},
        }), encoding="utf-8")
        decision = root / f"{name}-reconciliation"
        run(args.reconciler, "--approval", closed / "approval.json", "--expected", reference, "--active", active,
            "--observations", observations, "--rules", args.reconciler.parent / "examples/rules.json",
            "--evaluator", args.evaluator, "--restored-at", "2026-12-20T04:00:00Z",
            "--at", f"2026-12-20T04:{minute:02d}:00Z", "--output", decision, code=code)
        output = root / f"{name}-pack"
        run(args.verifier, "build", "--approval", closed / "approval.json", "--reconciliation",
            decision / "verdict.json", "--output", output, code=code)
        return output

    healthy = [demo / "newer-pack", pack("healthy-14", 14, reference, 0), pack("healthy-15", 15, reference, 0)]
    drift_pack = pack("drift", 12, drift, 1)
    reports = root / "reports"
    reports.mkdir()
    for case, packs, status, kind in (
        ("healthy", healthy, "watch_complete", None),
        ("failed", [demo / "failed-pack"], "reopen_required", "failed_check"),
        ("stale", [demo / "stale-pack"], "follow_up_required", "pending_check"),
        ("drift", [drift_pack], "reopen_required", "baseline_drift"),
    ):
        output = reports / case
        verdict = json.loads(run(WATCH, "--verifier", args.verifier, "--closeout", demo / "reports/exact/verdict.json",
                                 "--closed-pack", closed, "--output", output,
                                 *[arg for path in packs for arg in ("--pack", path)],
                                 code=int(status != "watch_complete")))
        assert verdict["status"] == status, case
        assert verdict == json.loads((output / "verdict.json").read_bytes()), case
        assert [row["kind"] for row in verdict["findings"]] == ([kind] if kind else []), case
        brief = (output / "ticket-update.md").read_text(encoding="utf-8")
        assert status.replace("_", " ").upper() in brief, case
        if case == "failed":
            assert verdict["findings"][0]["check"] == "Site A routing neighbor" and "Site A routing neighbor" in brief
        elif case == "stale":
            assert verdict["findings"][0]["check"] == "Site B optics" and "Observation is stale" in brief
        elif case == "drift":
            assert [(row["report"], row["change"]) for row in verdict["findings"][0]["report_changes"]] == [
                ("summary.json", "modified")]
            assert "Modified: summary.json" in brief
        else:
            assert verdict["latest_evaluated_at"] == verdict["watch_due_at"]
        print(f"{case}: {status}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("closeout", "verifier", "stability", "tracker", "reconciler", "analyzer", "evaluator", "output"):
        parser.add_argument(f"--{name}", required=True, type=Path)
    replay(parser.parse_args())
