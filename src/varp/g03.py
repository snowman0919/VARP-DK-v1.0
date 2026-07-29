"""G03 policy-plugin SDK evidence generation and validation."""

from __future__ import annotations

import argparse
import csv
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
from typing import Any

from varp.doctor import doctor_payload, strict_failures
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
        "build.sbt",
        "architecture.md",
        "schemas/index.json",
        "schemas/experiment.schema.json",
        "schemas/plugins.schema.json",
        "configs/examples/g02_reference.json",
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
        for root in ("plugins", "src/varp/plugins")
        for path in (clean_source / root).glob("**/*")
        if path.is_file() and "__pycache__" not in path.parts
    ]
    discovered.extend(
        str(path.relative_to(clean_source))
        for path in (clean_source / "schemas").glob("*.json")
    )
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
                    "command": json.dumps(stage["command"]),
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
        {
            "all": True,
            "clean_git_archive": True,
            "schema_check": True,
            "inventory_fresh": plugin_result["checks"]["inventory_fresh"],
            "python_scala_trace_equal": plugin_result["checks"][
                "trace_equal"
            ],
            "verilator_passed": plugin_result["checks"][
                "verilator_passed"
            ],
            "documented_example_discovered": plugin_result["checks"][
                "documented_example_discovered"
            ],
            "plugin_local_scala": plugin_result["checks"][
                "documented_example_scala_is_plugin_local"
            ],
            "full_python_regression": True,
        },
    )
    write_json(
        run_dir / "claim_audit.json",
        {
            "schema_version": 1,
            "claims": [],
            "build_validation_checks": [
                {
                    "id": "G03-B01",
                    "status": "supported_build_claim",
                    "check": (
                        "Filesystem manifests resolve identical Python and "
                        "Scala model traces, and the documented local plugin "
                        "is compiled without a registry name switch."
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
                        "The recorded mapping vectors and bounded queue/"
                        "prefetch properties pass SpinalHDL Verilator tests."
                    ),
                    "evidence": [
                        "policy_cases.jsonl",
                        "policy_cases.sha256",
                        "rtl_parity.json",
                    ],
                },
            ],
            "prohibited_claims": sorted(PROHIBITED_CLAIMS),
        },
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
        events = list(csv.DictReader(stream))
    if tuple(event["stage"] for event in events) != STAGES:
        raise ValueError("G03 clean-room stage sequence mismatch")
    if any(int(event["returncode"]) for event in events):
        raise ValueError("G03 raw event contains a failure")
    correctness = json.loads(
        (run_dir / "correctness.json").read_text(encoding="utf-8")
    )
    if not correctness.get("all") or not all(
        value for name, value in correctness.items() if name != "all"
    ):
        raise ValueError("G03 correctness gate failed")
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
    audit = json.loads(
        (run_dir / "claim_audit.json").read_text(encoding="utf-8")
    )
    build_checks = audit.get("build_validation_checks", [])
    if (
        audit.get("claims") != []
        or set(audit.get("prohibited_claims", [])) != PROHIBITED_CLAIMS
        or [check.get("id") for check in build_checks]
        != ["G03-B01", "G03-B02"]
        or any(
            check.get("status")
            not in {"supported_build_claim", "supported_rtl_sim_claim"}
            for check in build_checks
        )
    ):
        raise ValueError("G03 claim boundary is invalid")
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
