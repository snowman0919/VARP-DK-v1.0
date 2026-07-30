#!/usr/bin/env python3
"""Create the project-local G01 environment without system-wide changes."""

from __future__ import annotations

import hashlib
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
DRAMSIM3_G10 = ROOT / "build/deps/DRAMsim3-g10"


def run(*command: str, cwd: Path = ROOT) -> None:
    print("+", " ".join(command), flush=True)
    subprocess.run(command, cwd=cwd, check=True)

def exact_tracked_diff(worktree: Path) -> bytes:
    return subprocess.run(
        ["git", "-C", str(worktree), "diff", "HEAD", "--binary"],
        check=True,
        capture_output=True,
    ).stdout


def reject_extra_worktree_files(worktree: Path) -> None:
    generated_library = worktree / "libdramsim3.so"
    if generated_library.is_file() or generated_library.is_symlink():
        generated_library.unlink()
    elif generated_library.exists():
        raise RuntimeError(
            f"unexpected DRAMsim3 build-output type: {generated_library}"
        )
    status = subprocess.run(
        [
            "git",
            "-C",
            str(worktree),
            "status",
            "--porcelain=v1",
            "--untracked-files=all",
            "--ignored=matching",
        ],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.splitlines()
    extras = [
        line
        for line in status
        if line.startswith(("?? ", "!! "))
    ]
    if extras:
        raise RuntimeError(
            f"DRAMsim3 worktree has extra files: {extras}"
        )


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
        (
            DRAMSIM3 / LOCK["dramsim3"]["reference_config"],
            LOCK["dramsim3"]["reference_config_sha256"],
        ),
    ):
        observed = hashlib.sha256(path.read_bytes()).hexdigest()
        if observed != expected:
            raise RuntimeError(
                f"DRAMsim3 hash mismatch for {path}: "
                f"expected={expected}, observed={observed}"
            )
    upstream_api = subprocess.run(
        ["git", "-C", str(DRAMSIM3), "show", "HEAD:src/memory_system.h"],
        check=True,
        capture_output=True,
    ).stdout
    observed_api = hashlib.sha256(upstream_api).hexdigest()
    expected_api = LOCK["dramsim3"]["api_sha256"]
    if observed_api != expected_api:
        raise RuntimeError(
            "DRAMsim3 upstream API blob mismatch: "
            f"expected={expected_api}, observed={observed_api}"
        )

    patch = ROOT / LOCK["dramsim3"]["g10_instrumentation_patch"]
    patch_bytes = patch.read_bytes()
    observed_patch = hashlib.sha256(patch_bytes).hexdigest()
    expected_patch = LOCK["dramsim3"]["g10_instrumentation_patch_sha256"]
    if observed_patch != expected_patch:
        raise RuntimeError(
            "DRAMsim3 G10 instrumentation patch mismatch: "
            f"expected={expected_patch}, observed={observed_patch}"
        )
    reject_extra_worktree_files(DRAMSIM3)
    upstream_diff = exact_tracked_diff(DRAMSIM3)
    if upstream_diff == patch_bytes:
        run(
            "git",
            "-C",
            str(DRAMSIM3),
            "apply",
            "--reverse",
            str(patch),
        )
        upstream_diff = b""
    if upstream_diff:
        raise RuntimeError(
            "upstream DRAMsim3 worktree must be clean; "
            "G10 instrumentation belongs only in DRAMsim3-g10"
        )

    if not DRAMSIM3_G10.exists():
        run(
            "git",
            "-C",
            str(DRAMSIM3),
            "worktree",
            "add",
            "--detach",
            str(DRAMSIM3_G10),
            commit,
        )
    if not (DRAMSIM3_G10 / ".git").is_file():
        raise RuntimeError(
            f"refusing non-worktree G10 DRAMsim3 path: {DRAMSIM3_G10}"
        )
    g10_commit = subprocess.run(
        ["git", "-C", str(DRAMSIM3_G10), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    if g10_commit != commit:
        raise RuntimeError(
            "G10 DRAMsim3 worktree commit mismatch: "
            f"expected={commit}, observed={g10_commit}"
        )
    reject_extra_worktree_files(DRAMSIM3_G10)
    working_diff = exact_tracked_diff(DRAMSIM3_G10)
    if not working_diff:
        run(
            "git",
            "-C",
            str(DRAMSIM3_G10),
            "apply",
            "--check",
            str(patch),
        )
        run("git", "-C", str(DRAMSIM3_G10), "apply", str(patch))
        working_diff = exact_tracked_diff(DRAMSIM3_G10)
    if working_diff != patch_bytes:
        raise RuntimeError(
            "DRAMsim3 worktree differs from the exact locked "
            "G10 instrumentation patch"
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
