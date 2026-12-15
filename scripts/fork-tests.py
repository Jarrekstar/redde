#!/usr/bin/env python3
"""Fork CI: runs the redde-push plugin tests (fork only, see FORK.md).

Upstream (goosehouse-llc/redde) has no CI for the plugin, and its main can carry a few failing
tests. Those are listed in KNOWN_UPSTREAM with why; any other failure fails the run. A known one
that passes again is reported so the next upstream sync takes it off the list.

    python3 scripts/fork-tests.py                 # every plugin test
    python3 scripts/fork-tests.py -p 'test_gate*.py' -p 'test_ideas.py'   # targeted
"""
import argparse
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TESTS = ROOT / "companion" / "hermes-plugin" / "tests"

# test id -> why it is allowed to fail (checked against upstream main 3c0c733, 2026-12-13).
KNOWN_UPSTREAM = {
    "test_mail.MailTests.test_rules_run_on_new_mail_without_the_model_and_log":
        "upstream: a mail rule's group into a pile is sorted again by headers (fails on 3c0c733)",
    "test_mail_piles.PileTests.test_a_rule_puts_mail_in_a_pile":
        "upstream: same as above (fails on 3c0c733)",
}

# test id -> why it is not run at all (it hangs, so it can't just fail).
SKIP_UPSTREAM = {
    "test_device.CopyOfThePhone.test_filters_mirror_tool_promises":
        "upstream: the date-only end read waits on a phone that never answers (hangs on 3c0c733, 2026-12-13)",
}


def _without(suite, skip):
    kept = unittest.TestSuite()
    for t in suite:
        if isinstance(t, unittest.TestSuite):
            kept.addTest(_without(t, skip))
        elif t.id() not in skip:
            kept.addTest(t)
    return kept


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("-p", "--pattern", action="append", help="test file glob (repeatable)")
    args = ap.parse_args()
    sys.path.insert(0, str(TESTS))
    loader = unittest.TestLoader()
    suite = unittest.TestSuite()
    for pattern in args.pattern or ["test_*.py"]:
        suite.addTests(loader.discover(str(TESTS), pattern=pattern, top_level_dir=str(TESTS)))
    suite = _without(suite, SKIP_UPSTREAM)
    for k, why in SKIP_UPSTREAM.items():
        print(f"not run: {k} ({why})")
    ran = set()

    def walk(s):
        for t in s:
            if isinstance(t, unittest.TestSuite):
                walk(t)
            else:
                ran.add(t.id())

    walk(suite)
    result = unittest.TextTestRunner(verbosity=1).run(suite)
    failed = {t.id() for t, _ in result.failures + result.errors}
    new = sorted(failed - set(KNOWN_UPSTREAM))
    healed = sorted(k for k in KNOWN_UPSTREAM if k in ran and k not in failed)
    for k in sorted(failed & set(KNOWN_UPSTREAM)):
        print(f"known upstream failure: {k} ({KNOWN_UPSTREAM[k]})")
    for k in healed:
        print(f"NOTE: known failure now passes, drop it from KNOWN_UPSTREAM: {k}")
    if new:
        print("NEW FAILURES:\n  " + "\n  ".join(new))
        return 1
    try:   # `/redde-push parcels test`: every parcel mail layout against its test mails (also asserted in test_parcel_layouts)
        sys.path.insert(0, str(TESTS.parent))
        import importlib
        layouts = importlib.import_module("redde-push.parcellayouts")
        said = layouts.selftest()
        print(f"parcel layouts: {said['lines'][-1]}")
        if said["failed"]:
            print("PARCEL LAYOUT FAILURES:\n  " + "\n  ".join(said["failed"]))
            return 1
    except Exception as error:
        print(f"parcel layouts: couldn't run ({error})")
        return 1
    print(f"fork-tests: ok ({result.testsRun} run, {len(failed)} known upstream failures)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
