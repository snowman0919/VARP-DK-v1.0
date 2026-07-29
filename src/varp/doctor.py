"""G01 environment diagnostics and strict version-lock validation."""

from __future__ import annotations

import argparse
import importlib.util
from importlib import metadata
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import Any


ROOT = Path(__file__).resolve().parents[2]
LOCK = json.loads(
    (ROOT / "configs/toolchains/versions.json").read_text(encoding="utf-8")
)


def probe(command: Path | str, *arguments: str) -> dict[str, Any]:
    executable = (
        str(command)
        if Path(command).is_file()
        else shutil.which(str(command))
    )
    if executable is None:
        return {"available": False, "path": None, "version": None}
    completed = subprocess.run(
        [executable, *arguments],
        check=False,
        capture_output=True,
        text=True,
        timeout=20,
    )
    lines = (completed.stdout or completed.stderr).splitlines()
    return {
        "available": True,
        "path": executable,
        "version": lines[0] if lines else f"exit={completed.returncode}",
    }


def observed_version(text: str | None, pattern: str) -> str | None:
    if text is None:
        return None
    match = re.search(pattern, text)
    return match.group(1) if match else None


def doctor_payload(gui: bool = False) -> dict[str, Any]:
    build_sbt = (ROOT / "build.sbt").read_text(encoding="utf-8")
    build_properties = (
        ROOT / "project/build.properties"
    ).read_text(encoding="utf-8")
    configured = {
        "sbt_build": observed_version(
            build_properties, r"sbt\.version=([0-9.]+)"
        ),
        "scala": observed_version(
            build_sbt, r'scalaVersion := "([0-9.]+)"'
        ),
        "spinalhdl": observed_version(
            build_sbt, r'spinalVersion = "([0-9.]+)"'
        ),
        "scalatest": observed_version(
            build_sbt, r'"org\.scalatest" %% "scalatest" % "([0-9.]+)"'
        ),
    }
    try:
        configured["wheel"] = metadata.version("wheel")
    except metadata.PackageNotFoundError:
        configured["wheel"] = None
    tools = {
        "python": {
            "available": True,
            "path": sys.executable,
            "version": (
                f"{sys.version_info.major}.{sys.version_info.minor}."
                f"{sys.version_info.micro}"
            ),
        },
        "java": probe("java", "-version"),
        "sbt_wrapper": probe("sbt", "--script-version"),
        "verilator": probe("verilator", "--version"),
        "cmake": probe(ROOT / ".venv/bin/cmake", "--version"),
        "ninja": probe(ROOT / ".venv/bin/ninja", "--version"),
        "configured": configured,
    }
    dramsim = ROOT / "build/deps/DRAMsim3"
    commit = None
    if (dramsim / ".git").is_dir():
        commit = subprocess.run(
            ["git", "-C", str(dramsim), "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
    payload: dict[str, Any] = {
        "schema_version": 1,
        "lock": LOCK,
        "tools": tools,
        "dramsim3": {
            "path": str(dramsim),
            "available": commit is not None,
            "commit": commit,
            "license_present": (dramsim / "LICENSE").is_file(),
        },
    }
    if gui:
        payload["gui"] = {
            "PySide6": importlib.util.find_spec("PySide6") is not None,
            "matplotlib": importlib.util.find_spec("matplotlib") is not None,
            "display": bool(
                __import__("os").environ.get("DISPLAY")
                or __import__("os").environ.get("WAYLAND_DISPLAY")
            ),
            "status": "diagnostic_only_until_G09",
        }
    return payload


def strict_failures(payload: dict[str, Any]) -> list[str]:
    tools = payload["tools"]
    observed = {
        "python": tools["python"]["version"],
        "java": observed_version(tools["java"]["version"], r'version "([^"]+)'),
        "verilator": observed_version(
            tools["verilator"]["version"], r"Verilator ([0-9.]+)"
        ),
        "cmake": observed_version(tools["cmake"]["version"], r"cmake version ([0-9.]+)"),
        "ninja": observed_version(
            tools["ninja"]["version"], r"^([0-9]+\.[0-9]+\.[0-9]+)"
        ),
        **tools["configured"],
    }
    failures = [
        f"{name}: expected={LOCK[name]}, observed={version}"
        for name, version in observed.items()
        if version != LOCK[name]
    ]
    if payload["dramsim3"]["commit"] != LOCK["dramsim3"]["commit"]:
        failures.append(
            "dramsim3: expected="
            f"{LOCK['dramsim3']['commit']}, "
            f"observed={payload['dramsim3']['commit']}"
        )
    if not payload["dramsim3"]["license_present"]:
        failures.append("dramsim3: LICENSE missing")
    return failures


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--gui", action="store_true")
    parser.add_argument("--strict", action="store_true")
    args = parser.parse_args(argv)
    payload = doctor_payload(gui=args.gui)
    failures = strict_failures(payload) if args.strict else []
    payload["strict_failures"] = failures
    print(json.dumps(payload, indent=2, sort_keys=True))
    return 2 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
