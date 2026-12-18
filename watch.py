"""Review saved evidence collected after a network cutover closeout decision."""

import argparse
from datetime import datetime, timedelta, timezone
import hashlib
from html import escape
import json
from pathlib import Path
import shutil
import subprocess
import sys


def timestamp(value):
    if not isinstance(value, str):
        raise ValueError("timestamps require a UTC offset")
    parsed = datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
    if parsed.utcoffset() is None:
        raise ValueError("timestamps require a UTC offset")
    return parsed.astimezone(timezone.utc)


def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def read_pack(verifier, folder):
    digest = hashlib.sha256((folder / "SHA256SUMS").read_bytes()).hexdigest()
    result = subprocess.run([sys.executable, "-I", str(verifier.resolve()), "verify", "--pack",
                             str(folder), "--manifest-sha256", digest],
                            text=True, capture_output=True, timeout=90, check=False)
    if result.returncode not in (0, 1):
        raise ValueError(f"{folder}: offline evidence verification failed: {(result.stdout or result.stderr).strip()}")
    verdict = json.loads(result.stdout, object_pairs_hook=unique_keys)
    if verdict["status"] != ("ready_to_file" if result.returncode == 0 else "keep_open"):
        raise ValueError(f"{folder}: inconsistent verifier verdict")
    return digest, verdict


def identity(report):
    return (report["approval_verdict_sha256"], report["approved_baseline_sha256"],
            timestamp(report["restored_at"]))


def assess(closeout, closed, samples, duration, maximum_gap):
    if duration <= 0 or maximum_gap <= 0:
        raise ValueError("watch duration and maximum gap must be positive")
    closed_digest, baseline = closed
    start = timestamp(closeout["latest_evaluated_at"])
    baseline_identity = identity(baseline)
    if (closeout["status"] != "ready_to_close" or closeout["stability"]["status"] != "stable"
            or closeout["evaluated_manifest_sha256"] != closed_digest
            or closeout["latest_manifest_sha256"] != closed_digest
            or baseline["status"] != "ready_to_file" or identity(closeout) != baseline_identity
            or timestamp(closeout["stability_evaluated_at"]) != start
            or timestamp(baseline["evaluated_at"]) != start):
        raise ValueError("closeout verdict does not match the verified closed evidence pack")
    initial_checks = {row["check"]: row["expected"] for row in baseline["checks"]}
    previous = start
    deadline = start + timedelta(seconds=duration)
    findings, snapshots = [], []
    for digest, sample in samples:
        if identity(sample) != baseline_identity:
            raise ValueError("watch pack belongs to a different restore")
        evaluated = timestamp(sample["evaluated_at"])
        if evaluated <= previous:
            raise ValueError("watch evaluations must be strictly after closeout and in increasing order")
        latest_checks = {row["check"]: row["expected"] for row in sample["checks"]}
        if (latest_checks.keys() != initial_checks.keys() or any(
                type(value) is not type(initial_checks[name]) or value != initial_checks[name]
                for name, value in latest_checks.items())):
            raise ValueError("watch pack uses different site checks or expected values")
        at = evaluated.isoformat()
        gap = (evaluated - previous).total_seconds()
        if gap > maximum_gap:
            findings.append({"at": at, "kind": "gap", "reason": f"Evidence gap of {gap:g} seconds exceeds {maximum_gap} seconds."})
        if sample["report_changes"]:
            findings.append({"at": at, "kind": "baseline_drift", "reason": "Active baseline differs from the approved restore.",
                             "report_changes": sample["report_changes"]})
        for check in sample["checks"]:
            if check["status"] != "pass":
                findings.append({"at": at, "kind": "failed_check" if check["status"] == "fail" else "pending_check",
                                 "check": check["check"], "reason": check["reason"]})
            else:
                observed = timestamp(check["observed_at"])
                if (observed > evaluated or type(check["observed"]) is not type(check["expected"])
                        or check["observed"] != check["expected"]):
                    raise ValueError(f"{check['check']}: passing check contradicts its observation")
                if observed <= previous:
                    findings.append({"at": at, "kind": "reused_observation", "check": check["check"],
                                     "reason": "No passing observation newer than the previous evaluation."})
        snapshots.append({"evaluated_at": at, "manifest_sha256": digest})
        previous = evaluated

    kinds = {item["kind"] for item in findings}
    if kinds & {"baseline_drift", "failed_check"}:
        status, reason = "reopen_required", "A site check failed or the active baseline drifted."
    elif findings:
        status, reason = "follow_up_required", "Site checks or gaps in the evidence require follow-up."
    elif previous < deadline:
        status, reason = "watching", "Healthy evidence has yet to cover the full watch period."
    else:
        status, reason = "watch_complete", "Fresh passing checks cover the watch period and the baseline matches."
    return {"status": status, "reason": reason, "closed_manifest_sha256": closed_digest,
            "approval_verdict_sha256": baseline_identity[0], "approved_baseline_sha256": baseline_identity[1],
            "watch_started_at": start.isoformat(), "watch_due_at": deadline.isoformat(),
            "latest_evaluated_at": previous.isoformat(), "maximum_gap_seconds": maximum_gap,
            "snapshots": snapshots, "findings": findings}


def markdown(report):
    def safe(value):
        return "".join("\\" + char if char in "\\`*_{}[]|~" else char
                       for char in escape(" ".join(value.split()), quote=False))

    lines = ["# Network cutover post-closeout watch", "",
             f"**{report['status'].replace('_', ' ').upper()}**", "", report["reason"], "",
             f"- Closeout evidence SHA-256: `{report['closed_manifest_sha256']}`",
             f"- Watch started: {report['watch_started_at']}", f"- Watch due: {report['watch_due_at']}",
             f"- Last evaluation: {report['latest_evaluated_at']}",
             f"- Watch snapshots: {len(report['snapshots'])}", "", "## Findings", ""]
    if not report["findings"]:
        lines.append("No findings.")
    for item in report["findings"]:
        subject = item.get("check", item["kind"].replace("_", " ").capitalize())
        lines.append(f"- {item['at']} · **{safe(subject)}**. {safe(item['reason'])}")
        lines.extend(f"  - {safe(row['change'].title())}: {safe(row['report'])}"
                     for row in item.get("report_changes", []))
    return "\n".join(lines) + "\n"


def write_reports(output, report):
    output.mkdir()
    try:
        (output / "ticket-update.md").write_text(markdown(report), encoding="utf-8")
        (output / "verdict.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    except OSError:
        shutil.rmtree(output)
        raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("verifier", "closeout", "closed-pack", "output"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    parser.add_argument("--pack", type=Path, action="append", default=[], help="repeat in evaluation order")
    parser.add_argument("--watch-seconds", type=int, default=300)
    parser.add_argument("--maximum-gap-seconds", type=int, default=180)
    args = parser.parse_args(argv)
    try:
        output = args.output.resolve()
        if output.exists() or any(output.is_relative_to(path.resolve()) for path in [args.closed_pack, *args.pack]):
            raise ValueError("output must be new and outside the evidence packs")
        closeout = json.loads(args.closeout.read_bytes(), object_pairs_hook=unique_keys)
        closed = read_pack(args.verifier, args.closed_pack)
        samples = [read_pack(args.verifier, pack) for pack in args.pack]
        report = assess(closeout, closed, samples, args.watch_seconds, args.maximum_gap_seconds)
        write_reports(output, report)
    except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError, subprocess.TimeoutExpired) as exc:
        print(json.dumps({"status": "invalid_evidence", "error": str(exc)}, indent=2))
        return 2
    print(json.dumps(report, indent=2))
    return int(report["status"] != "watch_complete")


if __name__ == "__main__":
    raise SystemExit(main())
