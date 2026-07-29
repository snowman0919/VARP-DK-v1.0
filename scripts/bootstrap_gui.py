#!/usr/bin/env python3
"""Install the separately locked G09 Qt runtime into the local venv."""

from __future__ import annotations

from pathlib import Path
import subprocess


ROOT = Path(__file__).resolve().parents[1]
PYTHON = ROOT / ".venv/bin/python"
LOCK = ROOT / "configs/toolchains/requirements-gui.txt"


def main() -> int:
    if not PYTHON.is_file():
        raise SystemExit("run scripts/bootstrap.py before bootstrap_gui.py")
    subprocess.run(
        [
            str(PYTHON),
            "-m",
            "pip",
            "install",
            "--disable-pip-version-check",
            "--no-input",
            "--only-binary=:all:",
            "--require-hashes",
            "-r",
            str(LOCK),
        ],
        cwd=ROOT,
        check=True,
    )
    subprocess.run(
        [
            str(PYTHON),
            "-c",
            (
                "import PySide6; "
                "assert PySide6.__version__ == '6.11.1'; "
                "print('G09_GUI_BOOTSTRAP PASS')"
            ),
        ],
        cwd=ROOT,
        check=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
