"""G03 policy-plugin SDK evidence generation and validation."""

from __future__ import annotations

import argparse
import csv
import json
import math
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
from typing import Any

from varp.doctor import doctor_payload, observed_version, strict_failures
from varp.g01 import (
    extract_clean_source,
    git,
    git_blob_sha256,
    run_stage,
    sha256,
    write_json,
)
from varp.generated_contract import CONTRACT_SHA256, SCHEMA_VERSION


ROOT = Path(__file__).resolve().parents[2]
DEFAULT_RUN_ID = "g03-policy-sdk"
STAGES = (
    "schema_check",
    "plugin_check",
    "full_python_regression",
)
REQUIRED = {
    "capabilities.svg",
    "checksums.sha256",
    "claim_audit.json",
    "config.resolved.yaml",
    "correctness.json",
    "counters.json",
    "environment.json",
    "git_state.json",
    "manifest.json",
    "metrics.csv",
    "plugin_inventory.json",
    "policy_cases.jsonl",
    "policy_cases.sha256",
    "raw_events.csv",
    "report.md",
    "rtl_parity.json",
    "stderr.log",
    "stdout.log",
}
PROHIBITED_CLAIMS = {
    "G04 memory pipeline correctness or timing",
    "DRAM timing or bandwidth correctness",
    "FPGA timing closure, power, thermal, or physical performance",
    "end-to-end ONNX or mobile LLM acceleration",
}
BUILD_VALIDATION_CHECKS = [
    {
        "id": "G03-B01",
        "status": "supported_build_claim",
        "check": (
            "Filesystem manifests resolve identical Python and Scala model "
            "traces, and the documented local plugin is compiled without a "
            "registry name switch."
        ),
        "evidence": [
            "plugin_inventory.json",
            "rtl_parity.json",
        ],
    },
    {
        "id": "G03-B02",
        "status": "supported_rtl_sim_claim",
        "check": (
            "The recorded mapping vectors and bounded queue/prefetch "
            "properties pass SpinalHDL Verilator tests."
        ),
        "evidence": [
            "policy_cases.jsonl",
            "policy_cases.sha256",
            "rtl_parity.json",
        ],
    },
]
TOOL_LOCATORS = {
    "python": "$PROJECT_ROOT/.venv/bin/python",
    "java": "$PATH/java",
    "sbt_wrapper": "$PATH/sbt",
    "verilator": "$PATH/verilator",
    "cmake": "$PROJECT_ROOT/.venv/bin/cmake",
    "ninja": "$PROJECT_ROOT/.venv/bin/ninja",
}


def _environment(clean_source: Path) -> dict[str, str]:
    environment = os.environ.copy()
    environment.update(
        {
            "PYTHONPATH": str(clean_source / "src"),
            "VARP_PYTHON": str(ROOT / ".venv/bin/python"),
            "VARP_CMAKE": str(ROOT / ".venv/bin/cmake"),
            "VARP_NINJA": str(ROOT / ".venv/bin/ninja"),
            "VARP_DRAMSIM3_ROOT": str(ROOT / "build/deps/DRAMsim3"),
            "VARP_SBT": "sbt",
        }
    )
    return environment


def _inputs(clean_source: Path) -> list[str]:
    fixed = [
        "Makefile",
        "CMakeLists.txt",
        "build.sbt",
        "project/build.properties",
        "project/plugins.sbt",
        "architecture.md",
        "schemas/index.json",
        "schemas/experiment.schema.json",
        "schemas/plugins.schema.json",
        "configs/examples/g02_reference.json",
        "configs/toolchains/versions.json",
        "scripts/generate_contract.py",
        "scripts/generate_plugin_inventory.py",
        "src/varp/contracts.py",
        "src/varp/generated_contract.py",
        "src/varp/g03.py",
        "src/varp/plugin_check.py",
        "tests/test_g03.py",
        "tests/test_plugins.py",
        "docs/plugin_sdk.md",
        "docs/stage_reports/G03.md",
        "docs/claim_audits/G03.md",
        "docs/decisions/G03_contract_1_1.md",
        "docs/figures/G03_plugin_capabilities.svg",
        "hw/src/main/scala/varp/plugins/PolicySdk.scala",
        "hw/src/main/scala/varp/plugins/PolicyRtl.scala",
        "hw/src/main/scala/varp/plugins/generated/PluginInventory.scala",
        "hw/src/main/scala/varp/generated/VarpContract.scala",
        "native/generated/varp_contract.hpp",
        "hw/src/test/scala/varp/PluginGoldenSpec.scala",
        "hw/src/test/scala/varp/PolicyRtlSpec.scala",
    ]
    discovered = [
        str(path.relative_to(clean_source))
        for root in (
            "configs",
            "docs/figures",
            "hw/src",
            "native",
            "plugins",
            "schemas",
            "scripts",
            "src/varp",
            "tests",
        )
        for path in (clean_source / root).glob("**/*")
        if (
            path.is_file()
            and "__pycache__" not in path.parts
            and path.suffix != ".pyc"
        )
    ]
    paths = sorted(set(fixed + discovered))
    missing = [path for path in paths if not (clean_source / path).is_file()]
    if missing:
        raise ValueError(f"missing G03 inputs: {', '.join(missing)}")
    return paths


def _checksums(run_dir: Path) -> None:
    content = "".join(
        f"{sha256(path)}  {path.name}\n"
        for path in sorted(run_dir.iterdir())
        if path.is_file() and path.name != "checksums.sha256"
    )
    (run_dir / "checksums.sha256").write_text(content, encoding="utf-8")


def resolve_tool_locator(locator: str) -> Path:
    project_prefix = "$PROJECT_ROOT/"
    path_prefix = "$PATH/"
    if locator.startswith(project_prefix):
        resolved = ROOT / locator.removeprefix(project_prefix)
    elif locator.startswith(path_prefix):
        executable = shutil.which(locator.removeprefix(path_prefix))
        if executable is None:
            raise ValueError(f"G03 tool locator is unavailable: {locator}")
        resolved = Path(executable)
    else:
        raise ValueError(f"G03 tool locator is not portable: {locator}")
    if not resolved.is_file() or not os.access(resolved, os.X_OK):
        raise ValueError(f"G03 tool locator is not executable: {locator}")
    return resolved


def portable_environment(doctor: dict[str, Any]) -> dict[str, Any]:
    for name, locator in TOOL_LOCATORS.items():
        observed = Path(doctor["tools"][name]["path"])
        resolved = resolve_tool_locator(locator)
        if observed.resolve() != resolved.resolve():
            raise ValueError(
                f"G03 {name} path differs from its portable locator"
            )
        doctor["tools"][name]["path"] = locator
    return doctor


def portable_stage_command(command: list[str]) -> list[str]:
    if not command:
        raise ValueError("G03 stage command is empty")
    python = resolve_tool_locator(TOOL_LOCATORS["python"])
    if Path(command[0]).resolve() != python.resolve():
        raise ValueError("G03 stage did not use the locked Python locator")
    return [TOOL_LOCATORS["python"], *command[1:]]


def expected_claim_audit() -> dict[str, Any]:
    return {
        "schema_version": 1,
        "claims": [],
        "build_validation_checks": BUILD_VALIDATION_CHECKS,
        "prohibited_claims": sorted(PROHIBITED_CLAIMS),
    }


def expected_correctness(parity: dict[str, Any]) -> dict[str, bool]:
    checks = parity["checks"]
    return {
        "all": True,
        "clean_git_archive": True,
        "schema_check": True,
        "inventory_fresh": checks["inventory_fresh"],
        "python_scala_trace_equal": checks["trace_equal"],
        "verilator_passed": checks["verilator_passed"],
        "documented_example_discovered": checks[
            "documented_example_discovered"
        ],
        "plugin_local_scala": checks[
            "documented_example_scala_is_plugin_local"
        ],
        "full_python_regression": True,
    }


def expected_counters(
    inventory: dict[str, Any],
    parity: dict[str, Any],
    python_tests: int,
) -> dict[str, int]:
    fixture_counts = parity["fixture_counts"]
    return {
        "plugins": len(inventory["plugins"]),
        "golden_cases": parity["golden_cases"],
        "mapping_fixture_cases": fixture_counts["mapping"],
        "queue_fixture_cases": fixture_counts["queue"],
        "prefetch_fixture_cases": fixture_counts["prefetch"],
        "workload_fixture_cases": fixture_counts["workload"],
        "python_tests": python_tests,
        "verilator_suites": 3,
    }


def validate_claim_audit(audit: dict[str, Any]) -> None:
    if audit != expected_claim_audit():
        raise ValueError("G03 claim boundary is invalid")


def validate_correctness_record(
    correctness: dict[str, Any], parity: dict[str, Any]
) -> None:
    if correctness != expected_correctness(parity):
        raise ValueError("G03 correctness record is invalid")


def validate_counters_record(
    counters: dict[str, Any],
    inventory: dict[str, Any],
    parity: dict[str, Any],
    python_tests: int,
) -> None:
    if counters != expected_counters(inventory, parity, python_tests):
        raise ValueError("G03 counters do not match recorded evidence")


def validate_environment(
    environment: dict[str, Any], producer_lock: dict[str, Any]
) -> None:
    if set(environment) != {
        "schema_version",
        "host",
        "lock",
        "tools",
        "dramsim3",
        "strict_failures",
    }:
        raise ValueError("G03 environment schema is invalid")
    if (
        environment["schema_version"] != 1
        or environment["strict_failures"] != []
        or environment["lock"] != producer_lock
    ):
        raise ValueError("G03 environment lock is invalid")
    host = environment["host"]
    if (
        not isinstance(host, dict)
        or set(host) != {"system", "machine", "platform", "lock_key"}
        or host["system"] != "Linux"
        or host["lock_key"] != producer_lock["platform"]
        or f"{host['machine']}-{host['system'].lower()}"
        != host["lock_key"]
        or not isinstance(host["platform"], str)
        or not host["platform"]
    ):
        raise ValueError("G03 recorded host is incompatible with the lock")
    tools = environment["tools"]
    tool_names = {
        "python",
        "java",
        "sbt_wrapper",
        "verilator",
        "cmake",
        "ninja",
        "configured",
    }
    if not isinstance(tools, dict) or set(tools) != tool_names:
        raise ValueError("G03 environment tool schema is invalid")
    expected_configured = {
        name: producer_lock[name]
        for name in (
            "sbt_build",
            "scala",
            "spinalhdl",
            "scalatest",
            "pip",
            "setuptools",
            "wheel",
        )
    }
    if tools["configured"] != expected_configured:
        raise ValueError("G03 configured tool versions differ from the lock")
    for name in tool_names - {"configured"}:
        record = tools[name]
        if (
            not isinstance(record, dict)
            or set(record) != {"available", "path", "version"}
            or record["available"] is not True
            or record["path"] != TOOL_LOCATORS[name]
            or not isinstance(record["version"], str)
            or not record["version"]
        ):
            raise ValueError(f"G03 {name} tool record is invalid")
        resolve_tool_locator(record["path"])
    observed = {
        "python": tools["python"]["version"],
        "java": observed_version(
            tools["java"]["version"], r'version "([^"]+)'
        ),
        "sbt_wrapper": observed_version(
            tools["sbt_wrapper"]["version"], r"^([0-9.]+)$"
        ),
        "verilator": observed_version(
            tools["verilator"]["version"], r"Verilator ([0-9.]+)"
        ),
        "cmake": observed_version(
            tools["cmake"]["version"], r"cmake version ([0-9.]+)"
        ),
        "ninja": observed_version(
            tools["ninja"]["version"], r"^([0-9]+\.[0-9]+\.[0-9]+)"
        ),
    }
    if any(observed[name] != producer_lock[name] for name in observed):
        raise ValueError("G03 observed tool versions differ from the lock")
    dramsim = environment["dramsim3"]
    if (
        not isinstance(dramsim, dict)
        or set(dramsim)
        != {
            "path",
            "available",
            "commit",
            "remote",
            "tracked_status",
            "license_present",
            "license_sha256",
            "api_sha256",
            "reference_config",
            "reference_config_sha256",
        }
        or dramsim["available"] is not True
        or dramsim["license_present"] is not True
        or dramsim["tracked_status"] != ""
        or not isinstance(dramsim["path"], str)
        or not dramsim["path"].endswith("/build/deps/DRAMsim3")
        or not isinstance(dramsim["reference_config"], str)
        or not dramsim["reference_config"].endswith(
            "/" + producer_lock["dramsim3"]["reference_config"]
        )
        or any(
            dramsim[field] != producer_lock["dramsim3"][field]
            for field in (
                "commit",
                "remote",
                "license_sha256",
                "api_sha256",
                "reference_config_sha256",
            )
        )
    ):
        raise ValueError("G03 DRAMsim3 environment record is invalid")


def generate(run_id: str = DEFAULT_RUN_ID) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9_-]+", run_id):
        raise ValueError("run-id may contain only letters, digits, '-' and '_'")
    if git("status", "--short"):
        raise RuntimeError("G03 evidence requires a clean producer worktree")
    commit = git("rev-parse", "HEAD")
    clean_parent = ROOT / "build/g03-clean-room"
    if clean_parent.exists():
        shutil.rmtree(clean_parent)
    clean_source = clean_parent / "source"
    extract_clean_source(commit, clean_source)
    environment = _environment(clean_source)
    python = str(ROOT / ".venv/bin/python")
    stages = [
        run_stage(
            "schema_check",
            [python, "-m", "varp.schema_check"],
            clean_source,
            environment=environment,
        ),
        run_stage(
            "plugin_check",
            [python, "-m", "varp.plugin_check"],
            clean_source,
            environment=environment,
        ),
        run_stage(
            "full_python_regression",
            [
                python,
                "-m",
                "unittest",
                "discover",
                "-s",
                "tests",
                "-v",
            ],
            clean_source,
            environment=environment,
        ),
    ]
    failures = [stage["stage"] for stage in stages if stage["returncode"]]
    if failures:
        raise RuntimeError(
            "clean-room G03 stages failed: " + ", ".join(failures)
        )
    plugin_result = json.loads(stages[1]["stdout"])
    if plugin_result.get("status") != "pass":
        raise RuntimeError("plugin check did not report pass")
    test_match = re.search(
        r"Ran (\d+) tests?",
        stages[2]["stdout"] + stages[2]["stderr"],
    )
    if test_match is None:
        raise RuntimeError("could not parse Python regression count")
    python_tests = int(test_match.group(1))

    run_dir = ROOT / "results/runs" / run_id
    if run_dir.exists():
        shutil.rmtree(run_dir)
    run_dir.mkdir(parents=True)
    shutil.copy2(
        clean_source / "docs/figures/G03_plugin_capabilities.svg",
        run_dir / "capabilities.svg",
    )
    shutil.copy2(
        clean_source / "plugins/golden/g03_policy_cases.jsonl",
        run_dir / "policy_cases.jsonl",
    )
    shutil.copy2(
        clean_source / "plugins/golden/g03_policy_cases.sha256",
        run_dir / "policy_cases.sha256",
    )
    write_json(
        run_dir / "plugin_inventory.json",
        {"plugins": plugin_result["plugins"]},
    )
    write_json(
        run_dir / "rtl_parity.json",
        {
            "trace_sha256": plugin_result["trace_sha256"],
            "golden_cases": plugin_result["golden_cases"],
            "fixture_counts": plugin_result["fixture_counts"],
            "checks": plugin_result["checks"],
        },
    )
    doctor = doctor_payload()
    doctor["strict_failures"] = strict_failures(doctor)
    if doctor["strict_failures"]:
        raise RuntimeError(
            f"producer strict doctor failures: {doctor['strict_failures']}"
        )
    doctor = portable_environment(doctor)
    write_json(run_dir / "environment.json", doctor)
    write_json(
        run_dir / "git_state.json",
        {
            "producer_commit": commit,
            "producer_status": "",
            "clean_source_kind": "git archive",
            "clean_source_commit": commit,
        },
    )
    inputs = [
        {"path": path, "sha256": sha256(clean_source / path)}
        for path in _inputs(clean_source)
    ]
    write_json(
        run_dir / "manifest.json",
        {
            "schema_version": 1,
            "goal": "G03",
            "run_id": run_id,
            "producer_commit": commit,
            "contract_version": SCHEMA_VERSION,
            "contract_sha256": CONTRACT_SHA256,
            "clean_source": True,
            "reproduce": f"make g03 G03_RUN_ID={run_id}",
            "inputs": inputs,
            "visualization": "capabilities.svg",
        },
    )
    (run_dir / "config.resolved.yaml").write_text(
        "goal: G03\n"
        f"run_id: {run_id}\n"
        f"contract_version: {SCHEMA_VERSION}\n"
        f"contract_sha256: {CONTRACT_SHA256}\n"
        "plugin_api_version: 1.0.0\n"
        "source: git_archive\n",
        encoding="utf-8",
    )
    with (run_dir / "raw_events.csv").open(
        "w", newline="", encoding="utf-8"
    ) as stream:
        writer = csv.DictWriter(
            stream,
            fieldnames=("stage", "returncode", "duration_ms", "command"),
            lineterminator="\n",
        )
        writer.writeheader()
        for stage in stages:
            writer.writerow(
                {
                    "stage": stage["stage"],
                    "returncode": stage["returncode"],
                    "duration_ms": stage["duration_ms"],
                    "command": json.dumps(
                        portable_stage_command(stage["command"])
                    ),
                }
            )
    with (run_dir / "metrics.csv").open(
        "w", newline="", encoding="utf-8"
    ) as stream:
        writer = csv.DictWriter(
            stream,
            fieldnames=("stage", "duration_ms", "status", "classification"),
            lineterminator="\n",
        )
        writer.writeheader()
        for stage in stages:
            writer.writerow(
                {
                    "stage": stage["stage"],
                    "duration_ms": stage["duration_ms"],
                    "status": "pass",
                    "classification": "build_or_rtl_sim_validation",
                }
            )
    fixture_counts = plugin_result["fixture_counts"]
    write_json(
        run_dir / "counters.json",
        {
            "plugins": len(plugin_result["plugins"]),
            "golden_cases": plugin_result["golden_cases"],
            "mapping_fixture_cases": fixture_counts["mapping"],
            "queue_fixture_cases": fixture_counts["queue"],
            "prefetch_fixture_cases": fixture_counts["prefetch"],
            "workload_fixture_cases": fixture_counts["workload"],
            "python_tests": python_tests,
            "verilator_suites": 3,
        },
    )
    write_json(
        run_dir / "correctness.json",
        expected_correctness(
            {
                "checks": plugin_result["checks"],
            }
        ),
    )
    write_json(
        run_dir / "claim_audit.json",
        expected_claim_audit(),
    )
    (run_dir / "stdout.log").write_text(
        "".join(
            f"===== {stage['stage']} =====\n{stage['stdout']}"
            for stage in stages
        ),
        encoding="utf-8",
    )
    (run_dir / "stderr.log").write_text(
        "".join(
            f"===== {stage['stage']} =====\n{stage['stderr']}"
            for stage in stages
        ),
        encoding="utf-8",
    )
    (run_dir / "report.md").write_text(
        f"""# G03 policy plugin SDK

Producer commit `{commit}` was exported with `git archive`. The clean source
passed contract validation, {python_tests} Python regression tests, normalized
Python/Scala parity for {len(plugin_result["plugins"])} plugins, and canonical
fixture checks for mapping, queue, prefetch, and workload policies.

- Contract: `{SCHEMA_VERSION}` / `{CONTRACT_SHA256}`
- Model golden cases: {plugin_result["golden_cases"]}
- Canonical fixture cases: {sum(fixture_counts.values())}
- Model trace SHA-256: `{plugin_result["trace_sha256"]}`
- RTL fixture SHA-256: `{plugin_result["checks"]["rtl_fixture_sha256"]}`

This is a plugin build/reference and bounded RTL-simulation result. It does not
claim G04 memory-pipeline behavior, DRAM performance, FPGA timing closure, or
physical hardware performance.
""",
        encoding="utf-8",
    )
    _checksums(run_dir)
    reports = ROOT / "results/reports"
    figures = ROOT / "results/figures/svg"
    reports.mkdir(parents=True, exist_ok=True)
    figures.mkdir(parents=True, exist_ok=True)
    shutil.copy2(run_dir / "report.md", reports / "G03_policy_sdk_report.md")
    shutil.copy2(
        run_dir / "capabilities.svg",
        figures / "G03_plugin_capabilities.svg",
    )
    return run_dir


def validate_metadata(
    manifest: dict[str, Any],
    inventory: dict[str, Any],
    parity: dict[str, Any],
    *,
    run_id: str,
    producer: str,
    contract_version: str,
    contract_sha256: str,
    expected_inputs: list[dict[str, str]],
    expected_plugins: list[dict[str, str]],
    fixture_sha256: str,
    fixture_counts: dict[str, int],
    expected_trace_sha256: str,
) -> None:
    if set(manifest) != {
        "schema_version",
        "goal",
        "run_id",
        "producer_commit",
        "contract_version",
        "contract_sha256",
        "clean_source",
        "reproduce",
        "inputs",
        "visualization",
    } or manifest != {
        "schema_version": 1,
        "goal": "G03",
        "run_id": run_id,
        "producer_commit": producer,
        "contract_version": contract_version,
        "contract_sha256": contract_sha256,
        "clean_source": True,
        "reproduce": f"make g03 G03_RUN_ID={run_id}",
        "inputs": expected_inputs,
        "visualization": "capabilities.svg",
    }:
        raise ValueError("G03 manifest identity or input closure is invalid")
    if inventory != {"plugins": expected_plugins}:
        raise ValueError("G03 plugin inventory differs from producer manifests")
    required_checks = {
        "canonical_fixture_python_passed",
        "documented_example_discovered",
        "documented_example_scala_is_plugin_local",
        "inventory_fresh",
        "python_tests",
        "rtl_fixture_sha256",
        "scala_compiled",
        "trace_equal",
        "verilator_passed",
    }
    checks = parity.get("checks")
    if (
        set(parity)
        != {"trace_sha256", "golden_cases", "fixture_counts", "checks"}
        or parity.get("golden_cases") != len(expected_plugins) + 1
        or parity.get("fixture_counts") != fixture_counts
        or not isinstance(checks, dict)
        or set(checks) != required_checks
        or checks.get("rtl_fixture_sha256") != fixture_sha256
        or not all(
            value is True
            for name, value in checks.items()
            if name != "rtl_fixture_sha256"
        )
        or parity.get("trace_sha256") != expected_trace_sha256
    ):
        raise ValueError("G03 model/RTL parity record is invalid")


def parse_checksum_index(
    checksum_lines: list[str], expected_names: set[str]
) -> list[tuple[str, str]]:
    records: list[tuple[str, str]] = []
    seen: set[str] = set()
    for line in checksum_lines:
        if "  " not in line:
            raise ValueError("G03 checksum line is malformed")
        expected, relative = line.split("  ", 1)
        if (
            re.fullmatch(r"[0-9a-f]{64}", expected) is None
            or relative in seen
            or Path(relative).name != relative
            or relative == "checksums.sha256"
        ):
            raise ValueError("G03 checksum index is invalid")
        seen.add(relative)
        records.append((expected, relative))
    if seen != expected_names:
        raise ValueError("G03 checksum coverage is incomplete")
    return records


def validate(run_id: str = DEFAULT_RUN_ID) -> dict[str, Any]:
    run_dir = ROOT / "results/runs" / run_id
    if not run_dir.is_dir():
        raise ValueError(f"run does not exist: {run_dir}")
    names = {path.name for path in run_dir.iterdir() if path.is_file()}
    if names != REQUIRED:
        raise ValueError(
            "G03 evidence file set mismatch: "
            f"missing={sorted(REQUIRED - names)} "
            f"extra={sorted(names - REQUIRED)}"
        )
    checksum_lines = (
        run_dir / "checksums.sha256"
    ).read_text(encoding="utf-8").splitlines()
    checksum_records = parse_checksum_index(
        checksum_lines, REQUIRED - {"checksums.sha256"}
    )
    for expected, relative in checksum_records:
        if sha256(run_dir / relative) != expected:
            raise ValueError(f"checksum mismatch: {relative}")
    with (run_dir / "raw_events.csv").open(
        newline="", encoding="utf-8"
    ) as stream:
        event_reader = csv.DictReader(stream)
        events = list(event_reader)
    if event_reader.fieldnames != [
        "stage",
        "returncode",
        "duration_ms",
        "command",
    ]:
        raise ValueError("G03 raw event schema mismatch")
    if tuple(event["stage"] for event in events) != STAGES:
        raise ValueError("G03 clean-room stage sequence mismatch")
    if any(int(event["returncode"]) for event in events):
        raise ValueError("G03 raw event contains a failure")
    durations: list[float] = []
    commands: list[list[str]] = []
    for event in events:
        try:
            duration = float(event["duration_ms"])
            command = json.loads(event["command"])
        except (TypeError, ValueError, json.JSONDecodeError) as error:
            raise ValueError("G03 raw event payload is invalid") from error
        if (
            not math.isfinite(duration)
            or duration < 0
            or not isinstance(command, list)
            or not all(isinstance(item, str) for item in command)
        ):
            raise ValueError("G03 raw event payload is invalid")
        durations.append(duration)
        commands.append(command)
    manifest = json.loads(
        (run_dir / "manifest.json").read_text(encoding="utf-8")
    )
    producer = manifest.get("producer_commit")
    if not isinstance(producer, str) or re.fullmatch(
        r"[0-9a-f]{40}", producer
    ) is None:
        raise ValueError("G03 manifest provenance is invalid")
    git_state = json.loads(
        (run_dir / "git_state.json").read_text(encoding="utf-8")
    )
    if git_state != {
        "producer_commit": producer,
        "producer_status": "",
        "clean_source_kind": "git archive",
        "clean_source_commit": producer,
    }:
        raise ValueError("G03 git provenance fields are inconsistent")
    with tempfile.TemporaryDirectory(prefix="varp-g03-validate-") as temporary:
        clean_source = Path(temporary) / "source"
        extract_clean_source(producer, clean_source)
        expected_inputs = [
            {"path": path, "sha256": sha256(clean_source / path)}
            for path in _inputs(clean_source)
        ]
        producer_lock = json.loads(
            (clean_source / "configs/toolchains/versions.json").read_text(
                encoding="utf-8"
            )
        )
        generated_text = (
            clean_source / "src/varp/generated_contract.py"
        ).read_text(encoding="utf-8")
        version_match = re.search(
            r"^SCHEMA_VERSION = '([^']+)'$", generated_text, re.MULTILINE
        )
        sha_match = re.search(
            r"^CONTRACT_SHA256 = '([0-9a-f]{64})'$",
            generated_text,
            re.MULTILINE,
        )
        if version_match is None or sha_match is None:
            raise ValueError("producer generated contract identity is invalid")
        expected_plugins = []
        for path in sorted(clean_source.glob("plugins/**/manifest.json")):
            value = json.loads(path.read_text(encoding="utf-8"))
            expected_plugins.append(
                {
                    "kind": value["kind"],
                    "name": value["name"],
                    "api_version": value["api_version"],
                    "implementation_version": value[
                        "implementation_version"
                    ],
                    "manifest": str(path.relative_to(clean_source)),
                    "scala_key": value["scala_key"],
                }
            )
        expected_plugins.sort(
            key=lambda item: (
                item["kind"],
                item["name"],
                item["api_version"],
                item["implementation_version"],
            )
        )
        trace_stage = run_stage(
            "recompute_model_trace",
            [
                str(ROOT / ".venv/bin/python"),
                "-c",
                (
                    "from varp.plugins.golden import golden_sha256;"
                    "print(golden_sha256())"
                ),
            ],
            clean_source,
            environment=_environment(clean_source),
        )
        expected_trace_sha256 = trace_stage["stdout"].strip()
        if (
            trace_stage["returncode"] != 0
            or re.fullmatch(r"[0-9a-f]{64}", expected_trace_sha256) is None
        ):
            raise ValueError("producer model trace could not be recomputed")
    source_hashes = {
        source["path"]: source["sha256"] for source in manifest["inputs"]
    }
    if (
        sha256(run_dir / "capabilities.svg")
        != source_hashes.get("docs/figures/G03_plugin_capabilities.svg")
        or sha256(run_dir / "policy_cases.jsonl")
        != source_hashes.get("plugins/golden/g03_policy_cases.jsonl")
    ):
        raise ValueError("G03 copied evidence differs from producer source")
    fixture_expected = (
        run_dir / "policy_cases.sha256"
    ).read_text(encoding="utf-8").split()[0]
    if sha256(run_dir / "policy_cases.jsonl") != fixture_expected:
        raise ValueError("G03 fixture hash mismatch")
    inventory = json.loads(
        (run_dir / "plugin_inventory.json").read_text(encoding="utf-8")
    )
    parity = json.loads(
        (run_dir / "rtl_parity.json").read_text(encoding="utf-8")
    )
    fixture_items = [
        json.loads(line)
        for line in (run_dir / "policy_cases.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
    ]
    fixture_counts = {
        kind: sum(item["kind"] == kind for item in fixture_items)
        for kind in ("mapping", "queue", "prefetch", "workload")
    }
    validate_metadata(
        manifest,
        inventory,
        parity,
        run_id=run_id,
        producer=producer,
        contract_version=version_match.group(1),
        contract_sha256=sha_match.group(1),
        expected_inputs=expected_inputs,
        expected_plugins=expected_plugins,
        fixture_sha256=fixture_expected,
        fixture_counts=fixture_counts,
        expected_trace_sha256=expected_trace_sha256,
    )
    environment = json.loads(
        (run_dir / "environment.json").read_text(encoding="utf-8")
    )
    validate_environment(environment, producer_lock)
    python_path = TOOL_LOCATORS["python"]
    expected_commands = [
        [python_path, "-m", "varp.schema_check"],
        [python_path, "-m", "varp.plugin_check"],
        [
            python_path,
            "-m",
            "unittest",
            "discover",
            "-s",
            "tests",
            "-v",
        ],
    ]
    if commands != expected_commands:
        raise ValueError("G03 clean-room command provenance is invalid")
    with (run_dir / "metrics.csv").open(
        newline="", encoding="utf-8"
    ) as stream:
        metric_reader = csv.DictReader(stream)
        metrics = list(metric_reader)
    if (
        metric_reader.fieldnames
        != ["stage", "duration_ms", "status", "classification"]
        or len(metrics) != len(events)
        or any(
            metric
            != {
                "stage": event["stage"],
                "duration_ms": event["duration_ms"],
                "status": "pass",
                "classification": "build_or_rtl_sim_validation",
            }
            for event, metric in zip(events, metrics, strict=True)
        )
    ):
        raise ValueError("G03 metrics do not match clean-room events")
    stdout = (run_dir / "stdout.log").read_text(encoding="utf-8")
    stderr = (run_dir / "stderr.log").read_text(encoding="utf-8")
    for log in (stdout, stderr):
        positions = [
            log.find(f"===== {stage} =====\n") for stage in STAGES
        ]
        if (
            any(position < 0 for position in positions)
            or positions != sorted(positions)
            or any(
                log.count(f"===== {stage} =====\n") != 1
                for stage in STAGES
            )
        ):
            raise ValueError("G03 stage log framing is invalid")
    test_match = re.search(r"Ran (\d+) tests?", stdout + stderr)
    if (
        test_match is None
        or "\nOK\n" not in stderr
        or '"status": "pass"' not in stdout
    ):
        raise ValueError("G03 clean-room logs lack pass evidence")
    python_tests = int(test_match.group(1))
    correctness = json.loads(
        (run_dir / "correctness.json").read_text(encoding="utf-8")
    )
    validate_correctness_record(correctness, parity)
    counters = json.loads(
        (run_dir / "counters.json").read_text(encoding="utf-8")
    )
    validate_counters_record(
        counters, inventory, parity, python_tests
    )
    expected_config = (
        "goal: G03\n"
        f"run_id: {run_id}\n"
        f"contract_version: {version_match.group(1)}\n"
        f"contract_sha256: {sha_match.group(1)}\n"
        "plugin_api_version: 1.0.0\n"
        "source: git_archive\n"
    )
    if (
        run_dir / "config.resolved.yaml"
    ).read_text(encoding="utf-8") != expected_config:
        raise ValueError("G03 resolved config is invalid")
    fixture_total = sum(fixture_counts.values())
    expected_report = f"""# G03 policy plugin SDK

Producer commit `{producer}` was exported with `git archive`. The clean source
passed contract validation, {python_tests} Python regression tests, normalized
Python/Scala parity for {len(expected_plugins)} plugins, and canonical
fixture checks for mapping, queue, prefetch, and workload policies.

- Contract: `{version_match.group(1)}` / `{sha_match.group(1)}`
- Model golden cases: {parity["golden_cases"]}
- Canonical fixture cases: {fixture_total}
- Model trace SHA-256: `{expected_trace_sha256}`
- RTL fixture SHA-256: `{fixture_expected}`

This is a plugin build/reference and bounded RTL-simulation result. It does not
claim G04 memory-pipeline behavior, DRAM performance, FPGA timing closure, or
physical hardware performance.
"""
    if (run_dir / "report.md").read_text(encoding="utf-8") != expected_report:
        raise ValueError("G03 report is inconsistent with evidence")
    audit = json.loads(
        (run_dir / "claim_audit.json").read_text(encoding="utf-8")
    )
    validate_claim_audit(audit)
    return {
        "goal": "G03",
        "run_id": run_id,
        "status": "valid",
        "checksums": len(checksum_lines),
        "stages": len(events),
        "plugins": len(inventory["plugins"]),
        "producer_commit": producer,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command", required=True)
    run_parser = subparsers.add_parser("run")
    run_parser.add_argument("--run-id", default=DEFAULT_RUN_ID)
    validate_parser = subparsers.add_parser("validate")
    validate_parser.add_argument("--run-id", default=DEFAULT_RUN_ID)
    args = parser.parse_args(argv)
    try:
        if args.command == "run":
            print(generate(args.run_id))
        else:
            print(json.dumps(validate(args.run_id), indent=2, sort_keys=True))
        return 0
    except (OSError, RuntimeError, ValueError) as error:
        print(f"G03 FAILED: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
