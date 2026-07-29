"""Compile and compare G03 Python/Scala policy plugin golden traces."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Any

from varp.plugins.golden import golden_lines, golden_sha256
from varp.plugins.fixture import validate_policy_fixture
from varp.plugins.registry import PluginRegistry


ROOT = Path(__file__).resolve().parents[2]
SCALA_PATTERN = re.compile(
    r"G03_PLUGIN_SCALA PASS "
    r"trace_sha256=(?P<trace_sha256>[0-9a-f]{64}) "
    r"cases=(?P<cases>\d+)"
)
RTL_PATTERN = re.compile(
    r"G03_PLUGIN_RTL PASS "
    r"fixture_sha256=(?P<fixture_sha256>[0-9a-f]{64}) "
    r"mapping_cases=(?P<mapping_cases>\d+) "
    r"queue_cases=(?P<queue_cases>\d+) "
    r"prefetch_cases=(?P<prefetch_cases>\d+)"
)


def run(command: list[str], environment: dict[str, str]) -> str:
    completed = subprocess.run(
        command,
        cwd=ROOT,
        env=environment,
        capture_output=True,
        text=True,
        timeout=1800,
        check=False,
    )
    if completed.returncode != 0:
        sys.stderr.write(completed.stdout)
        sys.stderr.write(completed.stderr)
        raise RuntimeError(
            f"plugin-check command failed ({completed.returncode}): "
            + " ".join(command)
        )
    return completed.stdout + completed.stderr


def check() -> dict[str, Any]:
    python = os.environ.get("VARP_PYTHON", str(ROOT / ".venv/bin/python"))
    sbt = os.environ.get("VARP_SBT", "sbt")
    environment = os.environ.copy()
    environment["PYTHONPATH"] = str(ROOT / "src")
    inventory_output = run(
        [python, "scripts/generate_plugin_inventory.py", "--check"],
        environment,
    )
    python_output = run(
        [python, "-m", "unittest", "tests.test_plugins", "-v"],
        environment,
    )
    scala_output = run(
        [
            sbt,
            "testOnly varp.PluginGoldenSpec varp.PolicyRtlSpec",
        ],
        environment,
    )
    matches = list(SCALA_PATTERN.finditer(scala_output))
    if len(matches) != 1:
        raise RuntimeError("expected exactly one Scala plugin parity record")
    scala = matches[0].groupdict()
    scala["cases"] = int(scala["cases"])
    registry = PluginRegistry.discover()
    fixture = validate_policy_fixture(registry)
    lines = golden_lines(registry)
    expected_sha = golden_sha256(lines)
    if scala["trace_sha256"] != expected_sha:
        raise RuntimeError(
            "Python/Scala plugin trace mismatch: "
            f"{expected_sha} != {scala['trace_sha256']}"
        )
    if scala["cases"] != len(lines):
        raise RuntimeError("Python/Scala plugin case-count mismatch")
    rtl_matches = list(RTL_PATTERN.finditer(scala_output))
    if len(rtl_matches) != 1:
        raise RuntimeError("expected exactly one Verilator RTL parity record")
    rtl = rtl_matches[0].groupdict()
    fixture_path = ROOT / "plugins/golden/g03_policy_cases.jsonl"
    import hashlib

    fixture_sha256 = hashlib.sha256(fixture_path.read_bytes()).hexdigest()
    if rtl["fixture_sha256"] != fixture_sha256:
        raise RuntimeError("Verilator fixture hash mismatch")
    for kind in ("mapping", "queue", "prefetch"):
        if int(rtl[f"{kind}_cases"]) != fixture["counts"][kind]:
            raise RuntimeError(f"Verilator {kind} case-count mismatch")
    return {
        "schema_version": 1,
        "status": "pass",
        "trace_sha256": expected_sha,
        "golden_cases": len(lines),
        "plugins": [
            {
                "kind": kind,
                "name": name,
                "api_version": api_version,
                "implementation_version": implementation_version,
                "manifest": str(
                    registry.record(
                        kind,
                        name,
                        api_version,
                        implementation_version,
                    ).manifest_path.relative_to(ROOT)
                ),
                "scala_key": registry.record(
                    kind,
                    name,
                    api_version,
                    implementation_version,
                ).manifest["scala_key"],
            }
            for kind, name, api_version, implementation_version
            in registry.identities()
        ],
        "checks": {
            "python_tests": "OK" in python_output,
            "inventory_fresh": "is current" in inventory_output,
            "scala_compiled": "[success]" in scala_output,
            "trace_equal": True,
            "verilator_passed": True,
            "rtl_fixture_sha256": fixture_sha256,
            "canonical_fixture_python_passed": True,
            "documented_example_discovered": (
                registry.record("mapping", "xor_interleaved").manifest_path
                == ROOT
                / "plugins/examples/xor_interleaved/manifest.json"
            ),
            "documented_example_scala_is_plugin_local": (
                ROOT
                / "plugins/examples/xor_interleaved/scala/varp/plugins/"
                "examples/XorInterleavedProvider.scala"
            ).is_file(),
        },
        "fixture_counts": fixture["counts"],
    }


def main() -> int:
    try:
        print(json.dumps(check(), indent=2, sort_keys=True))
        return 0
    except (OSError, RuntimeError, ValueError) as error:
        print(f"G03_PLUGIN_CHECK FAILED: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
