# Network Cutover Post-Closeout Watch

[![Tests](https://github.com/iamsamrz/network-cutover-post-closeout-watch/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/iamsamrz/network-cutover-post-closeout-watch/actions/workflows/tests.yml)
[![Release](https://img.shields.io/github/v/release/iamsamrz/network-cutover-post-closeout-watch)](https://github.com/iamsamrz/network-cutover-post-closeout-watch/releases/latest)
[![MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

Review evidence collected after a network restore was approved for closeout. The CLI starts at the timestamp in a trusted [Restore Closeout Gate](https://github.com/iamsamrz/network-cutover-restore-closeout-gate) verdict. It verifies the exact evidence pack named in that verdict, then checks saved post-closeout packs offline with the [Restore Evidence Pack](https://github.com/iamsamrz/network-cutover-restore-evidence-pack) verifier.

| Two-site scenario | Verified decision |
| --- | --- |
| Both sites pass fresh checks through the five-minute watch | **Watch complete** |
| Site A's routing neighbor fails | **Reopen required**, naming the failed check |
| Site B's optics reading goes stale | **Follow-up required**, naming the stale check |
| The active baseline drifts | **Reopen required**, listing the modified report |

## Quick start

From this checkout with Python 3.9 or later, fetch the released dependencies and run the fictional replay:

```bash
tools=$(mktemp -d)
for project in restore-closeout-gate restore-evidence-pack restore-stability-gate restore-follow-up-tracker restore-reconciler restore-impact-analyzer check-evaluator; do
  git clone --depth 1 --branch v1.0.0 "https://github.com/iamsamrz/network-cutover-$project.git" "$tools/$project"
done
python3 examples/two_site.py \
  --closeout "$tools/restore-closeout-gate/closeout.py" \
  --verifier "$tools/restore-evidence-pack/evidence_pack.py" \
  --stability "$tools/restore-stability-gate/stability.py" \
  --tracker "$tools/restore-follow-up-tracker/tracker.py" \
  --reconciler "$tools/restore-reconciler/reconciler.py" \
  --analyzer "$tools/restore-impact-analyzer/analyzer.py" \
  --evaluator "$tools/check-evaluator/evaluator.py" --output demo
cat demo/reports/drift/ticket-update.md
```

For a single watch, run `python3 watch.py --help`. Provide a pinned verifier, the trusted closeout verdict, the closed evidence pack, and successive `--pack` values in evaluation order. The defaults require 300 seconds of watch evidence and allow at most 180 seconds between evaluations. Passing observations must be newer than the previous evaluation. Findings remain visible in the final decision even if a later snapshot passes. Supply saved packs from the same restore and preserve their provenance. This tool prepares a ticket update for an operator.

Valid decisions write `ticket-update.md` and `verdict.json` to a new directory. Exit 0 means the watch completed. Exit 1 means the watch is in progress or needs follow-up or reopening. Invalid inputs exit 2 with a JSON diagnostic.

CI runs unit tests on Python 3.9 and 3.14, rebuilds all four examples from pinned upstream releases, and uploads the Markdown and JSON. Run local unit tests with `python3 -m unittest discover -s tests -v`.

CI requires at least 95% combined line and branch coverage for the watch. To measure coverage locally with Python 3.14:

```bash
python -m pip install coverage==7.15.4
python -m coverage run --branch --source=watch -m unittest discover -s tests -v
python -m coverage report -m --precision=2
```

[Changelog](CHANGELOG.md)
