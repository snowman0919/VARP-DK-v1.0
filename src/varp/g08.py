"""G08 clean-commit evidence production and independent replay validation."""

from __future__ import annotations

import argparse
from copy import deepcopy
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tempfile
from typing import Any, Callable

from varp.workbench import (
    CancellationToken,
    ERROR_MAP,
    ProducerContext,
    RUN_FILES,
    Workbench,
    WorkbenchError,
)
from varp.workbench_support import (
    G08_CONTRACT_SHA256,
    G08_CONTRACT_VERSION,
    REQUEST_CONTRACT_SHA256,
    REQUEST_CONTRACT_VERSION,
    canonical_json,
    checksum_lines,
    git,
    producer_commit,
    project_relative_path,
    require_clean_source,
    sha256_bytes,
    sha256_file,
    source_inputs,
    strict_json_bytes,
    write_atomic,
    write_canonical,
)


ROOT = Path(__file__).resolve().parents[2]
EVIDENCE_RELATIVE = Path("results/runs/g08-cli-workbench")
CONFIG_RELATIVE = Path("configs/examples/g08_reference.json")
PLAN_RELATIVE = Path("configs/experiments/g08_cli_sweep.json")
RUN_ID = "g08-reference"
COMPARE_RUN_ID = "g08-compare"
SUCCESS_COMMANDS = (
    "doctor",
    "inspect",
    "run",
    "sweep",
    "validate",
    "compare",
    "report",
    "evidence",
    "reproduce",
)
ERROR_CASES = (
    "usage",
    "duplicate_key",
    "nan",
    "schema",
    "plugin",
    "unsupported_geometry",
    "invalid_id",
    "collision",
    "corrupted_trace",
    "corrupted_checksum",
    "compare_arity",
    "existing_evidence_destination",
    "cancellation",
    "reproduction_mismatch",
)
TOP_FILES = {
    "checksums.sha256",
    "claim_audit.md",
    "clean_source_manifest.json",
    "commands/errors.jsonl",
    "commands/success.jsonl",
    "environment.json",
    "matrix.json",
    "report.md",
}
TOP_DIRECTORIES = {
    "workbench_export",
    "workbench_run",
    "workbench_sweep",
}
SUCCESS_RESULT_FIELDS = {
    "doctor": {
        "schema_version",
        "command",
        "status",
        "strict_doctor",
        "writable_result_root",
        "g08_contract_version",
        "g08_contract_sha256",
        "request_contract_version",
        "request_contract_sha256",
        "plugins",
    },
    "inspect": {
        "schema_version",
        "command",
        "status",
        "config_input_sha256",
        "config_sha256",
        "resolved_config",
        "plugins",
        "workload_profile",
        "counts",
        "run_inventory",
        "excluded_claims",
    },
    "run": {
        "schema_version",
        "command",
        "status",
        "run_id",
        "root",
        "manifest_sha256",
        "idempotent",
    },
    "sweep": {
        "schema_version",
        "command",
        "status",
        "sweep_id",
        "plan_sha256",
        "total",
        "pending",
        "running",
        "invalid_config",
        "execution_failed",
        "canceled",
        "succeeded",
        "skipped",
        "root",
        "current_version",
        "resumed",
    },
    "validate": {
        "schema_version",
        "command",
        "status",
        "target_kind",
        "identity",
        "checks",
        "valid",
    },
    "compare": {
        "schema_version",
        "command",
        "status",
        "run_ids",
        "columns",
        "rows",
        "deltas",
    },
    "report": {
        "schema_version",
        "command",
        "status",
        "run_id",
        "report_sha256",
        "output",
    },
    "evidence": {
        "schema_version",
        "command",
        "status",
        "run_id",
        "output",
        "export_manifest_sha256",
        "checksum_entries",
        "exported",
    },
    "reproduce": {
        "schema_version",
        "command",
        "status",
        "run_id",
        "producer_commit",
        "compared_paths",
        "reproduced",
    },
}
SUCCESS_SCHEMA_VERSIONS = {
    "doctor": "varp.workbench.doctor.v1",
    "inspect": "varp.workbench.inspect.v1",
    "run": "varp.workbench.run-result.v1",
    "sweep": "varp.workbench.sweep.v1",
    "validate": "varp.workbench.validate.v1",
    "compare": "varp.workbench.compare.v1",
    "report": "varp.workbench.report.v1",
    "evidence": "varp.workbench.evidence.v1",
    "reproduce": "varp.workbench.reproduce.v1",
}
ERROR_SURFACES = {
    "usage": "cli",
    "duplicate_key": "cli",
    "nan": "cli",
    "schema": "api",
    "plugin": "api",
    "unsupported_geometry": "api",
    "invalid_id": "cli",
    "collision": "api",
    "corrupted_trace": "cli",
    "corrupted_checksum": "cli",
    "compare_arity": "cli",
    "existing_evidence_destination": "api",
    "cancellation": "api",
    "reproduction_mismatch": "cli",
}


def _normalize(value: Any, root: Path) -> Any:
    if isinstance(value, dict):
        return {
            key: _normalize(item, root)
            for key, item in sorted(value.items())
        }
    if isinstance(value, list):
        return [_normalize(item, root) for item in value]
    if isinstance(value, str):
        root_text = str(root.resolve())
        return value.replace(root_text, "$PROJECT")
    return value


def _all_regular_files(root: Path) -> list[str]:
    files: list[str] = []
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise ValueError("evidence contains a symbolic link")
        if path.is_file():
            files.append(path.relative_to(root).as_posix())
        elif not path.is_dir():
            raise ValueError("evidence contains a nonregular entry")
    return files


def _write_recursive_checksums(root: Path) -> None:
    covered = [
        relative
        for relative in _all_regular_files(root)
        if relative != "checksums.sha256"
    ]
    write_atomic(root / "checksums.sha256", checksum_lines(root, covered))


def _verify_recursive_checksums(root: Path) -> int:
    lines = (root / "checksums.sha256").read_text(
        encoding="utf-8"
    ).splitlines()
    expected = [
        relative
        for relative in _all_regular_files(root)
        if relative != "checksums.sha256"
    ]
    observed: list[str] = []
    for line in lines:
        match = re.fullmatch(r"([0-9a-f]{64})  (.+)", line)
        if match is None:
            raise ValueError("malformed G08 checksum line")
        digest, relative = match.groups()
        observed.append(relative)
        if sha256_file(root / relative) != digest:
            raise ValueError(f"G08 checksum mismatch: {relative}")
    if observed != expected:
        raise ValueError("G08 recursive checksum inventory mismatch")
    return len(observed)


def _jsonl(path: Path) -> list[dict[str, Any]]:
    rows = [
        strict_json_bytes(line + b"\n")
        for line in path.read_bytes().splitlines()
    ]
    if b"".join(canonical_json(row) for row in rows) != path.read_bytes():
        raise ValueError(f"noncanonical JSONL: {path.name}")
    return rows


def _run_cli(
    root: Path,
    python: Path,
    arguments: list[str],
) -> tuple[int, dict[str, Any]]:
    process = subprocess.run(
        [str(python), "-m", "varp.cli", *arguments],
        cwd=root,
        env={**os.environ, "PYTHONPATH": str(root / "src")},
        text=True,
        capture_output=True,
        check=False,
    )
    payload_text = process.stdout if process.returncode == 0 else process.stderr
    try:
        payload = strict_json_bytes(payload_text.encode("utf-8"))
    except Exception as error:
        raise ValueError(
            f"CLI did not return one canonical object: {arguments[0]}"
        ) from error
    if canonical_json(payload).decode("utf-8") != payload_text:
        raise ValueError("CLI JSON output is not canonical")
    return process.returncode, payload


def _success_row(
    name: str,
    surface: str,
    result: dict[str, Any],
    root: Path,
) -> dict[str, Any]:
    if (
        result.get("command") != name
        or result.get("status") != "success"
        or not isinstance(result.get("schema_version"), str)
    ):
        raise ValueError(f"invalid successful {surface} {name} result")
    return {
        "schema_version": "varp.g08.command-success.v1",
        "name": name,
        "surface": surface,
        "result": _normalize(result, root),
    }


def _expected_error_envelopes() -> dict[str, dict[str, Any]]:
    duplicate = "results/workbench/fixtures/duplicate.json"
    nan = "results/workbench/fixtures/nan.json"
    corrupt_trace = "results/workbench/fixtures/corrupt-trace"
    corrupt_checksum = "results/workbench/fixtures/corrupt-checksum"
    api_export = "results/workbench/exports/g08-reference-api"

    def envelope(
        command: str,
        stage: str,
        code: str,
        message: str,
        rerun: list[str],
    ) -> dict[str, Any]:
        return {
            "schema_version": "varp.workbench.error.v1",
            "status": "error",
            "command": command,
            "stage": stage,
            "error_code": code,
            "message": message,
            "log": None,
            "rerun": rerun,
        }

    return {
        "usage": envelope(
            "doctor",
            "parse",
            "CLI_USAGE",
            "invalid command line",
            ["python", "-m", "varp.cli", "doctor"],
        ),
        "duplicate_key": envelope(
            "inspect",
            "config",
            "CONFIG_PARSE",
            "duplicate JSON key: x",
            ["python", "-m", "varp.cli", "inspect", duplicate],
        ),
        "nan": envelope(
            "inspect",
            "config",
            "CONFIG_PARSE",
            "non-finite JSON number: NaN",
            ["python", "-m", "varp.cli", "inspect", nan],
        ),
        "schema": envelope(
            "inspect",
            "config",
            "CONFIG_SCHEMA",
            "$.links.count: value 'bad' is not in the enum",
            ["python", "-m", "varp.cli", "inspect", "CONFIG"],
        ),
        "plugin": envelope(
            "inspect",
            "config",
            "CONFIG_PLUGIN",
            "unknown plugin queue/missing/1.0.0/1.0.0",
            ["python", "-m", "varp.cli", "inspect", "CONFIG"],
        ),
        "unsupported_geometry": envelope(
            "inspect",
            "config",
            "CONFIG_UNSUPPORTED",
            "G08 accepts only locked G07 projection profiles",
            ["python", "-m", "varp.cli", "inspect", "CONFIG"],
        ),
        "invalid_id": envelope(
            "run",
            "parse",
            "RUN_ID_INVALID",
            "run ID does not match the locked grammar",
            [
                "python",
                "-m",
                "varp.cli",
                "run",
                str(CONFIG_RELATIVE),
                "--run-id",
                "bad/id",
            ],
        ),
        "collision": envelope(
            "run",
            "source",
            "RUN_ID_COLLISION",
            f"run ID {RUN_ID} is bound to another invocation",
            [
                "python",
                "-m",
                "varp.cli",
                "run",
                "CONFIG",
                "--run-id",
                RUN_ID,
            ],
        ),
        "corrupted_trace": envelope(
            "validate",
            "validate",
            "MANIFEST_MISMATCH",
            "trace payload tag mismatch",
            ["python", "-m", "varp.cli", "validate", corrupt_trace],
        ),
        "corrupted_checksum": envelope(
            "validate",
            "validate",
            "CHECKSUM_MISMATCH",
            "checksum mismatch: config.input.json",
            ["python", "-m", "varp.cli", "validate", corrupt_checksum],
        ),
        "compare_arity": envelope(
            "compare",
            "compare",
            "COMPARE_ARITY",
            "compare requires at least two runs",
            ["python", "-m", "varp.cli", "compare", "RUN", "RUN"],
        ),
        "existing_evidence_destination": envelope(
            "evidence",
            "evidence",
            "EVIDENCE_DESTINATION_EXISTS",
            "evidence destination already exists",
            [
                "python",
                "-m",
                "varp.cli",
                "evidence",
                RUN_ID,
                "--output",
                api_export,
            ],
        ),
        "cancellation": envelope(
            "run",
            "source",
            "RUN_CANCELED",
            "run canceled",
            [
                "python",
                "-m",
                "varp.cli",
                "run",
                "CONFIG",
                "--run-id",
                "g08-canceled",
            ],
        ),
        "reproduction_mismatch": envelope(
            "reproduce",
            "reproduce",
            "REPRODUCE_MISMATCH",
            "run target is not a nonsymlink directory",
            ["python", "-m", "varp.cli", "reproduce", "missing-run"],
        ),
    }


def _assert_error(
    name: str,
    surface: str,
    envelope: dict[str, Any],
    exit_code: int,
    expected: dict[str, Any],
    root: Path,
) -> dict[str, Any]:
    fields = {
        "schema_version",
        "status",
        "command",
        "stage",
        "error_code",
        "message",
        "log",
        "rerun",
    }
    if (
        set(envelope) != fields
        or envelope["schema_version"] != "varp.workbench.error.v1"
        or envelope["status"] != "error"
        or envelope != expected
        or exit_code != ERROR_MAP[expected["error_code"]][1]
    ):
        raise ValueError(f"invalid {name} error envelope")
    rerun = envelope["rerun"]
    if (
        not isinstance(rerun, list)
        or rerun[:3] != ["python", "-m", "varp.cli"]
        or any(
            not isinstance(item, str)
            or Path(item).is_absolute()
            or ".." in Path(item).parts
            for item in rerun
        )
    ):
        raise ValueError(f"unsafe rerun for {name}")
    if str(root.resolve()) in envelope["message"]:
        raise ValueError(f"absolute path leaked for {name}")
    log = envelope["log"]
    if log is not None:
        log_path, relative = project_relative_path(
            root, log, must_exist=True
        )
        if relative != log:
            raise ValueError(f"noncanonical log for {name}")
        retained = strict_json_bytes(
            (log_path / "error.json").read_bytes()
        )
        if retained != envelope:
            raise ValueError(f"retained error differs for {name}")
    return {
        "schema_version": "varp.g08.command-error.v1",
        "name": name,
        "surface": surface,
        "exit_code": exit_code,
        "error": envelope,
    }


def _capture_api_error(
    name: str,
    expected: dict[str, Any],
    action: Callable[[], Any],
    root: Path,
) -> dict[str, Any]:
    try:
        action()
    except WorkbenchError as error:
        return _assert_error(
            name,
            "api",
            error.envelope(),
            error.exit_code,
            expected,
            root,
        )
    raise ValueError(f"{name} did not fail")


def _capture_cli_error(
    name: str,
    expected: dict[str, Any],
    root: Path,
    python: Path,
    arguments: list[str],
) -> dict[str, Any]:
    exit_code, envelope = _run_cli(root, python, arguments)
    return _assert_error(
        name,
        "cli",
        envelope,
        exit_code,
        expected,
        root,
    )


def _rewrite_run_checksums(run: Path) -> None:
    write_atomic(
        run / "checksums.sha256",
        checksum_lines(run, sorted(RUN_FILES - {"checksums.sha256"})),
    )


def _corrupt_trace(source: Path, destination: Path) -> None:
    shutil.copytree(source, destination)
    trace = bytearray((destination / "request.trace.bin").read_bytes())
    trace[39] ^= 1
    write_atomic(destination / "request.trace.bin", bytes(trace))
    manifest = strict_json_bytes(
        (destination / "manifest.json").read_bytes()
    )
    for record in manifest["files"]:
        if record["path"] == "request.trace.bin":
            record["sha256"] = sha256_bytes(bytes(trace))
    write_canonical(destination / "manifest.json", manifest)
    _rewrite_run_checksums(destination)


def _corrupt_checksum(source: Path, destination: Path) -> None:
    shutil.copytree(source, destination)
    payload = bytearray((destination / "checksums.sha256").read_bytes())
    payload[0] = ord("0") if payload[0] != ord("0") else ord("1")
    write_atomic(destination / "checksums.sha256", bytes(payload))


def _run_regression(root: Path, python: Path) -> int:
    process = subprocess.run(
        [str(python), "-m", "unittest", "discover", "-s", "tests", "-v"],
        cwd=root,
        env={**os.environ, "PYTHONPATH": str(root / "src")},
        text=True,
        capture_output=True,
        check=False,
    )
    if process.returncode:
        raise ValueError("full Python regression failed")
    match = re.search(r"Ran ([0-9]+) tests", process.stderr)
    if match is None:
        raise ValueError("full Python regression count is missing")
    return int(match.group(1))


def _command_matrix(
    root: Path,
    python: Path,
    commit: str,
    inputs: list[dict[str, str]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    workbench = Workbench(root)
    raw = strict_json_bytes((root / CONFIG_RELATIVE).read_bytes())
    expected_errors = _expected_error_envelopes()
    success: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []

    api_doctor = workbench.doctor()
    success.append(_success_row("doctor", "api", api_doctor, root))
    code, cli_doctor = _run_cli(root, python, ["doctor", "--json"])
    if code:
        raise ValueError("CLI doctor failed")
    success.append(_success_row("doctor", "cli", cli_doctor, root))

    api_inspect = workbench.inspect(CONFIG_RELATIVE)
    success.append(_success_row("inspect", "api", api_inspect, root))
    code, cli_inspect = _run_cli(
        root, python, ["inspect", str(CONFIG_RELATIVE), "--json"]
    )
    if code:
        raise ValueError("CLI inspect failed")
    success.append(_success_row("inspect", "cli", cli_inspect, root))

    api_run = workbench.run(CONFIG_RELATIVE, RUN_ID)
    success.append(_success_row("run", "api", api_run, root))
    code, cli_run = _run_cli(
        root,
        python,
        ["run", str(CONFIG_RELATIVE), "--run-id", RUN_ID, "--json"],
    )
    if code or not cli_run["idempotent"]:
        raise ValueError("CLI idempotent run failed")
    success.append(_success_row("run", "cli", cli_run, root))
    workbench.run(CONFIG_RELATIVE, COMPARE_RUN_ID)

    api_sweep = workbench.sweep(PLAN_RELATIVE)
    expected_sweep_counts = {
        "total": 4,
        "pending": 0,
        "running": 0,
        "invalid_config": 2,
        "execution_failed": 0,
        "canceled": 0,
        "succeeded": 2,
        "skipped": 0,
    }
    if (
        {
            key: api_sweep[key]
            for key in expected_sweep_counts
        }
        != expected_sweep_counts
        or api_sweep["resumed"] is not False
    ):
        raise ValueError("API sweep outcome mismatch")
    success.append(_success_row("sweep", "api", api_sweep, root))
    code, cli_sweep = _run_cli(
        root, python, ["sweep", str(PLAN_RELATIVE), "--resume", "--json"]
    )
    if (
        code
        or {
            key: cli_sweep[key]
            for key in expected_sweep_counts
        }
        != expected_sweep_counts
        or cli_sweep["resumed"] is not True
        or cli_sweep["current_version"] != api_sweep["current_version"]
    ):
        raise ValueError("CLI sweep resume failed")
    success.append(_success_row("sweep", "cli", cli_sweep, root))

    api_validate = workbench.validate(RUN_ID)
    success.append(
        _success_row("validate", "api", api_validate, root)
    )
    code, cli_validate = _run_cli(
        root, python, ["validate", RUN_ID, "--json"]
    )
    if code:
        raise ValueError("CLI validate failed")
    success.append(
        _success_row("validate", "cli", cli_validate, root)
    )

    api_compare = workbench.compare([RUN_ID, COMPARE_RUN_ID])
    success.append(_success_row("compare", "api", api_compare, root))
    code, cli_compare = _run_cli(
        root,
        python,
        ["compare", RUN_ID, COMPARE_RUN_ID, "--json"],
    )
    if code:
        raise ValueError("CLI compare failed")
    success.append(_success_row("compare", "cli", cli_compare, root))

    api_report = workbench.report(RUN_ID)
    success.append(_success_row("report", "api", api_report, root))
    report_output = Path("results/workbench/reports/g08-reference.md")
    code, cli_report = _run_cli(
        root,
        python,
        [
            "report",
            RUN_ID,
            "--output",
            str(report_output),
            "--json",
        ],
    )
    if code:
        raise ValueError("CLI report failed")
    success.append(_success_row("report", "cli", cli_report, root))

    api_export = Path("results/workbench/exports/g08-reference-api")
    api_evidence = workbench.evidence(RUN_ID, api_export)
    success.append(
        _success_row("evidence", "api", api_evidence, root)
    )
    cli_export = Path("results/workbench/exports/g08-reference-cli")
    code, cli_evidence = _run_cli(
        root,
        python,
        [
            "evidence",
            RUN_ID,
            "--output",
            str(cli_export),
            "--json",
        ],
    )
    if code:
        raise ValueError("CLI evidence failed")
    success.append(
        _success_row("evidence", "cli", cli_evidence, root)
    )

    api_reproduce = workbench.reproduce(RUN_ID)
    success.append(
        _success_row("reproduce", "api", api_reproduce, root)
    )
    code, cli_reproduce = _run_cli(
        root, python, ["reproduce", RUN_ID, "--json"]
    )
    if code:
        raise ValueError("CLI reproduce failed")
    success.append(
        _success_row("reproduce", "cli", cli_reproduce, root)
    )

    with tempfile.TemporaryDirectory(
        dir=root / "build", prefix="g08-private-"
    ) as temporary:
        private_root = Path(temporary)
        private = workbench._run_with_context(
            raw,
            "g08-private",
            ProducerContext(commit, tuple(inputs)),
            private_root,
        )
        if Workbench(root)._validate_run(
            private, verify_source=False
        )["run_id"] != "g08-private":
            raise ValueError("private ProducerContext replay failed")

    fixtures = root / "results/workbench/fixtures"
    fixtures.mkdir(parents=True, exist_ok=True)
    errors.append(
        _capture_cli_error(
            "usage",
            expected_errors["usage"],
            root,
            python,
            ["doctor", "--unknown-option"],
        )
    )
    duplicate = fixtures / "duplicate.json"
    write_atomic(duplicate, b'{"contract_version":"2.0.0","x":1,"x":2}\n')
    errors.append(
        _capture_cli_error(
            "duplicate_key",
            expected_errors["duplicate_key"],
            root,
            python,
            ["inspect", str(duplicate.relative_to(root)), "--json"],
        )
    )
    nan_config = fixtures / "nan.json"
    write_atomic(
        nan_config,
        (root / CONFIG_RELATIVE).read_bytes().replace(b'"seed": 7', b'"seed": NaN'),
    )
    errors.append(
        _capture_cli_error(
            "nan",
            expected_errors["nan"],
            root,
            python,
            ["inspect", str(nan_config.relative_to(root)), "--json"],
        )
    )
    schema_config = deepcopy(raw)
    schema_config["links"]["count"] = "bad"
    errors.append(
        _capture_api_error(
            "schema",
            expected_errors["schema"],
            lambda: workbench.inspect(schema_config),
            root,
        )
    )
    plugin_config = deepcopy(raw)
    plugin_config["policies"]["queue"]["name"] = "missing"
    errors.append(
        _capture_api_error(
            "plugin",
            expected_errors["plugin"],
            lambda: workbench.inspect(plugin_config),
            root,
        )
    )
    unsupported = deepcopy(raw)
    unsupported["workload"]["n"] = 1153
    errors.append(
        _capture_api_error(
            "unsupported_geometry",
            expected_errors["unsupported_geometry"],
            lambda: workbench.inspect(unsupported),
            root,
        )
    )
    errors.append(
        _capture_cli_error(
            "invalid_id",
            expected_errors["invalid_id"],
            root,
            python,
            [
                "run",
                str(CONFIG_RELATIVE),
                "--run-id",
                "bad/id",
                "--json",
            ],
        )
    )
    collision = deepcopy(raw)
    collision["links"]["crc_bytes"] = 4
    errors.append(
        _capture_api_error(
            "collision",
            expected_errors["collision"],
            lambda: workbench.run(collision, RUN_ID),
            root,
        )
    )
    reference = root / "results/workbench/runs" / RUN_ID
    corrupt_trace = fixtures / "corrupt-trace"
    _corrupt_trace(reference, corrupt_trace)
    errors.append(
        _capture_cli_error(
            "corrupted_trace",
            expected_errors["corrupted_trace"],
            root,
            python,
            ["validate", str(corrupt_trace.relative_to(root)), "--json"],
        )
    )
    corrupt_checksum = fixtures / "corrupt-checksum"
    _corrupt_checksum(reference, corrupt_checksum)
    errors.append(
        _capture_cli_error(
            "corrupted_checksum",
            expected_errors["corrupted_checksum"],
            root,
            python,
            ["validate", str(corrupt_checksum.relative_to(root)), "--json"],
        )
    )
    errors.append(
        _capture_api_error(
            "existing_evidence_destination",
            expected_errors["existing_evidence_destination"],
            lambda: workbench.evidence(RUN_ID, api_export),
            root,
        )
    )
    token = CancellationToken()
    token.cancel()
    errors.append(
        _capture_api_error(
            "cancellation",
            expected_errors["cancellation"],
            lambda: workbench.run(raw, "g08-canceled", token),
            root,
        )
    )
    errors.append(
        _capture_cli_error(
            "reproduction_mismatch",
            expected_errors["reproduction_mismatch"],
            root,
            python,
            ["reproduce", "missing-run", "--json"],
        )
    )
    errors.append(
        _capture_cli_error(
            "compare_arity",
            expected_errors["compare_arity"],
            root,
            python,
            ["compare", RUN_ID, "--json"],
        )
    )
    errors.sort(key=lambda row: ERROR_CASES.index(row["name"]))
    if [row["name"] for row in errors] != list(ERROR_CASES):
        raise ValueError("G08 error matrix closure mismatch")
    details = {
        "run": root / "results/workbench/runs" / RUN_ID,
        "sweep": root / "results/workbench/sweeps/g08_cli_sweep",
        "export": root / api_export,
        "first_sweep_version": api_sweep["current_version"],
        "resumed_sweep_version": cli_sweep["current_version"],
        "sweep_total": api_sweep["total"],
        "sweep_succeeded": api_sweep["succeeded"],
        "sweep_invalid_config": api_sweep["invalid_config"],
    }
    return success, errors, details


def _report(matrix: dict[str, Any]) -> str:
    return f"""# G08 CLI Research Workbench Evidence

## Outcome

The clean producer commit completed all nine API and all nine CLI workbench
paths. The locked sweep retained two successful and two invalid configurations,
and resume added no attempt or snapshot.

## Verification

- Producer commit: `{matrix["producer_commit"]}`
- Successful command paths: {matrix["success_count"]}
- Locked error paths: {matrix["error_count"]}
- Full Python regression: {matrix["python_tests"]} tests
- Sweep: {matrix["sweep_succeeded"]} succeeded,
  {matrix["sweep_invalid_config"]} invalid configuration
- Resume version unchanged: `{matrix["sweep_version"]}`

## Claim boundary

This evidence establishes deterministic reference trace construction,
direct/replay agreement, provenance closure, atomic result management, and
reproduction. It does not establish RTL execution, DRAM timing, bandwidth,
latency, energy, model quality, or an architecture winner.
"""


def produce(output: Path, commit: str) -> Path:
    observed = require_clean_source(ROOT)
    if observed != commit or re.fullmatch(r"[0-9a-f]{40}", commit) is None:
        raise ValueError("G08 producer commit mismatch")
    output_path, _ = project_relative_path(ROOT, output, absent=True)
    inputs = source_inputs(ROOT, commit)
    result_root = ROOT / "results/workbench"
    if result_root.exists():
        shutil.rmtree(result_root)
    python = ROOT / ".venv/bin/python"
    if not python.is_file():
        raise ValueError("G08 evidence requires the bootstrapped .venv")

    success, errors, details = _command_matrix(
        ROOT, python, commit, inputs
    )
    python_tests = _run_regression(ROOT, python)
    output_path.mkdir(parents=True)
    (output_path / "commands").mkdir()
    write_atomic(
        output_path / "commands/success.jsonl",
        b"".join(canonical_json(row) for row in success),
    )
    write_atomic(
        output_path / "commands/errors.jsonl",
        b"".join(canonical_json(row) for row in errors),
    )
    write_canonical(
        output_path / "clean_source_manifest.json",
        {
            "schema_version": "varp.g08.source.v1",
            "producer_commit": commit,
            "g08_contract_version": G08_CONTRACT_VERSION,
            "g08_contract_sha256": G08_CONTRACT_SHA256,
            "request_contract_version": REQUEST_CONTRACT_VERSION,
            "request_contract_sha256": REQUEST_CONTRACT_SHA256,
            "inputs": inputs,
        },
    )
    lock = strict_json_bytes(
        (ROOT / "configs/toolchains/versions.json").read_bytes()
    )
    write_canonical(
        output_path / "environment.json",
        {
            "schema_version": "varp.g08.environment.v1",
            "python": platform.python_version(),
            "implementation": platform.python_implementation(),
            "system": platform.system(),
            "machine": platform.machine(),
            "dramsim3_commit": git(
                ROOT / "build/deps/DRAMsim3", "rev-parse", "HEAD"
            ),
            "dramsim3_reference_config_sha256": sha256_file(
                ROOT
                / "build/deps/DRAMsim3"
                / lock["dramsim3"]["reference_config"]
            ),
        },
    )
    matrix = {
        "schema_version": "varp.g08.matrix.v1",
        "producer_commit": commit,
        "success_count": len(success),
        "error_count": len(errors),
        "success_commands": list(SUCCESS_COMMANDS),
        "error_cases": list(ERROR_CASES),
        "python_tests": python_tests,
        "sweep_total": details["sweep_total"],
        "sweep_succeeded": details["sweep_succeeded"],
        "sweep_invalid_config": details["sweep_invalid_config"],
        "sweep_version": details["first_sweep_version"],
        "resume_added_snapshot": (
            details["first_sweep_version"]
            != details["resumed_sweep_version"]
        ),
    }
    if (
        len(success) != 18
        or len(errors) != len(ERROR_CASES)
        or matrix["sweep_total"] != 4
        or matrix["sweep_succeeded"] != 2
        or matrix["sweep_invalid_config"] != 2
        or matrix["resume_added_snapshot"]
    ):
        raise ValueError("G08 matrix outcome mismatch")
    write_canonical(output_path / "matrix.json", matrix)
    shutil.copyfile(
        ROOT / "docs/claim_audits/G08.md",
        output_path / "claim_audit.md",
    )
    write_atomic(
        output_path / "report.md", _report(matrix).encode("utf-8")
    )
    shutil.copytree(details["run"], output_path / "workbench_run")
    sweep_evidence = output_path / "workbench_sweep"
    shutil.copytree(details["sweep"], sweep_evidence / "sweep")
    sweep_runs = sweep_evidence / "runs"
    sweep_reservations = sweep_evidence / "reservations"
    sweep_runs.mkdir()
    sweep_reservations.mkdir()
    for path in sorted((result_root / "runs").iterdir()):
        if path.name.startswith("s-"):
            shutil.copytree(path, sweep_runs / path.name)
    for path in sorted((result_root / "reservations").iterdir()):
        if path.name.startswith("s-"):
            shutil.copytree(path, sweep_reservations / path.name)
    shutil.copytree(
        details["export"], output_path / "workbench_export"
    )
    _write_recursive_checksums(output_path)
    return output_path


def _compare_trees(left: Path, right: Path) -> None:
    left_files = _all_regular_files(left)
    right_files = _all_regular_files(right)
    if left_files != right_files:
        raise ValueError("G08 reproduced evidence inventory differs")
    for relative in left_files:
        if (left / relative).read_bytes() != (right / relative).read_bytes():
            raise ValueError(f"G08 reproduced evidence differs: {relative}")


def verify(bundle: Path) -> dict[str, Any]:
    bundle_path, _ = project_relative_path(
        ROOT, bundle, must_exist=True
    )
    if not bundle_path.is_dir() or bundle_path.is_symlink():
        raise ValueError("G08 evidence bundle is not a directory")
    expected_top_entries = (
        {
            path
            for path in TOP_FILES
            if "/" not in path
        }
        | TOP_DIRECTORIES
        | {"commands"}
    )
    if {path.name for path in bundle_path.iterdir()} != expected_top_entries:
        raise ValueError("G08 evidence top inventory mismatch")
    top_files = {
        path.relative_to(bundle_path).as_posix()
        for path in bundle_path.rglob("*")
        if path.is_file()
        and len(path.relative_to(bundle_path).parts) <= 2
    }
    if not TOP_FILES.issubset(top_files):
        raise ValueError("G08 evidence top file inventory mismatch")
    if {
        path.name
        for path in bundle_path.iterdir()
        if path.is_dir() and not path.is_symlink()
    } != TOP_DIRECTORIES | {"commands"}:
        raise ValueError("G08 evidence top directory inventory mismatch")
    checksum_count = _verify_recursive_checksums(bundle_path)
    source = strict_json_bytes(
        (bundle_path / "clean_source_manifest.json").read_bytes()
    )
    commit = source["producer_commit"]
    if source != {
        "schema_version": "varp.g08.source.v1",
        "producer_commit": commit,
        "g08_contract_version": G08_CONTRACT_VERSION,
        "g08_contract_sha256": G08_CONTRACT_SHA256,
        "request_contract_version": REQUEST_CONTRACT_VERSION,
        "request_contract_sha256": REQUEST_CONTRACT_SHA256,
        "inputs": source_inputs(ROOT, commit),
    }:
        raise ValueError("G08 source manifest mismatch")
    success = _jsonl(bundle_path / "commands/success.jsonl")
    errors = _jsonl(bundle_path / "commands/errors.jsonl")
    if (
        len(success) != 18
        or len(errors) != len(ERROR_CASES)
        or {row["name"] for row in success} != set(SUCCESS_COMMANDS)
        or [row["name"] for row in errors] != list(ERROR_CASES)
    ):
        raise ValueError("G08 command matrix mismatch")
    expected_success_pairs = {
        (name, surface)
        for name in SUCCESS_COMMANDS
        for surface in ("api", "cli")
    }
    observed_success_pairs: set[tuple[str, str]] = set()
    for row in success:
        if set(row) != {
            "schema_version",
            "name",
            "surface",
            "result",
        } or row["schema_version"] != "varp.g08.command-success.v1":
            raise ValueError("G08 success row closure mismatch")
        name = row["name"]
        surface = row["surface"]
        result = row["result"]
        if (
            name not in SUCCESS_RESULT_FIELDS
            or surface not in {"api", "cli"}
            or set(result) != SUCCESS_RESULT_FIELDS[name]
            or result["schema_version"] != SUCCESS_SCHEMA_VERSIONS[name]
            or result["command"] != name
            or result["status"] != "success"
        ):
            raise ValueError("G08 success result closure mismatch")
        observed_success_pairs.add((name, surface))
    if observed_success_pairs != expected_success_pairs:
        raise ValueError("G08 success surface closure mismatch")
    expected_errors = _expected_error_envelopes()
    for row in errors:
        name = row["name"]
        if (
            set(row)
            != {
                "schema_version",
                "name",
                "surface",
                "exit_code",
                "error",
            }
            or row["schema_version"] != "varp.g08.command-error.v1"
            or name not in expected_errors
            or row["surface"] != ERROR_SURFACES[name]
            or row["error"] != expected_errors[name]
            or row["exit_code"]
            != ERROR_MAP[expected_errors[name]["error_code"]][1]
        ):
            raise ValueError("G08 error row closure mismatch")
    workbench = Workbench(ROOT)
    run_manifest = workbench._validate_run(
        bundle_path / "workbench_run"
    )
    export_manifest = workbench._validate_export(
        bundle_path / "workbench_export"
    )
    if (
        run_manifest["run_id"] != RUN_ID
        or export_manifest["run_id"] != RUN_ID
        or run_manifest["producer_commit"] != commit
    ):
        raise ValueError("G08 copied artifact identity mismatch")
    restored_result_root = ROOT / "results/workbench"
    if restored_result_root.exists():
        shutil.rmtree(restored_result_root)
    (restored_result_root / "sweeps").mkdir(parents=True)
    shutil.copytree(
        bundle_path / "workbench_sweep/sweep",
        restored_result_root / "sweeps/g08_cli_sweep",
    )
    shutil.copytree(
        bundle_path / "workbench_sweep/runs",
        restored_result_root / "runs",
    )
    shutil.copytree(
        bundle_path / "workbench_sweep/reservations",
        restored_result_root / "reservations",
    )
    sweep_cases, sweep_attempts, sweep_version = (
        Workbench(ROOT)._validate_sweep_history(
            restored_result_root / "sweeps/g08_cli_sweep"
        )
    )
    sweep_counts = {
        status: sum(case["status"] == status for case in sweep_cases)
        for status in ("succeeded", "invalid_config")
    }
    if (
        len(sweep_cases) != 4
        or len(sweep_attempts) != 4
        or sweep_counts != {"succeeded": 2, "invalid_config": 2}
    ):
        raise ValueError("G08 copied sweep outcome mismatch")
    matrix = strict_json_bytes((bundle_path / "matrix.json").read_bytes())
    if (
        matrix["producer_commit"] != commit
        or matrix["success_count"] != 18
        or matrix["error_count"] != len(ERROR_CASES)
        or matrix["sweep_total"] != 4
        or matrix["sweep_succeeded"] != 2
        or matrix["sweep_invalid_config"] != 2
        or matrix["sweep_version"] != sweep_version
        or matrix["resume_added_snapshot"] is not False
    ):
        raise ValueError("G08 matrix summary mismatch")
    if (bundle_path / "report.md").read_text(
        encoding="utf-8"
    ) != _report(matrix):
        raise ValueError("G08 report mismatch")
    if (bundle_path / "claim_audit.md").read_bytes() != (
        ROOT / "docs/claim_audits/G08.md"
    ).read_bytes():
        raise ValueError("G08 claim audit mismatch")

    rebuilt = ROOT / "build/g08-verify/rebuilt"
    if rebuilt.parent.exists():
        shutil.rmtree(rebuilt.parent)
    rebuilt.parent.mkdir(parents=True)
    produce(rebuilt.relative_to(ROOT), commit)
    _compare_trees(bundle_path, rebuilt)
    return {
        "goal": "G08",
        "status": "valid",
        "producer_commit": commit,
        "checksums": checksum_count,
        "success_paths": len(success),
        "error_paths": len(errors),
        "python_tests": matrix["python_tests"],
        "byte_identical_reproduction": True,
    }


def _bootstrap_worktree(source: Path) -> Path:
    subprocess.run(
        [sys.executable, "scripts/bootstrap.py"],
        cwd=source,
        check=True,
    )
    python = source / ".venv/bin/python"
    if not python.is_file():
        raise ValueError("detached bootstrap did not create Python")
    return python


def _remove_worktree(source: Path) -> None:
    subprocess.run(
        [
            "git",
            "worktree",
            "remove",
            "--force",
            "--force",
            str(source),
        ],
        cwd=ROOT,
        check=False,
    )
    if source.parent.exists():
        shutil.rmtree(source.parent)
    subprocess.run(
        ["git", "worktree", "prune"],
        cwd=ROOT,
        check=True,
    )


def generate() -> Path:
    commit = require_clean_source(ROOT)
    room = ROOT / "build/g08-clean-room"
    source = room / "source"
    if room.exists():
        shutil.rmtree(room)
    room.mkdir(parents=True)
    subprocess.run(
        ["git", "worktree", "add", "--detach", str(source), commit],
        cwd=ROOT,
        check=True,
    )
    try:
        python = _bootstrap_worktree(source)
        produced = Path("build/g08-produced/bundle")
        subprocess.run(
            [
                str(python),
                "-m",
                "varp.g08",
                "produce",
                "--output",
                str(produced),
                "--producer-commit",
                commit,
            ],
            cwd=source,
            env={**os.environ, "PYTHONPATH": str(source / "src")},
            check=True,
        )
        subprocess.run(
            [
                str(python),
                "-m",
                "varp.g08",
                "verify",
                "--bundle",
                str(produced),
            ],
            cwd=source,
            env={**os.environ, "PYTHONPATH": str(source / "src")},
            check=True,
        )
        target = ROOT / EVIDENCE_RELATIVE
        if target.exists():
            shutil.rmtree(target)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(source / produced, target)
    finally:
        _remove_worktree(source)
    return ROOT / EVIDENCE_RELATIVE


def validate(bundle: Path = EVIDENCE_RELATIVE) -> dict[str, Any]:
    bundle_path, _ = project_relative_path(
        ROOT, bundle, must_exist=True
    )
    source_manifest = strict_json_bytes(
        (bundle_path / "clean_source_manifest.json").read_bytes()
    )
    commit = source_manifest["producer_commit"]
    if re.fullmatch(r"[0-9a-f]{40}", commit) is None:
        raise ValueError("G08 evidence producer commit is malformed")
    room = ROOT / "build/g08-validation-room"
    source = room / "source"
    if room.exists():
        shutil.rmtree(room)
    room.mkdir(parents=True)
    subprocess.run(
        ["git", "worktree", "add", "--detach", str(source), commit],
        cwd=ROOT,
        check=True,
    )
    try:
        python = _bootstrap_worktree(source)
        copied = source / "build/g08-input/bundle"
        copied.parent.mkdir(parents=True)
        shutil.copytree(bundle_path, copied)
        process = subprocess.run(
            [
                str(python),
                "-m",
                "varp.g08",
                "verify",
                "--bundle",
                "build/g08-input/bundle",
            ],
            cwd=source,
            env={**os.environ, "PYTHONPATH": str(source / "src")},
            text=True,
            capture_output=True,
            check=False,
        )
        if process.returncode:
            raise ValueError(
                "detached G08 validation failed: "
                + process.stderr.strip()
            )
        return strict_json_bytes(process.stdout.encode("utf-8"))
    finally:
        _remove_worktree(source)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("run")
    validate_parser = subparsers.add_parser("validate")
    validate_parser.add_argument(
        "--bundle", type=Path, default=EVIDENCE_RELATIVE
    )
    produce_parser = subparsers.add_parser("produce")
    produce_parser.add_argument("--output", type=Path, required=True)
    produce_parser.add_argument("--producer-commit", required=True)
    verify_parser = subparsers.add_parser("verify")
    verify_parser.add_argument("--bundle", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "run":
            print(generate())
        elif args.command == "validate":
            print(json.dumps(validate(args.bundle), indent=2, sort_keys=True))
        elif args.command == "produce":
            print(produce(args.output, args.producer_commit))
        else:
            print(json.dumps(verify(args.bundle), sort_keys=True))
        return 0
    except (OSError, RuntimeError, ValueError) as error:
        print(f"G08 FAILED: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
