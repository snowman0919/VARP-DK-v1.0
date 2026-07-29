#!/usr/bin/env python3
"""Create the project-local G01 environment without system-wide changes."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import venv


ROOT = Path(__file__).resolve().parents[1]
LOCK = json.loads(
    (ROOT / "configs/toolchains/versions.json").read_text(encoding="utf-8")
)
VENV = ROOT / ".venv"
DRAMSIM3 = ROOT / "build/deps/DRAMsim3"


def run(*command: str, cwd: Path = ROOT) -> None:
    print("+", " ".join(command), flush=True)
    subprocess.run(command, cwd=cwd, check=True)


def bootstrap_venv() -> None:
    if not (VENV / "bin/python").is_file():
        venv.EnvBuilder(with_pip=True).create(VENV)
    python = str(VENV / "bin/python")
    run(
        python,
        "-m",
        "pip",
        "install",
        "--disable-pip-version-check",
        "--no-input",
        "--only-binary=:all:",
        "--require-hashes",
        "-r",
        "configs/toolchains/requirements-bootstrap.txt",
    )
    run(
        python,
        "-m",
        "pip",
        "install",
        "--disable-pip-version-check",
        "--no-input",
        "--no-deps",
        "--no-build-isolation",
        "-e",
        ".",
    )


def bootstrap_dramsim3() -> None:
    remote = LOCK["dramsim3"]["remote"]
    commit = LOCK["dramsim3"]["commit"]
    if not (DRAMSIM3 / ".git").is_dir():
        if DRAMSIM3.exists():
            raise RuntimeError(f"refusing to overwrite non-Git path: {DRAMSIM3}")
        DRAMSIM3.parent.mkdir(parents=True, exist_ok=True)
        run("git", "clone", "--filter=blob:none", remote, str(DRAMSIM3))
    actual_remote = subprocess.run(
        ["git", "-C", str(DRAMSIM3), "remote", "get-url", "origin"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    if actual_remote != remote:
        raise RuntimeError(
            f"DRAMsim3 remote mismatch: expected={remote}, actual={actual_remote}"
        )
    run("git", "-C", str(DRAMSIM3), "checkout", "--detach", commit)
    actual_commit = subprocess.run(
        ["git", "-C", str(DRAMSIM3), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    if actual_commit != commit:
        raise RuntimeError(
            f"DRAMsim3 commit mismatch: expected={commit}, actual={actual_commit}"
        )
    license_path = DRAMSIM3 / "LICENSE"
    license_text = license_path.read_text(encoding="utf-8")
    if "Permission is hereby granted, free of charge" not in license_text:
        raise RuntimeError("DRAMsim3 LICENSE is not the expected MIT text")
    for path, expected in (
        (license_path, LOCK["dramsim3"]["license_sha256"]),
        (DRAMSIM3 / "src/memory_system.h", LOCK["dramsim3"]["api_sha256"]),
        (
            DRAMSIM3 / LOCK["dramsim3"]["reference_config"],
            LOCK["dramsim3"]["reference_config_sha256"],
        ),
    ):
        import hashlib

        observed = hashlib.sha256(path.read_bytes()).hexdigest()
        if observed != expected:
            raise RuntimeError(
                f"DRAMsim3 hash mismatch for {path}: "
                f"expected={expected}, observed={observed}"
            )


def main() -> int:
    if sys.version_info[:3] != tuple(
        int(part) for part in LOCK["python"].split(".")
    ):
        raise RuntimeError(
            f"Python must be {LOCK['python']}; observed "
            f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
        )
    bootstrap_venv()
    bootstrap_dramsim3()
    run("sbt", "update")
    print("G01_BOOTSTRAP PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
