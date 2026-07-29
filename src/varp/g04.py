"""G04 Memory FPGA RTL clean-room evidence generation and validation."""

from __future__ import annotations

import argparse
import csv
import json
import math
from pathlib import Path
import re
import shutil
import sys
import tempfile
from typing import Any

from varp.doctor import doctor_payload, strict_failures
from varp.g01 import extract_clean_source, git, run_stage, sha256, write_json
from varp.g03 import (
    TOOL_LOCATORS,
    _environment,
    _inputs as g03_inputs,
    parse_checksum_index,
    portable_environment,
    resolve_tool_locator,
    validate_environment,
)


ROOT = Path(__file__).resolve().parents[2]
DEFAULT_RUN_ID = "g04-memory-fpga"
STAGES = (
    "g04_rtl",
    "schema_check",
    "plugin_check",
    "full_python_regression",
)
REQUIRED = {
    "architecture.svg",
    "checksums.sha256",
    "claim_audit.json",
    "command_contract.json",
    "config.resolved.yaml",
    "correctness.json",
    "counters.json",
    "environment.json",
    "git_state.json",
    "manifest.json",
    "metrics.csv",
    "raw_events.csv",
    "report.md",
    "stderr.log",
    "stdout.log",
    "waveform.vcd",
    "waveform_provenance.json",
}
PROHIBITED_CLAIMS = [
    "DRAM timing, row-buffer, refresh, or bandwidth correctness",
    "G05 chip-link latency or reliability",
    "FPGA synthesis, timing closure, resource, power, or thermal results",
    "physical DDR3 or board performance",
    "end-to-end LLM acceleration",
]
RTL_MARKER = (
    "G04_MEMORY_RTL PASS no_loss=1 no_duplicate=1 ordering=1 "
    "backpressure=1 reset_epoch=1 random_requests=32 queue_full=1 "
    "aggregation=1 out_of_range=1 channels=1,2,4 prefetch_reinject=1 "
    "prefetch_stall=1 id_exhaustion=1"
)
RTL_SUCCESS_SUMMARY = (
    "[info] Tests: succeeded 6, failed 0, canceled 0, ignored 0, pending 0"
)
RTL_ALL_PASSED = "[info] All tests passed."
REQUIRED_PLUGIN_CHECKS = {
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
EXPECTED_WAVEFORM_SHA256 = (
    "f3089f1cd2c9f6acfff29eac4b53b293d26a73b9d50144af409913ca60710a7d"
)
REQUIRED_WAVEFORM_SIGNALS = (
    "$timescale 1ps $end",
    "io_request_valid",
    "io_command_payload_internalBurstIndex",
    "io_completion_payload_internalBurstIndex",
    "io_response_valid",
)
COMMAND_CONTRACT = {
    "schema_version": 1,
    "request_v1_mutated": False,
    "demand_id_namespace": "request_id[31] == 0",
    "prefetch_id_namespace": "request_id[31] == 1",
    "prefetch_exhaustion_rule": (
        "allocate through 0xffffffff once, then discard new candidates "
        "without blocking demand; never wrap within an epoch"
    ),
    "command_identity": [
        "epoch",
        "request_id",
        "internal_burst_index",
    ],
    "command_fields": [
        "request",
        "epoch",
        "internal_burst_index",
        "internal_burst_count",
        "address_bytes",
        "length_bytes",
        "operation",
        "traffic_class",
        "channel",
        "rank",
        "bank",
        "row",
        "column",
    ],
    "completion_fields": [
        "request_id",
        "epoch",
        "internal_burst_index",
        "channel",
        "status",
        "flags",
        "error_code",
        "request_data_tag",
    ],
    "response_order": "logical request acceptance order",
    "response_count": "one after all unique internal bursts",
    "status_priority": [
        "ok",
        "canceled_reset",
        "error",
        "crc_error",
    ],
    "channel_rule": "channel of internal burst zero",
    "tag_rule": (
        "identical request-level tag on every completion; retain lowest "
        "internal burst index and merge mismatch as status error code 1 "
        "without overriding crc_error"
    ),
    "reset_rule": (
        "runEpoch changes after reset; older-epoch completions are invalid"
    ),
}


def expected_claim_audit() -> dict[str, Any]:
    return {
        "schema_version": 1,
        "claims": [],
        "build_validation_checks": [
            {
                "id": "G04-B01",
                "status": "supported_rtl_sim_claim",
                "check": (
                    "The recorded bounded SpinalHDL/Verilator suite passes "
                    "the G04 request, burst, mapping, prefetch, reset-epoch, "
                    "and response-reorder functional properties."
                ),
                "evidence": [
                    "raw_events.csv",
                    "correctness.json",
                    "counters.json",
                    "waveform.vcd",
                    "command_contract.json",
                ],
            }
        ],
        "prohibited_claims": PROHIBITED_CLAIMS,
    }


def expected_correctness() -> dict[str, Any]:
    return {
        "all": True,
        "clean_git_archive": True,
        "spinal_verilator_passed": True,
        "no_loss": True,
        "no_duplicate_parent_response": True,
        "acceptance_order_preserved": True,
        "backpressure_stable": True,
        "reset_epoch_isolated": True,
        "random_requests_passed": 32,
        "queue_full_passed": True,
        "channels_passed": [1, 2, 4],
        "prefetch_reinjection_passed": True,
        "prefetch_stall_stability_passed": True,
        "prefetch_id_exhaustion_passed": True,
        "deterministic_aggregation_passed": True,
        "schema_regression_passed": True,
        "plugin_regression_passed": True,
        "full_python_regression_passed": True,
    }


def validate_claim_audit(value: dict[str, Any]) -> None:
    if value != expected_claim_audit():
        raise ValueError("G04 claim boundary is invalid")


def validate_command_contract(value: dict[str, Any]) -> None:
    if value != COMMAND_CONTRACT:
        raise ValueError("G04 command/completion contract is invalid")


def validate_correctness(value: dict[str, Any]) -> None:
    if value != expected_correctness():
        raise ValueError("G04 correctness record is invalid")


def _plugin_expectations(
    clean_source: Path,
) -> tuple[list[dict[str, str]], str, dict[str, int]]:
    plugins = []
    for path in sorted(clean_source.glob("plugins/**/manifest.json")):
        value = json.loads(path.read_text(encoding="utf-8"))
        plugins.append(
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
    plugins.sort(
        key=lambda item: (
            item["kind"],
            item["name"],
            item["api_version"],
            item["implementation_version"],
        )
    )
    fixture_path = (
        clean_source / "plugins/golden/g03_policy_cases.jsonl"
    )
    fixture_items = [
        json.loads(line)
        for line in fixture_path.read_text(encoding="utf-8").splitlines()
    ]
    fixture_counts = {
        kind: sum(item["kind"] == kind for item in fixture_items)
        for kind in ("mapping", "queue", "prefetch", "workload")
    }
    return plugins, sha256(fixture_path), fixture_counts


def validate_plugin_result(
    value: dict[str, Any],
    *,
    expected_plugins: list[dict[str, str]],
    fixture_sha256: str,
    fixture_counts: dict[str, int],
    trace_sha256: str,
) -> None:
    checks = value.get("checks")
    if (
        set(value)
        != {
            "schema_version",
            "status",
            "trace_sha256",
            "golden_cases",
            "fixture_counts",
            "plugins",
            "checks",
        }
        or value.get("schema_version") != 1
        or value.get("status") != "pass"
        or value.get("trace_sha256") != trace_sha256
        or value.get("golden_cases") != len(expected_plugins) + 1
        or value.get("fixture_counts") != fixture_counts
        or value.get("plugins") != expected_plugins
        or not isinstance(checks, dict)
        or set(checks) != REQUIRED_PLUGIN_CHECKS
        or checks.get("rtl_fixture_sha256") != fixture_sha256
        or not all(
            item is True
            for name, item in checks.items()
            if name != "rtl_fixture_sha256"
        )
    ):
        raise ValueError("G04 plugin regression evidence is invalid")


def validate_waveform_evidence(
    waveform: Path,
    provenance: dict[str, Any],
    producer: str,
) -> None:
    waveform_hash = sha256(waveform)
    if waveform_hash != EXPECTED_WAVEFORM_SHA256:
        raise ValueError("G04 waveform differs from producer anchor")
    if provenance != {
        "schema_version": 1,
        "waveform": "waveform.vcd",
        "sha256": EXPECTED_WAVEFORM_SHA256,
        "format": "VCD",
        "timescale": "1ps",
        "simulator": "Verilator",
        "test": (
            "internal bursts preserve RequestV1 and reorder unique completions"
        ),
        "seed": 1025,
        "producer_commit": producer,
    }:
        raise ValueError("G04 waveform provenance is invalid")
    waveform_text = waveform.read_text(encoding="utf-8", errors="strict")
    for signal in REQUIRED_WAVEFORM_SIGNALS:
        if signal not in waveform_text:
            raise ValueError(f"G04 waveform lacks required signal: {signal}")


def validate_rtl_log(log: str) -> int:
    match = re.search(r"Total number of tests run: (\d+)", log)
    if (
        log.count(RTL_MARKER) != 1
        or match is None
        or int(match.group(1)) != 6
        or log.count(RTL_SUCCESS_SUMMARY) != 1
        or log.count(RTL_ALL_PASSED) != 1
        or re.search(r"(?m)(?:\*{3}.*FAILED|\[error\])", log)
        is not None
    ):
        raise ValueError("G04 RTL log does not prove a successful suite")
    return 6


def _inputs(clean_source: Path) -> list[str]:
    fixed = [
        "docs/claim_audits/G04.md",
        "docs/decisions/G04_internal_burst_contract.md",
        "docs/memory_fpga.md",
        "docs/stage_reports/G04.md",
    ]
    paths = sorted(set(g03_inputs(clean_source) + fixed))
    missing = [path for path in paths if not (clean_source / path).is_file()]
    if missing:
        raise ValueError(f"missing G04 inputs: {', '.join(missing)}")
    return paths


def _portable_command(command: list[str]) -> list[str]:
    if not command:
        raise ValueError("G04 stage command is empty")
    executable = Path(command[0])
    python = resolve_tool_locator(TOOL_LOCATORS["python"])
    sbt = resolve_tool_locator(TOOL_LOCATORS["sbt_wrapper"])
    if executable.is_absolute() and executable.resolve() == python.resolve():
        return [TOOL_LOCATORS["python"], *command[1:]]
    resolved = shutil.which(command[0])
    if resolved is not None and Path(resolved).resolve() == sbt.resolve():
        return [TOOL_LOCATORS["sbt_wrapper"], *command[1:]]
    raise ValueError("G04 stage used an unlocked executable")


def _checksums(run_dir: Path) -> None:
    content = "".join(
        f"{sha256(path)}  {path.name}\n"
        for path in sorted(run_dir.iterdir())
        if path.is_file() and path.name != "checksums.sha256"
    )
    (run_dir / "checksums.sha256").write_text(content, encoding="utf-8")


def _report(
    producer: str,
    contract_version: str,
    contract_sha256: str,
    scala_tests: int,
    python_tests: int,
    waveform_sha256: str,
) -> str:
    return f"""# G04 Memory FPGA RTL

Producer commit `{producer}` was exported with `git archive`. The clean source
passed {scala_tests} G04 SpinalHDL/Verilator tests, schema and G03 plugin
regressions, and {python_tests} Python regression tests.

- Contract: `{contract_version}` / `{contract_sha256}`
- Random requests: 32
- Integrated channel counts: 1, 2, 4
- Deterministic waveform seed: 1025 (`0x401`)
- Waveform SHA-256: `{waveform_sha256}`

The functional suite covers no-loss, duplicate suppression, acceptance-order
response release, backpressure, queue full, reset-epoch isolation, deterministic
response aggregation, reserved-ID prefetch stall/reinjection, and ID exhaustion
without wrap.

This is bounded RTL-simulation evidence. It does not claim DRAM timing or
bandwidth, chip-link behavior, synthesis/timing closure, physical hardware
performance, power, thermal behavior, or end-to-end LLM acceleration.
"""


def generate(run_id: str = DEFAULT_RUN_ID) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9_-]+", run_id):
        raise ValueError("run-id may contain only letters, digits, '-' and '_'")
    if git("status", "--short"):
        raise RuntimeError("G04 evidence requires a clean producer worktree")
    producer = git("rev-parse", "HEAD")
    clean_parent = ROOT / "build/g04-clean-room"
    if clean_parent.exists():
        shutil.rmtree(clean_parent)
    clean_source = clean_parent / "source"
    extract_clean_source(producer, clean_source)
    environment = _environment(clean_source)
    python = str(ROOT / ".venv/bin/python")
    stages = [
        run_stage(
            "g04_rtl",
            ["sbt", "testOnly varp.MemoryFpgaSpec"],
            clean_source,
            environment=environment,
        ),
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
            [python, "-m", "unittest", "discover", "-s", "tests", "-v"],
            clean_source,
            environment=environment,
        ),
    ]
    failures = [stage["stage"] for stage in stages if stage["returncode"]]
    if failures:
        raise RuntimeError(
            "clean-room G04 stages failed: " + ", ".join(failures)
        )
    try:
        scala_tests = validate_rtl_log(
            stages[0]["stdout"] + stages[0]["stderr"]
        )
    except ValueError as error:
        raise RuntimeError(str(error)) from error
    python_match = re.search(
        r"Ran (\d+) tests?",
        stages[3]["stdout"] + stages[3]["stderr"],
    )
    if python_match is None:
        raise RuntimeError("G04 test counts could not be parsed")
    python_tests = int(python_match.group(1))
    schema_result = json.loads(stages[1]["stdout"])
    plugin_result = json.loads(stages[2]["stdout"])
    if (
        schema_result.get("status") != "pass"
        or plugin_result.get("status") != "pass"
    ):
        raise RuntimeError("G04 prerequisite regression did not report pass")
    waveform_source = (
        clean_source
        / "build/g04-simWorkspace/MemoryFpgaPipeline/test/wave.vcd"
    )
    if not waveform_source.is_file():
        raise RuntimeError("G04 deterministic waveform is missing")

    run_dir = ROOT / "results/runs" / run_id
    if run_dir.exists():
        shutil.rmtree(run_dir)
    run_dir.mkdir(parents=True)
    shutil.copy2(waveform_source, run_dir / "waveform.vcd")
    shutil.copy2(
        clean_source / "docs/figures/G04_memory_pipeline.svg",
        run_dir / "architecture.svg",
    )

    doctor = doctor_payload()
    doctor["strict_failures"] = strict_failures(doctor)
    if doctor["strict_failures"]:
        raise RuntimeError(
            f"producer strict doctor failures: {doctor['strict_failures']}"
        )
    write_json(run_dir / "environment.json", portable_environment(doctor))
    write_json(
        run_dir / "git_state.json",
        {
            "producer_commit": producer,
            "producer_status": "",
            "clean_source_kind": "git archive",
            "clean_source_commit": producer,
        },
    )
    inputs = [
        {"path": path, "sha256": sha256(clean_source / path)}
        for path in _inputs(clean_source)
    ]
    contract_version = schema_result["contract_version"]
    contract_sha256 = schema_result["contract_sha256"]
    write_json(
        run_dir / "manifest.json",
        {
            "schema_version": 1,
            "goal": "G04",
            "run_id": run_id,
            "producer_commit": producer,
            "contract_version": contract_version,
            "contract_sha256": contract_sha256,
            "clean_source": True,
            "reproduce": f"make g04 G04_RUN_ID={run_id}",
            "inputs": inputs,
            "visualization": "architecture.svg",
            "waveform": "waveform.vcd",
        },
    )
    (run_dir / "config.resolved.yaml").write_text(
        "goal: G04\n"
        f"run_id: {run_id}\n"
        f"contract_version: {contract_version}\n"
        f"contract_sha256: {contract_sha256}\n"
        "queue_policies_tested: [age_aware_fifo, fifo]\n"
        "mapping_policies_tested: [burst_interleaved]\n"
        "prefetch_policies_tested: [none, sequential_next_tile]\n"
        "waveform_queue_policy: fifo\n"
        "waveform_mapping_policy: burst_interleaved\n"
        "waveform_prefetch_policy: none\n"
        "queue_depths_tested: [2, 4, 8]\n"
        "reorder_depths_tested: [2, 4, 8, 64]\n"
        "burst_bytes: 128\n"
        "channels_tested: [1, 2, 4]\n"
        "rtl_seeds: [1025, 1026, 1027, 1028, 1029, 1030, 1041, 1042, 1044]\n"
        "random_seed: 1027\n"
        "waveform_seed: 1025\n"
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
                        _portable_command(stage["command"])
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
                    "classification": "bounded_rtl_or_build_validation",
                }
            )
    write_json(
        run_dir / "counters.json",
        {
            "scala_rtl_tests": scala_tests,
            "python_tests": python_tests,
            "random_requests": 32,
            "channel_configurations": 3,
            "queue_full_cases": 1,
            "reset_epoch_cases": 1,
            "prefetch_reinjection_cases": 1,
            "prefetch_stall_cases": 1,
            "prefetch_id_exhaustion_cases": 1,
            "aggregation_cases": 1,
            "plugins_regressed": len(plugin_result["plugins"]),
        },
    )
    write_json(run_dir / "correctness.json", expected_correctness())
    write_json(run_dir / "command_contract.json", COMMAND_CONTRACT)
    write_json(run_dir / "claim_audit.json", expected_claim_audit())
    waveform_hash = sha256(run_dir / "waveform.vcd")
    if waveform_hash != EXPECTED_WAVEFORM_SHA256:
        raise RuntimeError(
            "G04 deterministic waveform differs from producer anchor"
        )
    write_json(
        run_dir / "waveform_provenance.json",
        {
            "schema_version": 1,
            "waveform": "waveform.vcd",
            "sha256": EXPECTED_WAVEFORM_SHA256,
            "format": "VCD",
            "timescale": "1ps",
            "simulator": "Verilator",
            "test": (
                "internal bursts preserve RequestV1 and reorder unique "
                "completions"
            ),
            "seed": 1025,
            "producer_commit": producer,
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
    report = _report(
        producer,
        contract_version,
        contract_sha256,
        scala_tests,
        python_tests,
        waveform_hash,
    )
    (run_dir / "report.md").write_text(report, encoding="utf-8")
    _checksums(run_dir)

    reports = ROOT / "results/reports"
    figures = ROOT / "results/figures/svg"
    reports.mkdir(parents=True, exist_ok=True)
    figures.mkdir(parents=True, exist_ok=True)
    shutil.copy2(run_dir / "report.md", reports / "G04_memory_fpga_report.md")
    shutil.copy2(
        run_dir / "architecture.svg",
        figures / "G04_memory_pipeline.svg",
    )
    return run_dir


def _section(log: str, stage: str) -> str:
    marker = f"===== {stage} =====\n"
    start = log.find(marker)
    if start < 0 or log.count(marker) != 1:
        raise ValueError("G04 stage log framing is invalid")
    start += len(marker)
    later = [
        log.find(f"===== {other} =====\n", start)
        for other in STAGES
        if log.find(f"===== {other} =====\n", start) >= 0
    ]
    end = min(later) if later else len(log)
    return log[start:end]


def validate(run_id: str = DEFAULT_RUN_ID) -> dict[str, Any]:
    run_dir = ROOT / "results/runs" / run_id
    if not run_dir.is_dir():
        raise ValueError(f"run does not exist: {run_dir}")
    names = {path.name for path in run_dir.iterdir() if path.is_file()}
    if names != REQUIRED:
        raise ValueError(
            "G04 evidence file set mismatch: "
            f"missing={sorted(REQUIRED - names)} "
            f"extra={sorted(names - REQUIRED)}"
        )
    checksum_lines = (
        run_dir / "checksums.sha256"
    ).read_text(encoding="utf-8").splitlines()
    records = parse_checksum_index(
        checksum_lines, REQUIRED - {"checksums.sha256"}
    )
    for expected, relative in records:
        if sha256(run_dir / relative) != expected:
            raise ValueError(f"checksum mismatch: {relative}")

    manifest = json.loads(
        (run_dir / "manifest.json").read_text(encoding="utf-8")
    )
    producer = manifest.get("producer_commit")
    if not isinstance(producer, str) or re.fullmatch(
        r"[0-9a-f]{40}", producer
    ) is None:
        raise ValueError("G04 producer provenance is invalid")
    git_state = json.loads(
        (run_dir / "git_state.json").read_text(encoding="utf-8")
    )
    if git_state != {
        "producer_commit": producer,
        "producer_status": "",
        "clean_source_kind": "git archive",
        "clean_source_commit": producer,
    }:
        raise ValueError("G04 git provenance is inconsistent")

    with tempfile.TemporaryDirectory(
        prefix="varp-g04-validate-"
    ) as temporary:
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
        generated = (
            clean_source / "src/varp/generated_contract.py"
        ).read_text(encoding="utf-8")
        version_match = re.search(
            r"^SCHEMA_VERSION = '([^']+)'$", generated, re.MULTILINE
        )
        sha_match = re.search(
            r"^CONTRACT_SHA256 = '([0-9a-f]{64})'$",
            generated,
            re.MULTILINE,
        )
        if version_match is None or sha_match is None:
            raise ValueError("G04 producer contract identity is invalid")
        source_figure_hash = sha256(
            clean_source / "docs/figures/G04_memory_pipeline.svg"
        )
        expected_plugins, fixture_sha256, fixture_counts = (
            _plugin_expectations(clean_source)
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
            or re.fullmatch(
                r"[0-9a-f]{64}", expected_trace_sha256
            )
            is None
        ):
            raise ValueError("G04 plugin trace could not be recomputed")
        rtl_replay = run_stage(
            "replay_g04_rtl",
            ["sbt", "testOnly varp.MemoryFpgaSpec"],
            clean_source,
            environment=_environment(clean_source),
        )
        if rtl_replay["returncode"] != 0:
            raise ValueError("G04 producer RTL replay failed")
        validate_rtl_log(rtl_replay["stdout"] + rtl_replay["stderr"])
        replay_waveform = (
            clean_source
            / "build/g04-simWorkspace/MemoryFpgaPipeline/test/wave.vcd"
        )
        if (
            not replay_waveform.is_file()
            or sha256(replay_waveform) != EXPECTED_WAVEFORM_SHA256
        ):
            raise ValueError("G04 producer RTL replay waveform differs")

    expected_manifest = {
        "schema_version": 1,
        "goal": "G04",
        "run_id": run_id,
        "producer_commit": producer,
        "contract_version": version_match.group(1),
        "contract_sha256": sha_match.group(1),
        "clean_source": True,
        "reproduce": f"make g04 G04_RUN_ID={run_id}",
        "inputs": expected_inputs,
        "visualization": "architecture.svg",
        "waveform": "waveform.vcd",
    }
    if manifest != expected_manifest:
        raise ValueError("G04 manifest identity or input closure is invalid")
    if sha256(run_dir / "architecture.svg") != source_figure_hash:
        raise ValueError("G04 architecture figure differs from producer")

    environment = json.loads(
        (run_dir / "environment.json").read_text(encoding="utf-8")
    )
    validate_environment(environment, producer_lock)
    with (run_dir / "raw_events.csv").open(
        newline="", encoding="utf-8"
    ) as stream:
        event_reader = csv.DictReader(stream)
        events = list(event_reader)
    if (
        event_reader.fieldnames
        != ["stage", "returncode", "duration_ms", "command"]
        or tuple(event["stage"] for event in events) != STAGES
        or any(int(event["returncode"]) != 0 for event in events)
    ):
        raise ValueError("G04 clean-room events are invalid")
    expected_commands = [
        [TOOL_LOCATORS["sbt_wrapper"], "testOnly varp.MemoryFpgaSpec"],
        [TOOL_LOCATORS["python"], "-m", "varp.schema_check"],
        [TOOL_LOCATORS["python"], "-m", "varp.plugin_check"],
        [
            TOOL_LOCATORS["python"],
            "-m",
            "unittest",
            "discover",
            "-s",
            "tests",
            "-v",
        ],
    ]
    commands = []
    for event in events:
        try:
            duration = float(event["duration_ms"])
            command = json.loads(event["command"])
        except (TypeError, ValueError, json.JSONDecodeError) as error:
            raise ValueError("G04 event payload is invalid") from error
        if (
            not math.isfinite(duration)
            or duration < 0
            or not isinstance(command, list)
            or not all(isinstance(item, str) for item in command)
        ):
            raise ValueError("G04 event payload is invalid")
        commands.append(command)
    if commands != expected_commands:
        raise ValueError("G04 command provenance is invalid")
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
                "classification": "bounded_rtl_or_build_validation",
            }
            for event, metric in zip(events, metrics, strict=True)
        )
    ):
        raise ValueError("G04 metrics do not match raw events")

    stdout = (run_dir / "stdout.log").read_text(encoding="utf-8")
    stderr = (run_dir / "stderr.log").read_text(encoding="utf-8")
    stdout_sections = {stage: _section(stdout, stage) for stage in STAGES}
    for stage in STAGES:
        _section(stderr, stage)
    scala_tests = validate_rtl_log(
        stdout_sections["g04_rtl"] + _section(stderr, "g04_rtl")
    )
    python_match = re.search(
        r"Ran (\d+) tests?", stdout_sections["full_python_regression"]
        + _section(stderr, "full_python_regression")
    )
    if (
        scala_tests != 6
        or python_match is None
        or "\nOK\n" not in _section(stderr, "full_python_regression")
    ):
        raise ValueError("G04 recorded test evidence is invalid")
    python_tests = int(python_match.group(1))
    schema_result = json.loads(stdout_sections["schema_check"])
    plugin_result = json.loads(stdout_sections["plugin_check"])
    if (
        schema_result.get("status") != "pass"
        or schema_result.get("contract_version") != version_match.group(1)
        or schema_result.get("contract_sha256") != sha_match.group(1)
    ):
        raise ValueError("G04 prerequisite regression evidence is invalid")
    validate_plugin_result(
        plugin_result,
        expected_plugins=expected_plugins,
        fixture_sha256=fixture_sha256,
        fixture_counts=fixture_counts,
        trace_sha256=expected_trace_sha256,
    )

    counters = json.loads(
        (run_dir / "counters.json").read_text(encoding="utf-8")
    )
    expected_counters = {
        "scala_rtl_tests": 6,
        "python_tests": python_tests,
        "random_requests": 32,
        "channel_configurations": 3,
        "queue_full_cases": 1,
        "reset_epoch_cases": 1,
        "prefetch_reinjection_cases": 1,
        "prefetch_stall_cases": 1,
        "prefetch_id_exhaustion_cases": 1,
        "aggregation_cases": 1,
        "plugins_regressed": 11,
    }
    if counters != expected_counters:
        raise ValueError("G04 counters are invalid")
    validate_correctness(
        json.loads(
            (run_dir / "correctness.json").read_text(encoding="utf-8")
        )
    )
    validate_command_contract(
        json.loads(
            (run_dir / "command_contract.json").read_text(encoding="utf-8")
        )
    )
    validate_claim_audit(
        json.loads(
            (run_dir / "claim_audit.json").read_text(encoding="utf-8")
        )
    )

    expected_config = (
        "goal: G04\n"
        f"run_id: {run_id}\n"
        f"contract_version: {version_match.group(1)}\n"
        f"contract_sha256: {sha_match.group(1)}\n"
        "queue_policies_tested: [age_aware_fifo, fifo]\n"
        "mapping_policies_tested: [burst_interleaved]\n"
        "prefetch_policies_tested: [none, sequential_next_tile]\n"
        "waveform_queue_policy: fifo\n"
        "waveform_mapping_policy: burst_interleaved\n"
        "waveform_prefetch_policy: none\n"
        "queue_depths_tested: [2, 4, 8]\n"
        "reorder_depths_tested: [2, 4, 8, 64]\n"
        "burst_bytes: 128\n"
        "channels_tested: [1, 2, 4]\n"
        "rtl_seeds: [1025, 1026, 1027, 1028, 1029, 1030, 1041, 1042, 1044]\n"
        "random_seed: 1027\n"
        "waveform_seed: 1025\n"
        "source: git_archive\n"
    )
    if (
        run_dir / "config.resolved.yaml"
    ).read_text(encoding="utf-8") != expected_config:
        raise ValueError("G04 resolved config is invalid")

    waveform = run_dir / "waveform.vcd"
    waveform_hash = sha256(waveform)
    waveform_provenance = json.loads(
        (run_dir / "waveform_provenance.json").read_text(encoding="utf-8")
    )
    validate_waveform_evidence(waveform, waveform_provenance, producer)

    expected_report = _report(
        producer,
        version_match.group(1),
        sha_match.group(1),
        6,
        python_tests,
        waveform_hash,
    )
    if (run_dir / "report.md").read_text(encoding="utf-8") != expected_report:
        raise ValueError("G04 report is inconsistent with evidence")
    return {
        "goal": "G04",
        "run_id": run_id,
        "status": "valid",
        "checksums": len(checksum_lines),
        "stages": len(events),
        "scala_rtl_tests": 6,
        "python_tests": python_tests,
        "inputs": len(expected_inputs),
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
        print(f"G04 FAILED: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
