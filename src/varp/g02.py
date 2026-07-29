"""G02 architecture/schema-lock evidence generation and validation."""

from __future__ import annotations

import argparse
import csv
import json
import os
from pathlib import Path
import re
import shutil
import sys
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
DEFAULT_RUN_ID = "g02-architecture-lock"
STAGES = ("schema_check", "full_python_regression", "generated_fresh")
REQUIRED = {
    "architecture.svg",
    "checksums.sha256",
    "claim_audit.json",
    "config.resolved.yaml",
    "correctness.json",
    "counters.json",
    "environment.json",
    "git_state.json",
    "manifest.json",
    "metrics.csv",
    "raw_events.csv",
    "report.md",
    "schema_parity.json",
    "stderr.log",
    "stdout.log",
}
INPUTS = (
    "schemas/index.json",
    "schemas/request.schema.json",
    "schemas/response.schema.json",
    "schemas/experiment.schema.json",
    "schemas/experiment_plan.schema.json",
    "schemas/raw_event.schema.json",
    "schemas/metrics.schema.json",
    "schemas/clock.schema.json",
    "schemas/plugins.schema.json",
    "scripts/generate_contract.py",
    "architecture.md",
    "docs/figures/G02_architecture.svg",
    "configs/examples/g02_reference.json",
)
PROHIBITED_CLAIMS = {
    "policy or memory RTL functional correctness",
    "DRAM timing or bandwidth correctness",
    "physical FPGA, link, DDR3, power, or thermal performance",
    "end-to-end ONNX or mobile LLM acceleration",
}


def validate_provenance(
    manifest: dict[str, Any],
    git_state: dict[str, Any],
    audit: dict[str, Any],
) -> str:
    producer = manifest.get("producer_commit")
    if not isinstance(producer, str) or re.fullmatch(r"[0-9a-f]{40}", producer) is None:
        raise ValueError("G02 manifest producer commit is invalid")
    if manifest.get("clean_source") is not True:
        raise ValueError("G02 manifest must record a clean source")
    if git_state != {
        "producer_commit": producer,
        "producer_status": "",
        "clean_source_kind": "git archive",
        "clean_source_commit": producer,
    }:
        raise ValueError("G02 git provenance fields are inconsistent")
    if audit.get("claims") != []:
        raise ValueError("G02 must not make a scientific result claim")
    if set(audit.get("prohibited_claims", [])) != PROHIBITED_CLAIMS:
        raise ValueError("G02 prohibited-claim boundary is incomplete")
    checks = audit.get("build_validation_checks", [])
    if (
        len(checks) != 1
        or checks[0].get("id") != "G02-B01"
        or checks[0].get("status") != "supported_build_claim"
    ):
        raise ValueError("G02 build-validation audit is incomplete")
    return producer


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


def _checksums(run_dir: Path) -> None:
    paths = sorted(
        path
        for path in run_dir.iterdir()
        if path.is_file() and path.name != "checksums.sha256"
    )
    content = "".join(f"{sha256(path)}  {path.name}\n" for path in paths)
    (run_dir / "checksums.sha256").write_text(content, encoding="utf-8")


def generate(run_id: str = DEFAULT_RUN_ID) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9_-]+", run_id):
        raise ValueError("run-id may contain only letters, digits, '-' and '_'")
    if git("status", "--short"):
        raise RuntimeError("G02 evidence requires a clean producer worktree")
    commit = git("rev-parse", "HEAD")
    clean_parent = ROOT / "build/g02-clean-room"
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
        run_stage(
            "generated_fresh",
            [python, "scripts/generate_contract.py", "--check"],
            clean_source,
            environment=environment,
        ),
    ]
    failures = [stage for stage in stages if stage["returncode"] != 0]
    if failures:
        names = ", ".join(stage["stage"] for stage in failures)
        raise RuntimeError(f"clean-room G02 stages failed: {names}")
    parity = json.loads(stages[0]["stdout"])
    if parity.get("status") != "pass":
        raise RuntimeError("cross-language parity did not pass")
    if parity.get("contract_sha256") != CONTRACT_SHA256:
        raise RuntimeError("parity fingerprint differs from generated binding")
    test_count_match = re.search(
        r"Ran (\d+) tests?", stages[1]["stdout"] + stages[1]["stderr"]
    )
    if test_count_match is None:
        raise RuntimeError("could not parse clean-room Python test count")
    python_tests = int(test_count_match.group(1))

    run_dir = ROOT / "results/runs" / run_id
    if run_dir.exists():
        shutil.rmtree(run_dir)
    run_dir.mkdir(parents=True)
    shutil.copy2(
        ROOT / "docs/figures/G02_architecture.svg",
        run_dir / "architecture.svg",
    )
    write_json(run_dir / "schema_parity.json", parity)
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
        {"path": relative, "sha256": sha256(clean_source / relative)}
        for relative in INPUTS
    ]
    write_json(
        run_dir / "manifest.json",
        {
            "schema_version": 1,
            "goal": "G02",
            "run_id": run_id,
            "producer_commit": commit,
            "contract_version": SCHEMA_VERSION,
            "contract_sha256": CONTRACT_SHA256,
            "clean_source": True,
            "reproduce": f"make g02 G02_RUN_ID={run_id}",
            "inputs": inputs,
            "visualization": "architecture.svg",
        },
    )
    (run_dir / "config.resolved.yaml").write_text(
        "goal: G02\n"
        f"run_id: {run_id}\n"
        f"contract_version: {SCHEMA_VERSION}\n"
        f"contract_sha256: {CONTRACT_SHA256}\n"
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
                    "classification": "build_validation",
                }
            )
    write_json(
        run_dir / "counters.json",
        {
            "canonical_schemas": 8,
            "languages_compared": 3,
            "python_tests": python_tests,
            "request_bits": 256,
            "response_bits": 256,
            "request_fields": parity["field_counts"]["request"],
            "response_fields": parity["field_counts"]["response"],
            "metric_registry_entries": parity["field_counts"]["metrics"],
        },
    )
    write_json(
        run_dir / "correctness.json",
        {
            "all": True,
            "clean_git_archive": True,
            "codegen_fresh": parity["checks"]["codegen_fresh"],
            "python_semantics": parity["checks"]["python_tests"],
            "cpp_compiled": parity["checks"]["cpp_compiled"],
            "scala_compiled": parity["checks"]["scala_compiled"],
            "packed_bytes_equal": parity["checks"]["packed_bytes_equal"],
            "full_python_regression": True,
            "architecture_asset_valid": True,
        },
    )
    write_json(
        run_dir / "claim_audit.json",
        {
            "schema_version": 1,
            "claims": [],
            "build_validation_checks": [
                {
                    "id": "G02-B01",
                    "status": "supported_build_claim",
                    "check": (
                        "The locked G02 schemas generate fresh Python, C++, "
                        "and Scala bindings with identical compiled golden "
                        "records on the recorded host."
                    ),
                    "evidence": [
                        "schema_parity.json",
                        "raw_events.csv",
                        "correctness.json",
                        "architecture.svg",
                    ],
                }
            ],
            "prohibited_claims": sorted(PROHIBITED_CLAIMS),
        },
    )
    stdout = "".join(
        f"===== {stage['stage']} =====\n{stage['stdout']}"
        for stage in stages
    )
    stderr = "".join(
        f"===== {stage['stage']} =====\n{stage['stderr']}"
        for stage in stages
    )
    (run_dir / "stdout.log").write_text(stdout, encoding="utf-8")
    (run_dir / "stderr.log").write_text(stderr, encoding="utf-8")
    report = f"""# G02 architecture and schema lock

Producer commit `{commit}` was exported with `git archive`. The clean source
passed generated-file freshness, {python_tests} Python tests, compiled C++ validation,
compiled Scala validation, and byte-for-byte parity across all three bindings.

- Contract version: `{SCHEMA_VERSION}`
- Contract SHA-256: `{CONTRACT_SHA256}`
- Canonical schemas: 8
- Request/response encoding: 256 bits each, little-endian
- Metric registry entries: {parity["field_counts"]["metrics"]}

The architecture diagram is retained as `architecture.svg`. This is a build
and contract-validation result, not a hardware performance result. G02 does not
claim policy/RTL correctness, DRAM timing or bandwidth, or physical behavior.
"""
    (run_dir / "report.md").write_text(report, encoding="utf-8")
    _checksums(run_dir)
    reports = ROOT / "results/reports"
    figures = ROOT / "results/figures/svg"
    reports.mkdir(parents=True, exist_ok=True)
    figures.mkdir(parents=True, exist_ok=True)
    shutil.copy2(run_dir / "report.md", reports / "G02_architecture_report.md")
    shutil.copy2(run_dir / "architecture.svg", figures / "G02_architecture.svg")
    return run_dir


def validate(run_id: str = DEFAULT_RUN_ID) -> dict[str, Any]:
    run_dir = ROOT / "results/runs" / run_id
    if not run_dir.is_dir():
        raise ValueError(f"run does not exist: {run_dir}")
    names = {path.name for path in run_dir.iterdir() if path.is_file()}
    missing = sorted(REQUIRED - names)
    if missing:
        raise ValueError(f"missing G02 evidence: {', '.join(missing)}")
    checksum_lines = (
        run_dir / "checksums.sha256"
    ).read_text(encoding="utf-8").splitlines()
    for line in checksum_lines:
        expected, relative = line.split("  ", 1)
        if sha256(run_dir / relative) != expected:
            raise ValueError(f"checksum mismatch: {relative}")
    with (run_dir / "raw_events.csv").open(
        newline="", encoding="utf-8"
    ) as stream:
        events = list(csv.DictReader(stream))
    if tuple(event["stage"] for event in events) != STAGES:
        raise ValueError("G02 clean-room stage sequence mismatch")
    if any(int(event["returncode"]) != 0 for event in events):
        raise ValueError("G02 raw event contains a failure")
    parity = json.loads(
        (run_dir / "schema_parity.json").read_text(encoding="utf-8")
    )
    manifest = json.loads(
        (run_dir / "manifest.json").read_text(encoding="utf-8")
    )
    evidence_contract_sha = manifest.get("contract_sha256")
    if (
        parity.get("status") != "pass"
        or not isinstance(evidence_contract_sha, str)
        or re.fullmatch(r"[0-9a-f]{64}", evidence_contract_sha) is None
        or parity.get("contract_sha256") != evidence_contract_sha
        or len(parity.get("languages", [])) != 3
    ):
        raise ValueError("G02 cross-language parity is invalid")
    if len({record["request_hex"] for record in parity["languages"]}) != 1:
        raise ValueError("G02 request packing differs across languages")
    if (
        len(
            {
                record["boundary_request_hex"]
                for record in parity["languages"]
            }
        )
        != 1
    ):
        raise ValueError("G02 boundary request packing differs across languages")
    if len({record["response_hex"] for record in parity["languages"]}) != 1:
        raise ValueError("G02 response packing differs across languages")
    correctness = json.loads(
        (run_dir / "correctness.json").read_text(encoding="utf-8")
    )
    if not correctness.get("all") or not all(
        value for name, value in correctness.items() if name != "all"
    ):
        raise ValueError("G02 correctness gate failed")
    git_state = json.loads(
        (run_dir / "git_state.json").read_text(encoding="utf-8")
    )
    audit = json.loads(
        (run_dir / "claim_audit.json").read_text(encoding="utf-8")
    )
    producer_commit = validate_provenance(manifest, git_state, audit)
    for source in manifest["inputs"]:
        if (
            git_blob_sha256(producer_commit, source["path"])
            != source["sha256"]
        ):
            raise ValueError(f"G02 input hash mismatch: {source['path']}")
    visual_source = next(
        source
        for source in manifest["inputs"]
        if source["path"] == "docs/figures/G02_architecture.svg"
    )
    if sha256(run_dir / "architecture.svg") != visual_source["sha256"]:
        raise ValueError("G02 architecture visualization mismatch")
    return {
        "goal": "G02",
        "run_id": run_id,
        "status": "valid",
        "checksums": len(checksum_lines),
        "stages": len(events),
        "contract_sha256": evidence_contract_sha,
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
        print(f"G02 FAILED: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
