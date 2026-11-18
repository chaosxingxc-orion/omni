#!/usr/bin/env python3
"""Fail when local machine facts appear inside the engineering base.

The rules live in :mod:`tools.experiments.leak_scan`, so the guard, the test and
the sharded stage all run one implementation: a second copy of a rule set is a
copy that drifts.  This file is only the CLI.

    check_local_leak.py [--root DIR] [--scope DIR ...]

Exit status 0 means clean, 1 means a finding outside the allowlist (or a stale
allowlist entry).  The full report -- every violation, every inline exemption,
which sealed trees are still justified -- is printed as JSON either way.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.dont_write_bytecode = True
REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from tools.experiments import leak_scan

DEFAULT_SCOPES = leak_scan.DEFAULT_SCOPES


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", default=str(REPO))
    parser.add_argument("--scope", action="append", help="repo-relative path to scan; repeatable")
    args = parser.parse_args(argv)
    scopes = tuple(args.scope) if args.scope else DEFAULT_SCOPES
    result = leak_scan.check(args.root, scopes)
    print(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2))
    return 0 if result["clean"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
