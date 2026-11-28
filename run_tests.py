#!/usr/bin/env python3
"""Run the whole test suite.

    python3 run_tests.py

test_gui_live.py is included automatically when GTK4 and PyGObject are
importable; it drives real widgets and needs a display or a stub of one.
"""

import pathlib
import subprocess
import sys

HERE = pathlib.Path(__file__).parent
SUITES = [
    "test_dartctl.py",
    "test_cli.py",
    "test_macro.py",
    "test_i18n.py",
    "test_gui.py",
    "test_contract.py",
]


def main() -> int:
    failed = []
    total = 0
    for name in SUITES:
        print(f"\n{'=' * 60}\n{name}\n{'=' * 60}")
        result = subprocess.run(
            [sys.executable, str(HERE / name)], capture_output=True, text=True
        )
        tail = result.stderr.strip().splitlines()
        print("\n".join(tail[-3:]) if tail else "")
        if result.returncode != 0:
            print(result.stdout[-3000:])
            print(result.stderr[-3000:])
            failed.append(name)

    print(f"\n{'=' * 60}")
    if failed:
        print("FAILED:", ", ".join(failed))
        return 1
    print("ALL SUITES PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
