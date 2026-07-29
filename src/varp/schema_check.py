"""Compile and compare all three generated G02 contract bindings."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Any

from varp.generated_contract import (
    CONTRACT_SHA256,
    METRIC_FIELDS,
    REQUEST_FIELDS,
    RESPONSE_FIELDS,
    Request,
    Response,
    SCHEMA_VERSION,
)


ROOT = Path(__file__).resolve().parents[2]
PASS_PATTERN = re.compile(
    r"G02_CONTRACT_(?P<language>CPP|SCALA) PASS "
    r"version=(?P<version>\S+) sha256=(?P<sha256>[0-9a-f]{64}) "
    r"request_hex=(?P<request_hex>[0-9a-f]{64}) "
    r"boundary_request_hex=(?P<boundary_request_hex>[0-9a-f]{64}) "
    r"response_hex=(?P<response_hex>[0-9a-f]{64}) "
    r"request_fields=(?P<request_fields>\d+) "
    r"response_fields=(?P<response_fields>\d+) "
    r"metric_fields=(?P<metric_fields>\d+)"
)


def tool(name: str, default: Path | str) -> str:
    return os.environ.get(name, str(default))


def run(command: list[str], *, environment: dict[str, str]) -> str:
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
            f"schema-check command failed ({completed.returncode}): "
            + " ".join(command)
        )
    return completed.stdout + completed.stderr


def parse_language(output: str, language: str) -> dict[str, Any]:
    matches = [
        match.groupdict()
        for match in PASS_PATTERN.finditer(output)
        if match.group("language") == language
    ]
    if len(matches) != 1:
        raise RuntimeError(f"expected one {language} parity record")
    record: dict[str, Any] = matches[0]
    for name in ("request_fields", "response_fields", "metric_fields"):
        record[name] = int(record[name])
    record["language"] = language.lower()
    return record


def check() -> dict[str, Any]:
    python = tool("VARP_PYTHON", ROOT / ".venv/bin/python")
    cmake = tool("VARP_CMAKE", ROOT / ".venv/bin/cmake")
    ninja = tool("VARP_NINJA", ROOT / ".venv/bin/ninja")
    dramsim = tool("VARP_DRAMSIM3_ROOT", ROOT / "build/deps/DRAMsim3")
    sbt = tool("VARP_SBT", "sbt")
    environment = os.environ.copy()
    environment["PYTHONPATH"] = str(ROOT / "src")

    codegen_output = run(
        [python, "scripts/generate_contract.py", "--check"],
        environment=environment,
    )
    python_test_output = run(
        [
            python,
            "-m",
            "unittest",
            "tests.test_contract",
            "tests.test_architecture",
            "-v",
        ],
        environment=environment,
    )
    build_dir = ROOT / "build/schema-check"
    configure_output = run(
        [
            cmake,
            "-S",
            ".",
            "-B",
            str(build_dir),
            "-G",
            "Ninja",
            f"-DCMAKE_MAKE_PROGRAM={ninja}",
            "-DCMAKE_BUILD_TYPE=Release",
            "-DCMAKE_POLICY_VERSION_MINIMUM=3.5",
            f"-DDRAMSIM3_ROOT={dramsim}",
            "-DTHERMAL=OFF",
            "-DCMD_TRACE=OFF",
            "-DADDR_TRACE=OFF",
        ],
        environment=environment,
    )
    build_output = run(
        [cmake, "--build", str(build_dir), "--target", "varp_contract_probe"],
        environment=environment,
    )
    cpp_output = run(
        [str(build_dir / "varp_contract_probe")],
        environment=environment,
    )
    scala_output = run(
        [sbt, "testOnly varp.ContractParitySpec"],
        environment=environment,
    )

    request = Request(1, 2, 0x1000, 128, 3, 4, 0, 1, 0, 0, 3, 0)
    boundary_request = Request(
        4, 5, (1 << 64) - 32, 32, 6, 7, 0, 1, 0, 0, 0, 0
    )
    response = Response(
        1, 2, 0x1000, 128, 0x1122334455667788, 3, 0, 0, 0, 0
    )
    expected = {
        "version": SCHEMA_VERSION,
        "sha256": CONTRACT_SHA256,
        "request_hex": request.pack().hex(),
        "boundary_request_hex": boundary_request.pack().hex(),
        "response_hex": response.pack().hex(),
        "request_fields": len(REQUEST_FIELDS),
        "response_fields": len(RESPONSE_FIELDS),
        "metric_fields": len(METRIC_FIELDS),
    }
    records = [
        {**expected, "language": "python"},
        parse_language(cpp_output, "CPP"),
        parse_language(scala_output, "SCALA"),
    ]
    for record in records:
        for name, value in expected.items():
            if record[name] != value:
                raise RuntimeError(
                    f"{record['language']} parity mismatch for {name}: "
                    f"{record[name]!r} != {value!r}"
                )
    return {
        "schema_version": 1,
        "status": "pass",
        "contract_version": SCHEMA_VERSION,
        "contract_sha256": CONTRACT_SHA256,
        "golden": {
            "request_hex": expected["request_hex"],
            "boundary_request_hex": expected["boundary_request_hex"],
            "response_hex": expected["response_hex"],
        },
        "field_counts": {
            "request": len(REQUEST_FIELDS),
            "response": len(RESPONSE_FIELDS),
            "metrics": len(METRIC_FIELDS),
        },
        "languages": records,
        "checks": {
            "codegen_fresh": "G02_CODEGEN_CHECK PASS" in codegen_output,
            "python_tests": "OK" in python_test_output,
            "cpp_compiled": bool(build_output or build_dir.is_dir()),
            "scala_compiled": "[success]" in scala_output,
            "packed_bytes_equal": True,
        },
        "diagnostics": {
            "cmake_configured": "Build files have been written" in configure_output,
        },
    }


def main() -> int:
    try:
        print(json.dumps(check(), indent=2, sort_keys=True))
        return 0
    except (OSError, RuntimeError, ValueError) as error:
        print(f"G02_SCHEMA_CHECK FAILED: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
