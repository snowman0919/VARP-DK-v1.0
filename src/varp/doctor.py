"""G01 environment diagnostics and strict version-lock validation."""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
from importlib import metadata
import json
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
from typing import Any

from varp.workbench_support import (
    G09_CONTRACT_SHA256,
    G09_CONTRACT_VERSION,
)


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
    for package in ("pip", "setuptools", "wheel"):
        try:
            configured[package] = metadata.version(package)
        except metadata.PackageNotFoundError:
            configured[package] = None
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
    remote = None
    tracked_status = None
    if (dramsim / ".git").is_dir():
        commit = subprocess.run(
            ["git", "-C", str(dramsim), "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        remote = subprocess.run(
            ["git", "-C", str(dramsim), "remote", "get-url", "origin"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        tracked_status = subprocess.run(
            [
                "git",
                "-C",
                str(dramsim),
                "status",
                "--short",
                "--untracked-files=no",
            ],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
    def optional_sha(path: Path) -> str | None:
        return (
            hashlib.sha256(path.read_bytes()).hexdigest()
            if path.is_file()
            else None
        )

    reference_config = (
        dramsim / LOCK["dramsim3"]["reference_config"]
    )
    payload: dict[str, Any] = {
        "schema_version": 1,
        "host": {
            "system": platform.system(),
            "machine": platform.machine(),
            "platform": platform.platform(),
            "lock_key": (
                f"{platform.machine()}-{platform.system().lower()}"
            ),
        },
        "lock": LOCK,
        "tools": tools,
        "dramsim3": {
            "path": str(dramsim),
            "available": commit is not None,
            "commit": commit,
            "remote": remote,
            "tracked_status": tracked_status,
            "license_present": (dramsim / "LICENSE").is_file(),
            "license_sha256": optional_sha(dramsim / "LICENSE"),
            "api_sha256": optional_sha(dramsim / "src/memory_system.h"),
            "reference_config": str(reference_config),
            "reference_config_sha256": optional_sha(reference_config),
        },
    }
    if gui:
        pyside = importlib.util.find_spec("PySide6") is not None
        pyside_version = None
        qt_version = None
        platform_plugin = None
        if pyside:
            import os
            import PySide6
            from PySide6 import QtCore, QtGui

            pyside_version = PySide6.__version__
            qt_version = QtCore.__version__
            os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
            application = (
                QtGui.QGuiApplication.instance()
                or QtGui.QGuiApplication([])
            )
            platform_plugin = application.platformName()
        payload["gui"] = {
            "PySide6": pyside,
            "PySide6_version": pyside_version,
            "Qt_version": qt_version,
            "platform_plugin": platform_plugin,
            "matplotlib": importlib.util.find_spec("matplotlib") is not None,
            "gtkwave_available": shutil.which("gtkwave") is not None,
            "gtkwave_path": shutil.which("gtkwave"),
            "display": bool(
                __import__("os").environ.get("DISPLAY")
                or __import__("os").environ.get("WAYLAND_DISPLAY")
            ),
            "g09_contract_version": G09_CONTRACT_VERSION,
            "g09_contract_sha256": G09_CONTRACT_SHA256,
            "status": "ready" if pyside else "gui_runtime_missing",
        }
    return payload


def strict_failures(payload: dict[str, Any]) -> list[str]:
    tools = payload["tools"]
    observed = {
        "python": tools["python"]["version"],
        "java": observed_version(tools["java"]["version"], r'version "([^"]+)'),
        "sbt_wrapper": observed_version(
            tools["sbt_wrapper"]["version"], r"^([0-9.]+)$"
        ),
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
    if payload["host"]["lock_key"] != LOCK["platform"]:
        failures.append(
            "platform: expected="
            f"{LOCK['platform']}, observed={payload['host']['lock_key']}"
        )
    if payload["dramsim3"]["commit"] != LOCK["dramsim3"]["commit"]:
        failures.append(
            "dramsim3: expected="
            f"{LOCK['dramsim3']['commit']}, "
            f"observed={payload['dramsim3']['commit']}"
        )
    if not payload["dramsim3"]["license_present"]:
        failures.append("dramsim3: LICENSE missing")
    for field in (
        "remote",
        "license_sha256",
        "api_sha256",
        "reference_config_sha256",
    ):
        expected = LOCK["dramsim3"].get(field)
        observed_value = payload["dramsim3"].get(field)
        if observed_value != expected:
            failures.append(
                f"dramsim3 {field}: expected={expected}, "
                f"observed={observed_value}"
            )
    if payload["dramsim3"]["tracked_status"]:
        failures.append(
            "dramsim3: tracked checkout is dirty: "
            f"{payload['dramsim3']['tracked_status']}"
        )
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
