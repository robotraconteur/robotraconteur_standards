#!/usr/bin/env python3
"""Compare the grammar with the reference parser in the `robotraconteur`
Python package (ServiceDefinition.FromString).

The reference parser checks some rules later, during verification, so it
accepts text that the grammar rejects (for example `field void x`). Those
differences are reported for information only. A file that the grammar
accepts but the reference parser rejects means the grammar is too permissive,
and makes this script exit with status 1.

Usage:
    python compare_reference.py FILE_OR_DIR [FILE_OR_DIR ...]
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import robdef_check  # noqa: E402

try:
    import RobotRaconteur.RobotRaconteurPython as _rr
except ImportError:  # pragma: no cover
    sys.exit("The robotraconteur package is required: pip install robotraconteur")


def reference_accepts(text):
    try:
        _rr.ServiceDefinition().FromString(text)
        return True, ""
    except Exception as e:  # the binding raises several exception types
        return False, str(e).splitlines()[0]


def grammar_accepts(text):
    try:
        robdef_check.check_text(text)
        return True, ""
    except robdef_check.RobdefSyntaxError as e:
        return False, str(e)


def main(argv):
    if not argv:
        print(__doc__)
        return 2
    too_permissive = []
    stricter = []
    total = 0
    for path in robdef_check.iter_robdefs(argv):
        total += 1
        text = path.read_text(encoding="utf-8", errors="replace")
        g_ok, g_msg = grammar_accepts(text)
        r_ok, r_msg = reference_accepts(text)
        if g_ok and not r_ok:
            too_permissive.append((path, r_msg))
        elif r_ok and not g_ok:
            stricter.append((path, g_msg))

    if stricter:
        print("Grammar rejects, reference parser accepts (informational):")
        for p, msg in stricter:
            print(f"  {p}: {msg}")
    if too_permissive:
        print("Grammar ACCEPTS, reference parser rejects (grammar too permissive):")
        for p, msg in too_permissive:
            print(f"  {p}: {msg}")
    print(f"{total} files compared, {len(stricter)} stricter, {len(too_permissive)} too permissive")
    return 1 if too_permissive else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
