"""G08 research workbench service shared by the CLI and the G09 GUI."""

from __future__ import annotations

from copy import deepcopy
import csv
from dataclasses import dataclass
import hashlib
import io
import itertools
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from typing import Any, Callable

from varp.contracts import (
    ContractError,
    load_schema,
    resolve_experiment_input,
    validate_experiment,
    validate_instance,
)
from varp.g07_direct import packed_result as pack_direct
from varp.g07_direct import projection
from varp.g07_replay import packed_result as pack_replay
from varp.g07_replay import replay
from varp.g07_trace import build_trace
from varp.doctor import doctor_payload, strict_failures
from varp.plugins.registry import PluginRegistry
from varp.workbench_support import (
    G08_CONTRACT_SHA256,
    G08_CONTRACT_VERSION,
    LockTimeoutError,
    REQUEST_CONTRACT_SHA256,
    REQUEST_CONTRACT_VERSION,
    RUN_ID_RE,
    canonical_json,
    checksum_lines,
    git,
    lock_paths,
    producer_commit,
    project_relative_path,
    rename_absent,
    regular_inventory,
    require_clean_source,
    sha256_bytes,
    sha256_file,
    source_inputs,
    strict_json_bytes,
    verify_checksum_file,
    verify_tracked_input,
    write_atomic,
    write_atomic_absent,
    write_canonical,
)


ROOT = Path(__file__).resolve().parents[2]
G07_CONTRACT_SHA256 = (
    "679c9bd82abe35d8d772a92f6e671d4616985473728033f4ab48651db8705ca3"
)
RUN_FILES = {
    "checksums.sha256",
    "config.input.json",
    "config.resolved.json",
    "correctness.json",
    "counters.json",
    "events.jsonl",
    "manifest.json",
    "metrics.csv",
    "raw_events.csv",
    "report.md",
    "request.trace.bin",
    "result.i32le.bin",
}
MANIFEST_FILE_PATHS = sorted(
    RUN_FILES - {"checksums.sha256", "manifest.json"}
)
GEOMETRIES = {
    "attention": (1024, 1152),
    "lm_head": (1152, 4096),
    "mlp": (1152, 6912),
}
ERROR_MAP = {
    "CLI_USAGE": ("parse", 2),
    "CONFIG_PARSE": ("config", 3),
    "CONFIG_SCHEMA": ("config", 3),
    "CONFIG_PLUGIN": ("config", 3),
    "CONFIG_UNSUPPORTED": ("config", 3),
    "PLAN_PARSE": ("sweep", 3),
    "PLAN_SCHEMA": ("sweep", 3),
    "PLAN_UNSUPPORTED": ("sweep", 3),
    "RUN_ID_INVALID": ("parse", 2),
    "SOURCE_DIRTY": ("source", 4),
    "SOURCE_COMMIT": ("source", 4),
    "SOURCE_BLOB": ("source", 4),
    "LOCK_TIMEOUT": ("source", 4),
    "RUN_ID_COLLISION": ("source", 4),
    "RUN_CANCELED": ("source", 4),
    "CALLBACK_FAILED": ("source", 4),
    "PROCESS_INTERRUPTED": ("recovery", 4),
    "SWEEP_EXISTS": ("sweep", 4),
    "SWEEP_PLAN_COLLISION": ("sweep", 4),
    "SWEEP_CASE_COLLISION": ("sweep", 4),
    "CASE_SKIPPED": ("sweep", 4),
    "CHECKSUM_MISMATCH": ("validate", 5),
    "MANIFEST_MISMATCH": ("validate", 5),
    "EXISTING_RUN_INVALID": ("validate", 5),
    "COMPARE_ARITY": ("compare", 5),
    "COMPARE_INVALID": ("compare", 5),
    "REPRODUCE_MISMATCH": ("reproduce", 5),
    "REPORT_MISMATCH": ("report", 6),
    "REPORT_OUTPUT_EXISTS": ("report", 6),
    "EVIDENCE_DESTINATION_EXISTS": ("evidence", 6),
    "EVIDENCE_EXPORT_FAILED": ("evidence", 6),
    "INTERNAL_ERROR": ("source", 4),
}


class CancellationToken:
    """Small thread-safe cancellation primitive shared with the GUI."""

    def __init__(self) -> None:
        self._event = threading.Event()

    @property
    def canceled(self) -> bool:
        return self._event.is_set()

    def cancel(self) -> None:
        self._event.set()


class _FileCancellationToken(CancellationToken):
    """Read-only cancellation token shared with a reproduce subprocess."""

    def __init__(self, marker: Path) -> None:
        self._marker = marker

    @property
    def canceled(self) -> bool:
        return self._marker.exists()

    def cancel(self) -> None:
        write_atomic(self._marker, b"canceled\n")


class WorkbenchError(RuntimeError):
    """Closed expected-error type used by service and CLI."""

    def __init__(
        self,
        command: str,
        error_code: str,
        message: str,
        *,
        stage: str | None = None,
        log: str | None = None,
        rerun: list[str] | None = None,
        exit_code: int | None = None,
    ) -> None:
        default_stage, default_exit = ERROR_MAP.get(
            error_code, ("source", 4)
        )
        self.command = command
        self.stage = stage or default_stage
        self.error_code = error_code
        self.message = message
        self.log = log
        self.rerun = rerun or ["python", "-m", "varp.cli", command]
        self.exit_code = exit_code or default_exit
        super().__init__(message)

    def envelope(self) -> dict[str, Any]:
        return {
            "schema_version": "varp.workbench.error.v1",
            "status": "error",
            "command": self.command,
            "stage": self.stage,
            "error_code": self.error_code,
            "message": self.message,
            "log": self.log,
            "rerun": self.rerun,
        }


class _Operation:
    def __init__(
        self,
        command: str,
        operation_id: str,
        callback: Callable[[dict[str, Any]], None] | None,
        callback_lock: threading.Lock,
    ) -> None:
        self.command = command
        self.operation_id = operation_id
        self.callback = callback
        self.callback_lock = callback_lock
        self.events: list[dict[str, Any]] = []
        self.open_stage: str | None = None
        self.sink: Path | None = None

    def bind_sink(self, sink: Path) -> None:
        if self.sink is not None:
            raise RuntimeError("event sink is already bound")
        self.sink = sink
        self._persist()

    def _persist(self) -> None:
        if self.sink is not None:
            write_atomic(self.sink, self.event_bytes())

    def _event(self, stage: str, status: str, message: str) -> dict[str, Any]:
        return {
            "schema_version": "varp.workbench.event.v1",
            "operation_id": self.operation_id,
            "index": len(self.events),
            "command": self.command,
            "stage": stage,
            "status": status,
            "message": message,
        }

    def _deliver(self, event: dict[str, Any]) -> None:
        if self.callback is None:
            return
        try:
            with self.callback_lock:
                self.callback(event)
        except Exception as error:
            self.callback = None
            raise WorkbenchError(
                self.command,
                "CALLBACK_FAILED",
                f"event callback failed: {type(error).__name__}",
                stage=event["stage"],
            ) from None

    def start(self, stage: str) -> None:
        if self.open_stage is not None:
            raise RuntimeError("event stage nesting is forbidden")
        event = self._event(stage, "start", f"start {stage}")
        self.events.append(event)
        self.open_stage = stage
        self._persist()
        try:
            self._deliver(event)
        except WorkbenchError:
            failure = self._event(
                stage, "fail", f"fail {stage}: CALLBACK_FAILED"
            )
            self.events.append(failure)
            self.open_stage = None
            self._persist()
            raise

    def terminal(self, stage: str, status: str, code: str | None = None) -> None:
        if self.open_stage != stage or status not in {"pass", "fail"}:
            raise RuntimeError("event terminal does not match open stage")
        message = (
            f"pass {stage}"
            if status == "pass"
            else f"fail {stage}: {code or 'INTERNAL_ERROR'}"
        )
        event = self._event(stage, status, message)
        try:
            self._deliver(event)
        except WorkbenchError:
            event = self._event(
                stage, "fail", f"fail {stage}: CALLBACK_FAILED"
            )
            self.events.append(event)
            self.open_stage = None
            self._persist()
            raise
        self.events.append(event)
        self.open_stage = None
        self._persist()

    def event_bytes(self) -> bytes:
        return b"".join(canonical_json(event) for event in self.events)


@dataclass(frozen=True)
class ProducerContext:
    """Verified immutable producer identity used only by reproduce."""

    commit: str
    source_inputs: tuple[dict[str, str], ...]


def _csv_bytes(
    fieldnames: list[str], rows: list[dict[str, Any]]
) -> bytes:
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(
        stream, fieldnames=fieldnames, lineterminator="\n"
    )
    writer.writeheader()
    writer.writerows(rows)
    return stream.getvalue().encode("utf-8")


def _request_ledger(trace: bytes) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if len(trace) % 40:
        raise ValueError("trace size is not a multiple of 40")
    for offset in range(0, len(trace), 40):
        bits = int.from_bytes(trace[offset : offset + 32], "little")

        def field(start: int, width: int) -> int:
            return (bits >> start) & ((1 << width) - 1)

        rows.append(
            {
                "request_id": field(0, 32),
                "sequence_id": field(32, 32),
                "address_bytes": field(64, 64),
                "length_bytes": field(128, 32),
                "tile_id": field(160, 32),
                "burst_index": field(208, 16),
                "burst_count": field(224, 16),
                "flags": field(244, 4),
                "data_tag": f"{int.from_bytes(trace[offset + 32:offset + 40], 'little'):016x}",
            }
        )
    if [row["request_id"] for row in rows] != list(range(len(rows))):
        raise ValueError("request ledger is not in sequential ID order")
    return rows


def _is_json_value(value: Any) -> bool:
    if value is None or isinstance(value, (str, bool)):
        return True
    if isinstance(value, int) and not isinstance(value, bool):
        return True
    if isinstance(value, float):
        return math.isfinite(value)
    if isinstance(value, list):
        return all(_is_json_value(item) for item in value)
    if isinstance(value, dict):
        return all(
            isinstance(key, str) and _is_json_value(item)
            for key, item in value.items()
        )
    return False


def _report_payload(
    run_id: str,
    resolved: dict[str, Any],
    counters: dict[str, Any],
) -> bytes:
    return (
        f"# Workbench Run {run_id}\n\n"
        f"- Workload: `{resolved['workload']['name']}`\n"
        f"- Seed: `{resolved['run']['seed']}`\n"
        f"- Requests: `{counters['request_count']}`\n"
        f"- Trace bytes: `{counters['request_count'] * 40}`\n"
        f"- Result elements: `{counters['result_count']}`\n"
        f"- Result bytes: `{counters['result_count'] * 4}`\n"
        "- Evidence boundary: deterministic RequestV1 reference trace and "
        "direct/replay integer agreement only; no timing, bandwidth, RTL, "
        "physical-memory, energy, model-quality, or winner claim.\n"
    ).encode("utf-8")


def _set_pointer(document: dict[str, Any], pointer: str, value: Any) -> None:
    parts = pointer.lstrip("/").split("/")
    target: Any = document
    for raw in parts[:-1]:
        key = raw.replace("~1", "/").replace("~0", "~")
        if not isinstance(target, dict) or key not in target:
            raise ValueError(f"JSON pointer does not exist: {pointer}")
        target = target[key]
    final = parts[-1].replace("~1", "/").replace("~0", "~")
    if not isinstance(target, dict) or final not in target:
        raise ValueError(f"JSON pointer does not exist: {pointer}")
    target[final] = deepcopy(value)


class Workbench:
    """Thread-safe service API; the CLI contains no research behavior."""

    def __init__(
        self,
        project_root: Path,
        event_callback: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.project_root = project_root.resolve()
        self.result_root = self.project_root / "results/workbench"
        self.event_callback = event_callback
        self._callback_lock = threading.Lock()
        self._operation_locks_guard = threading.Lock()
        self._operation_locks: dict[str, threading.Lock] = {}

    def _operation(self, command: str, identity: str) -> _Operation:
        return _Operation(
            command,
            identity,
            self.event_callback,
            self._callback_lock,
        )

    def _pre_operation_id(self, command: str, value: Any) -> str:
        if isinstance(value, Path):
            candidate = (
                value if value.is_absolute() else self.project_root / value
            )
            if candidate.is_file():
                safe = b"file\0" + candidate.read_bytes()
            else:
                safe = b"path\0" + str(value).encode("utf-8")
        elif isinstance(value, dict):
            try:
                if not _is_json_value(value):
                    raise TypeError("unsupported API input")
                encoded = json.dumps(
                    value,
                    sort_keys=True,
                    separators=(",", ":"),
                    ensure_ascii=True,
                    allow_nan=True,
                ).encode("ascii")
                safe = b"api\0" + encoded
            except (TypeError, ValueError):
                safe = b"unsupported-api-input"
        else:
            safe = b"path\0" + str(value).encode("utf-8")
        return f"pre:{command}:{sha256_bytes(safe)[:16]}"

    def _emit_pre_failure(
        self, command: str, value: Any, error: WorkbenchError
    ) -> None:
        operation = self._operation(
            command, self._pre_operation_id(command, value)
        )
        with self._serialize(operation.operation_id):
            operation.start(error.stage)
            operation.terminal(
                error.stage, "fail", error.error_code
            )

    def _emit_identified_failure(
        self, operation: _Operation, error: WorkbenchError
    ) -> None:
        with self._serialize(operation.operation_id):
            operation.start(error.stage)
            operation.terminal(
                error.stage, "fail", error.error_code
            )

    def _serialize(self, identity: str) -> threading.Lock:
        with self._operation_locks_guard:
            return self._operation_locks.setdefault(
                identity, threading.Lock()
            )

    @staticmethod
    def _rerun(command: str, *arguments: str) -> list[str]:
        safe: list[str] = []
        for argument in arguments:
            path = Path(argument)
            if (
                not argument.startswith("--")
                and (path.is_absolute() or ".." in path.parts)
            ):
                safe.append("TARGET")
            else:
                safe.append(argument)
        return ["python", "-m", "varp.cli", command, *safe]

    @staticmethod
    def _check_cancel(
        command: str,
        token: CancellationToken | None,
        *,
        stage: str,
        rerun: list[str],
    ) -> None:
        if token is not None and token.canceled:
            raise WorkbenchError(
                command,
                "RUN_CANCELED",
                f"{command} canceled",
                stage=stage,
                rerun=rerun,
            )

    def _load_json_input(
        self,
        command: str,
        value: Path | dict[str, Any],
        *,
        tracked: bool,
        commit: str | None,
        kind: str,
    ) -> tuple[dict[str, Any], bytes, str | None, str | None]:
        if isinstance(value, dict):
            if not _is_json_value(value):
                raise WorkbenchError(
                    command,
                    f"{kind}_PARSE",
                    "API input must contain only JSON types and string keys",
                    rerun=self._rerun(command, kind),
                )
            try:
                payload = canonical_json(value)
            except (TypeError, ValueError) as error:
                raise WorkbenchError(
                    command,
                    f"{kind}_PARSE",
                    str(error),
                    rerun=self._rerun(command, kind),
                ) from None
            return deepcopy(value), payload, None, None
        try:
            if tracked:
                if commit is None:
                    raise ValueError("producer commit is required")
                path, relative, blob_sha = verify_tracked_input(
                    self.project_root, value, commit
                )
            else:
                path, relative = project_relative_path(
                    self.project_root, value, must_exist=True, regular=True
                )
                blob_sha = None
            raw = path.read_bytes()
            document = strict_json_bytes(raw)
            if not isinstance(document, dict):
                raise ValueError("top-level JSON value must be an object")
            return document, canonical_json(document), relative, blob_sha
        except WorkbenchError:
            raise
        except Exception as error:
            raise WorkbenchError(
                command,
                f"{kind}_PARSE",
                str(error),
                rerun=self._rerun(command, str(value)),
            ) from None

    def _resolve_config(
        self, command: str, raw: dict[str, Any], rerun: list[str]
    ) -> dict[str, Any]:
        try:
            resolved = resolve_experiment_input(raw)
            validate_experiment(resolved)
        except (ContractError, KeyError, TypeError, ValueError) as error:
            raise WorkbenchError(
                command,
                "CONFIG_SCHEMA",
                str(error),
                rerun=rerun,
            ) from None
        workload = resolved["workload"]
        geometry = GEOMETRIES.get(workload["name"])
        observed = (workload["k"], workload["n"])
        if (
            geometry != observed
            or workload["batch"] != 1
            or workload["dtype"] != "int8"
            or workload["element_bytes"] != 1
            or workload["tile_k"] != 16
            or workload["tile_n"] != 4
            or workload["request_bytes"] != 128
        ):
            raise WorkbenchError(
                command,
                "CONFIG_UNSUPPORTED",
                "G08 accepts only locked G07 projection profiles",
                rerun=rerun,
            )
        return resolved

    def _plugin_records(
        self, resolved: dict[str, Any], command: str, rerun: list[str]
    ) -> list[dict[str, str]]:
        try:
            registry = PluginRegistry.discover(self.project_root / "plugins")
            registry.validate_resolved_config(resolved)
            references = [
                ("workload", resolved["workload"]),
                ("queue", resolved["policies"]["queue"]),
                ("mapping", resolved["policies"]["mapping"]),
                ("prefetch", resolved["policies"]["prefetch"]),
            ]
            records: list[dict[str, str]] = []
            for kind, reference in references:
                record = registry.record(
                    kind,
                    reference["name"],
                    reference["api_version"],
                    reference["implementation_version"],
                )
                records.append(
                    {
                        "kind": kind,
                        "name": reference["name"],
                        "api_version": reference["api_version"],
                        "implementation_version": reference[
                            "implementation_version"
                        ],
                        "manifest_sha256": sha256_file(
                            record.manifest_path
                        ),
                    }
                )
            return records
        except Exception as error:
            raise WorkbenchError(
                command, "CONFIG_PLUGIN", str(error), rerun=rerun
            ) from None

    def _producer_source(
        self, command: str, rerun: list[str]
    ) -> tuple[str, list[dict[str, str]]]:
        try:
            status = git(
                self.project_root,
                "status",
                "--porcelain=v1",
                "--untracked-files=all",
                "--ignore-submodules=none",
            )
        except Exception as error:
            raise WorkbenchError(
                command,
                "SOURCE_COMMIT",
                str(error),
                stage="source",
                rerun=rerun,
            ) from None
        if status:
            raise WorkbenchError(
                command,
                "SOURCE_DIRTY",
                "producer source worktree is dirty",
                stage="source",
                rerun=rerun,
            )
        try:
            commit = producer_commit(self.project_root)
        except Exception as error:
            raise WorkbenchError(
                command,
                "SOURCE_COMMIT",
                str(error),
                stage="source",
                rerun=rerun,
            ) from None
        try:
            sources = source_inputs(self.project_root, commit)
        except Exception as error:
            raise WorkbenchError(
                command,
                "SOURCE_BLOB",
                str(error),
                stage="source",
                rerun=rerun,
            ) from None
        return commit, sources

    def doctor(self) -> dict[str, Any]:
        operation = self._operation("doctor", "doctor")
        with self._serialize("doctor"):
            operation.start("doctor")
            try:
                commit = producer_commit(self.project_root)
                registry = PluginRegistry.discover(
                    self.project_root / "plugins"
                )
                contract = (
                    self.project_root
                    / "docs/decisions/G08_cli_workbench_contract.md"
                )
                if sha256_file(contract) != G08_CONTRACT_SHA256:
                    raise ValueError("G08 contract digest mismatch")
                strict = doctor_payload()
                failures = strict_failures(strict)
                strict["strict_failures"] = failures
                plugin_identities = []
                for kind, name, api, implementation in registry.identities():
                    record = registry.record(
                        kind, name, api, implementation
                    )
                    plugin_identities.append(
                        {
                            "kind": kind,
                            "name": name,
                            "api_version": api,
                            "implementation_version": implementation,
                            "manifest_sha256": sha256_file(
                                record.manifest_path
                            ),
                        }
                    )
                result = {
                    "schema_version": "varp.workbench.doctor.v1",
                    "command": "doctor",
                    "status": "success",
                    "strict_doctor": strict,
                    "writable_result_root": os.access(
                        self.result_root.parent, os.W_OK
                    ),
                    "g08_contract_version": G08_CONTRACT_VERSION,
                    "g08_contract_sha256": G08_CONTRACT_SHA256,
                    "request_contract_version": REQUEST_CONTRACT_VERSION,
                    "request_contract_sha256": REQUEST_CONTRACT_SHA256,
                    "plugins": plugin_identities,
                }
                operation.terminal("doctor", "pass")
                return result
            except WorkbenchError:
                raise
            except Exception as error:
                try:
                    operation.terminal("doctor", "fail", "INTERNAL_ERROR")
                finally:
                    raise WorkbenchError(
                        "doctor",
                        "INTERNAL_ERROR",
                        str(error),
                        stage="doctor",
                        rerun=self._rerun("doctor"),
                    ) from None

    def inspect(self, config: Path | dict) -> dict[str, Any]:
        try:
            raw, input_bytes, path, _ = self._load_json_input(
                "inspect",
                config,
                tracked=False,
                commit=None,
                kind="CONFIG",
            )
        except WorkbenchError as error:
            self._emit_pre_failure("inspect", config, error)
            raise
        digest = sha256_bytes(input_bytes)
        operation = self._operation("inspect", f"inspect:{digest[:16]}")
        rerun = self._rerun("inspect", path or "CONFIG")
        with self._serialize(operation.operation_id):
            operation.start("inspect")
            try:
                resolved = self._resolve_config("inspect", raw, rerun)
                plugins = self._plugin_records(resolved, "inspect", rerun)
                workload = resolved["workload"]
                trace = build_trace(
                    workload["name"],
                    "sequential",
                    resolved["run"]["seed"],
                    G07_CONTRACT_SHA256,
                )
                result = {
                    "schema_version": "varp.workbench.inspect.v1",
                    "command": "inspect",
                    "status": "success",
                    "config_input_sha256": digest,
                    "config_sha256": sha256_bytes(canonical_json(resolved)),
                    "resolved_config": resolved,
                    "plugins": plugins,
                    "workload_profile": workload,
                    "counts": {
                        "request_count": len(trace.payload) // 40,
                        "trace_bytes": len(trace.payload),
                        "result_count": workload["n"],
                        "result_bytes": workload["n"] * 4,
                    },
                    "run_inventory": sorted(RUN_FILES),
                    "excluded_claims": [
                        "timing",
                        "bandwidth",
                        "rtl_execution",
                        "physical_memory",
                        "energy",
                        "model_quality",
                        "winner",
                    ],
                }
                operation.terminal("inspect", "pass")
                return result
            except WorkbenchError as error:
                if operation.open_stage is not None:
                    operation.terminal(
                        "inspect", "fail", error.error_code
                    )
                raise

    def _run_paths(self, run_id: str) -> tuple[Path, Path, Path]:
        locks = self.result_root / ".locks"
        return (
            locks / "runs" / f"{run_id}.lock",
            locks / "failures" / f"{run_id}.lock",
            self.result_root / "runs" / run_id,
        )

    def _next_reservation(
        self,
        run_id: str,
        invocation_sha256: str,
        *,
        owner_kind: str,
        owner_id: str | None,
    ) -> str:
        root = self.result_root / "reservations" / run_id
        root.mkdir(parents=True, exist_ok=True)
        observed = [
            int(path.stem)
            for path in root.glob("*.json")
            if re.fullmatch(r"[0-9]{8}", path.stem)
        ]
        attempt = f"{(max(observed) + 1) if observed else 0:08d}"
        write_canonical(
            root / f"{attempt}.json",
            {
                "schema_version": "varp.workbench.reservation.v1",
                "run_id": run_id,
                "attempt": attempt,
                "invocation_sha256": invocation_sha256,
                "owner_kind": owner_kind,
                "owner_id": owner_id,
            },
        )
        return attempt

    def _binding(
        self,
        run_id: str,
        config_sha256: str,
        invocation_sha256: str,
        rerun: list[str],
    ) -> None:
        path = self.result_root / "bindings" / f"{run_id}.json"
        expected = {
            "schema_version": "varp.workbench.binding.v1",
            "run_id": run_id,
            "config_sha256": config_sha256,
            "invocation_sha256": invocation_sha256,
        }
        if path.exists():
            try:
                if strict_json_bytes(path.read_bytes()) != expected:
                    raise WorkbenchError(
                        "run",
                        "RUN_ID_COLLISION",
                        f"run ID {run_id} is bound to another invocation",
                        rerun=rerun,
                    )
            except WorkbenchError:
                raise
            except Exception as error:
                raise WorkbenchError(
                    "run", "RUN_ID_COLLISION", str(error), rerun=rerun
                ) from None
        else:
            write_canonical(path, expected)

    def _complete_idempotent_events(
        self,
        operation: _Operation,
        token: CancellationToken | None,
        rerun: list[str],
    ) -> None:
        for stage in ("trace", "direct", "replay", "artifacts"):
            self._prepared_stage(operation, stage, token, rerun)

    def _prepared_stage(
        self,
        operation: _Operation,
        stage: str,
        token: CancellationToken | None,
        rerun: list[str],
    ) -> None:
        operation.start(stage)
        try:
            self._check_cancel(
                "run", token, stage=stage, rerun=rerun
            )
            operation.terminal(stage, "pass")
        except WorkbenchError as error:
            if operation.open_stage is not None:
                operation.terminal(stage, "fail", error.error_code)
            raise

    def _write_run_artifacts(
        self,
        staging: Path,
        *,
        run_id: str,
        raw_bytes: bytes,
        resolved: dict[str, Any],
        operation: _Operation,
        commit: str,
        sources: list[dict[str, str]],
        plugins: list[dict[str, str]],
        invocation: dict[str, Any],
        token: CancellationToken | None,
        rerun: list[str],
    ) -> None:
        workload = resolved["workload"]
        seed = resolved["run"]["seed"]
        write_atomic(staging / "config.input.json", raw_bytes)
        write_atomic(
            staging / "config.resolved.json", canonical_json(resolved)
        )

        operation.start("trace")
        self._check_cancel("run", token, stage="trace", rerun=rerun)
        trace = build_trace(
            workload["name"],
            "sequential",
            seed,
            G07_CONTRACT_SHA256,
            poll=lambda: self._check_cancel(
                "run", token, stage="trace", rerun=rerun
            ),
        )
        for _ in range(0, len(trace.payload) // 40, 1024):
            time.sleep(0)
            self._check_cancel(
                "run", token, stage="trace", rerun=rerun
            )
        operation.terminal("trace", "pass")

        operation.start("direct")
        self._check_cancel("run", token, stage="direct", rerun=rerun)
        direct_values = projection(
            workload["name"],
            k=workload["k"],
            n=workload["n"],
            tile_n=workload["tile_n"],
            request_bytes=workload["request_bytes"],
            seed=seed,
            poll=lambda: self._check_cancel(
                "run", token, stage="direct", rerun=rerun
            ),
        )
        direct_bytes = pack_direct(direct_values)
        self._check_cancel("run", token, stage="direct", rerun=rerun)
        operation.terminal("direct", "pass")

        operation.start("replay")
        self._check_cancel("run", token, stage="replay", rerun=rerun)
        replay_result = replay(
            trace.payload,
            workload=workload["name"],
            k=workload["k"],
            n=workload["n"],
            tile_n=workload["tile_n"],
            request_bytes=workload["request_bytes"],
            seed=seed,
            poll=lambda: self._check_cancel(
                "run", token, stage="replay", rerun=rerun
            ),
        )
        replay_bytes = pack_replay(replay_result.values)
        self._check_cancel("run", token, stage="replay", rerun=rerun)
        if replay_bytes != direct_bytes:
            raise WorkbenchError(
                "run",
                "INTERNAL_ERROR",
                "direct and replay result bytes differ",
                stage="replay",
                rerun=rerun,
            )
        operation.terminal("replay", "pass")

        operation.start("artifacts")
        self._check_cancel("run", token, stage="artifacts", rerun=rerun)
        write_atomic(staging / "request.trace.bin", trace.payload)
        write_atomic(staging / "result.i32le.bin", direct_bytes)
        correctness = {
            "schema_version": "varp.workbench.correctness.v1",
            "trace_sha256": sha256_bytes(trace.payload),
            "direct_result_sha256": sha256_bytes(direct_bytes),
            "replay_result_sha256": sha256_bytes(replay_bytes),
            "records": replay_result.records,
            "unique_records": replay_result.unique_records,
            "tagged_bytes": replay_result.tagged_bytes,
            "contributed_bytes": replay_result.contributed_bytes,
            "agreement": True,
        }
        counters = {
            "schema_version": "varp.workbench.counters.v1",
            "request_count": replay_result.records,
            "tagged_bytes": replay_result.tagged_bytes,
            "contributed_bytes": replay_result.contributed_bytes,
            "result_count": len(direct_values),
            "direct_replay_equal": True,
        }
        write_canonical(staging / "correctness.json", correctness)
        write_canonical(staging / "counters.json", counters)
        raw_rows = _request_ledger(trace.payload)
        write_atomic(
            staging / "raw_events.csv",
            _csv_bytes(
                [
                    "request_id",
                    "sequence_id",
                    "address_bytes",
                    "length_bytes",
                    "tile_id",
                    "burst_index",
                    "burst_count",
                    "flags",
                    "data_tag",
                ],
                raw_rows,
            ),
        )
        metric_rows = [
            {
                "metric_name": name,
                "value": value,
                "unit": unit,
                "evidence_type": evidence,
            }
            for name, value, unit, evidence in (
                ("request_count", replay_result.records, "count", "measured"),
                ("trace_bytes", len(trace.payload), "bytes", "measured"),
                ("result_count", len(direct_values), "count", "reference"),
                ("result_bytes", len(direct_bytes), "bytes", "reference"),
            )
        ]
        write_atomic(
            staging / "metrics.csv",
            _csv_bytes(
                ["metric_name", "value", "unit", "evidence_type"],
                metric_rows,
            ),
        )
        report = _report_payload(run_id, resolved, counters)
        write_atomic(staging / "report.md", report)
        operation.terminal("artifacts", "pass")
        write_atomic(staging / "events.jsonl", operation.event_bytes())

        file_records = [
            {
                "path": path,
                "byte_count": (staging / path).stat().st_size,
                "sha256": sha256_file(staging / path),
            }
            for path in MANIFEST_FILE_PATHS
        ]
        manifest = {
            "schema_version": "varp.workbench.run.v1",
            "run_id": run_id,
            "status": "succeeded",
            "config_source": "canonical_input",
            "config_input_sha256": sha256_bytes(raw_bytes),
            "config_sha256": sha256_bytes(canonical_json(resolved)),
            "seed": seed,
            "producer_commit": commit,
            "g08_contract_version": G08_CONTRACT_VERSION,
            "g08_contract_sha256": G08_CONTRACT_SHA256,
            "request_contract_version": REQUEST_CONTRACT_VERSION,
            "request_contract_sha256": REQUEST_CONTRACT_SHA256,
            "source_inputs": sources,
            "plugins": plugins,
            "invocation": invocation,
            "files": file_records,
        }
        write_canonical(staging / "manifest.json", manifest)
        write_atomic(
            staging / "checksums.sha256",
            checksum_lines(staging, sorted(RUN_FILES - {"checksums.sha256"})),
        )

    def _retain_failure(
        self,
        staging: Path,
        run_id: str,
        attempt: str,
        error: WorkbenchError,
        operation: _Operation,
    ) -> WorkbenchError:
        if operation.open_stage is not None:
            stage = operation.open_stage
            try:
                operation.terminal(stage, "fail", error.error_code)
            except WorkbenchError as callback_error:
                error = callback_error
        for path in list(staging.iterdir()):
            if path.name not in {"config.input.json", "events.jsonl"}:
                if path.is_dir():
                    shutil.rmtree(path)
                else:
                    path.unlink()
        write_atomic(staging / "events.jsonl", operation.event_bytes())
        failure = self.result_root / "failures" / run_id / attempt
        error.log = str(failure.relative_to(self.project_root).as_posix())
        write_canonical(staging / "error.json", error.envelope())
        failure.parent.mkdir(parents=True, exist_ok=True)
        os.replace(staging, failure)
        return error

    def _close_interrupted_staging(
        self,
        staging: Path,
        run_id: str,
        attempt: str,
        *,
        command: str,
        rerun: list[str],
    ) -> Path:
        events_path = staging / "events.jsonl"
        events = (
            [
                strict_json_bytes(line + b"\n")
                for line in events_path.read_bytes().splitlines()
            ]
            if events_path.exists()
            else []
        )
        for index, event in enumerate(events):
            if event.get("index") != index:
                raise ValueError("interrupted event indices are not dense")
        open_stage = (
            events[-1]["stage"]
            if events and events[-1].get("status") == "start"
            else "recovery"
        )
        next_index = len(events)
        if open_stage == "recovery":
            events.append(
                {
                    "schema_version": "varp.workbench.event.v1",
                    "operation_id": f"run:{run_id}",
                    "index": next_index,
                    "command": "run",
                    "stage": "recovery",
                    "status": "start",
                    "message": "start recovery",
                }
            )
            next_index += 1
        events.append(
            {
                "schema_version": "varp.workbench.event.v1",
                "operation_id": f"run:{run_id}",
                "index": next_index,
                "command": "run",
                "stage": open_stage,
                "status": "fail",
                "message": f"fail {open_stage}: PROCESS_INTERRUPTED",
            }
        )
        write_atomic(
            events_path,
            b"".join(canonical_json(item) for item in events),
        )
        failure = self.result_root / "failures" / run_id / attempt
        if failure.exists():
            raise ValueError("interrupted failure destination exists")
        failure_relative = str(
            failure.relative_to(self.project_root).as_posix()
        )
        error = WorkbenchError(
            command,
            "PROCESS_INTERRUPTED",
            "interrupted physical run attempt",
            stage=open_stage,
            log=failure_relative,
            rerun=rerun,
        )
        for path in list(staging.iterdir()):
            if path.name not in {"config.input.json", "events.jsonl"}:
                if path.is_dir():
                    shutil.rmtree(path)
                else:
                    path.unlink()
        write_canonical(staging / "error.json", error.envelope())
        failure.parent.mkdir(parents=True, exist_ok=True)
        os.replace(staging, failure)
        return failure

    def _recover_standalone_staging(
        self,
        run_id: str,
        invocation_sha256: str,
        rerun: list[str],
    ) -> None:
        staging_root = self.result_root / ".staging/runs"
        if not staging_root.exists():
            return
        pattern = re.compile(re.escape(run_id) + r"\.([0-9]{8})")
        for staging in sorted(staging_root.iterdir()):
            match = pattern.fullmatch(staging.name)
            if match is None or not staging.is_dir() or staging.is_symlink():
                continue
            attempt = match.group(1)
            reservation = strict_json_bytes(
                (
                    self.result_root
                    / "reservations"
                    / run_id
                    / f"{attempt}.json"
                ).read_bytes()
            )
            if reservation != {
                "schema_version": "varp.workbench.reservation.v1",
                "run_id": run_id,
                "attempt": attempt,
                "invocation_sha256": invocation_sha256,
                "owner_kind": "standalone",
                "owner_id": None,
            }:
                raise ValueError("interrupted reservation mismatch")
            self._close_interrupted_staging(
                staging,
                run_id,
                attempt,
                command="run",
                rerun=rerun,
            )

    def _validate_failure(self, path: Path) -> dict[str, Any]:
        inventory = regular_inventory(path)
        if inventory not in (
            {"error.json", "events.jsonl"},
            {"config.input.json", "error.json", "events.jsonl"},
        ):
            raise ValueError("failure inventory mismatch")
        error = strict_json_bytes((path / "error.json").read_bytes())
        expected_log = str(path.relative_to(self.project_root).as_posix())
        allowed_stages = {
            "trace",
            "direct",
            "replay",
            "artifacts",
            "publish",
            "recovery",
        }
        code_stages = {
            "RUN_CANCELED": {
                "trace",
                "direct",
                "replay",
                "artifacts",
            },
            "CALLBACK_FAILED": {
                "trace",
                "direct",
                "replay",
                "artifacts",
                "publish",
            },
            "PROCESS_INTERRUPTED": allowed_stages,
            "INTERNAL_ERROR": allowed_stages - {"recovery"},
        }
        message_valid = (
            error.get("error_code") == "RUN_CANCELED"
            and error.get("message") == "run canceled"
        ) or (
            error.get("error_code") == "PROCESS_INTERRUPTED"
            and error.get("message")
            == "interrupted physical run attempt"
        ) or (
            error.get("error_code") == "CALLBACK_FAILED"
            and isinstance(error.get("message"), str)
            and re.fullmatch(
                r"event callback failed: [A-Za-z_][A-Za-z0-9_]*",
                error["message"],
            )
            is not None
        ) or (
            error.get("error_code") == "INTERNAL_ERROR"
            and isinstance(error.get("message"), str)
            and (
                error["message"] == "direct and replay result bytes differ"
                or re.fullmatch(
                    r"(run publication|run execution) failed: "
                    r"[A-Za-z_][A-Za-z0-9_]*",
                    error["message"],
                )
                is not None
            )
        )
        rerun = error.get("rerun")
        run_id = path.parent.name
        rerun_valid = (
            isinstance(rerun, list)
            and all(isinstance(item, str) for item in rerun)
            and (
                (
                    len(rerun) == 7
                    and rerun[:4]
                    == ["python", "-m", "varp.cli", "run"]
                    and rerun[-2:] == ["--run-id", run_id]
                    and not rerun[4].startswith("--")
                )
                or (
                    len(rerun) == 6
                    and rerun[:4]
                    == ["python", "-m", "varp.cli", "sweep"]
                    and rerun[-1] == "--resume"
                    and not rerun[4].startswith("--")
                )
            )
            and all(
                not Path(item).is_absolute()
                and ".." not in Path(item).parts
                for item in rerun
            )
        )
        if rerun_valid:
            input_argument = rerun[4]
            placeholder = "CONFIG" if rerun[3] == "run" else "PLAN"
            if input_argument != placeholder:
                try:
                    rerun_input, _ = project_relative_path(
                        self.project_root,
                        input_argument,
                        must_exist=True,
                        regular=True,
                    )
                    if (
                        rerun[3] == "run"
                        and "config.input.json" in inventory
                        and canonical_json(
                            strict_json_bytes(rerun_input.read_bytes())
                        )
                        != (path / "config.input.json").read_bytes()
                    ):
                        rerun_valid = False
                except (OSError, ValueError):
                    rerun_valid = False
        if set(error) != {
            "schema_version",
            "status",
            "command",
            "stage",
            "error_code",
            "message",
            "log",
            "rerun",
        } or (
            error["schema_version"] != "varp.workbench.error.v1"
            or error["status"] != "error"
            or error["command"] != "run"
            or error["error_code"] not in code_stages
            or error["stage"] not in code_stages[error["error_code"]]
            or not message_valid
            or error["log"] != expected_log
            or not rerun_valid
        ):
            raise ValueError("failure error envelope mismatch")
        events = [
            strict_json_bytes(line + b"\n")
            for line in (path / "events.jsonl").read_bytes().splitlines()
        ]
        event_fields = {
            "schema_version",
            "operation_id",
            "index",
            "command",
            "stage",
            "status",
            "message",
        }
        if not events or len(events) % 2:
            raise ValueError("failure event stream mismatch")
        for index, event in enumerate(events):
            if (
                set(event) != event_fields
                or event["schema_version"] != "varp.workbench.event.v1"
                or event["operation_id"] != f"run:{run_id}"
                or event["index"] != index
                or event["command"] != "run"
                or not isinstance(event["stage"], str)
                or not event["stage"]
            ):
                raise ValueError("failure event stream mismatch")
            if index % 2 == 0:
                if (
                    event["status"] != "start"
                    or event["message"] != f"start {event['stage']}"
                ):
                    raise ValueError("failure event start mismatch")
            else:
                start = events[index - 1]
                expected_status = "fail" if index == len(events) - 1 else "pass"
                expected_message = (
                    f"fail {event['stage']}: {error['error_code']}"
                    if expected_status == "fail"
                    else f"pass {event['stage']}"
                )
                if (
                    event["stage"] != start["stage"]
                    or event["status"] != expected_status
                    or event["message"] != expected_message
                ):
                    raise ValueError("failure event terminal mismatch")
        if events[-1]["stage"] != error["stage"]:
            raise ValueError("failure error/event stage mismatch")
        pair_stages = [
            events[index]["stage"] for index in range(0, len(events), 2)
        ]
        base_stages = ["source", "config", "plugins"]
        physical_stages = [
            "trace",
            "direct",
            "replay",
            "artifacts",
            "publish",
        ]
        if error["stage"] == "recovery":
            allowed_sequences = [["recovery"]] + [
                base_stages + physical_stages[:count] + ["recovery"]
                for count in range(5)
            ]
            if pair_stages not in allowed_sequences:
                raise ValueError("failure recovery prefix mismatch")
        else:
            expected_sequence = (
                base_stages
                + physical_stages[: physical_stages.index(error["stage"])]
                + [error["stage"]]
            )
            if pair_stages != expected_sequence:
                raise ValueError("failure stage prefix mismatch")
        if "config.input.json" in inventory:
            payload = (path / "config.input.json").read_bytes()
            if canonical_json(strict_json_bytes(payload)) != payload:
                raise ValueError("failure config is not canonical")
        return error

    def run(
        self,
        config: Path | dict,
        run_id: str,
        cancellation: CancellationToken | None = None,
    ) -> dict[str, Any]:
        config_arg = str(config) if isinstance(config, Path) else "CONFIG"
        rerun = self._rerun("run", config_arg, "--run-id", run_id)
        if RUN_ID_RE.fullmatch(run_id) is None:
            error = WorkbenchError(
                "run",
                "RUN_ID_INVALID",
                "run ID does not match the locked grammar",
                rerun=rerun,
            )
            self._emit_pre_failure("run", run_id, error)
            raise error
        operation = self._operation("run", f"run:{run_id}")
        with self._serialize(operation.operation_id):
            operation.start("source")
            try:
                self._check_cancel(
                    "run", cancellation, stage="source", rerun=rerun
                )
                commit, sources = self._producer_source("run", rerun)
                operation.terminal("source", "pass")
            except WorkbenchError as error:
                if operation.open_stage is not None:
                    operation.terminal(
                        "source", "fail", error.error_code
                    )
                raise
            except Exception as error:
                operation.terminal("source", "fail", "SOURCE_DIRTY")
                raise WorkbenchError(
                    "run",
                    "SOURCE_DIRTY",
                    str(error),
                    stage="source",
                    rerun=rerun,
                ) from None
            operation.start("config")
            try:
                self._check_cancel(
                    "run", cancellation, stage="config", rerun=rerun
                )
                raw, raw_bytes, config_path, _ = self._load_json_input(
                    "run",
                    config,
                    tracked=True,
                    commit=commit,
                    kind="CONFIG",
                )
                rerun = self._rerun(
                    "run", config_path or "CONFIG", "--run-id", run_id
                )
                resolved = self._resolve_config("run", raw, rerun)
                operation.terminal("config", "pass")
            except WorkbenchError as error:
                if operation.open_stage is not None:
                    operation.terminal(
                        "config", "fail", error.error_code
                    )
                raise
            operation.start("plugins")
            try:
                self._check_cancel(
                    "run", cancellation, stage="plugins", rerun=rerun
                )
                plugins = self._plugin_records(resolved, "run", rerun)
                operation.terminal("plugins", "pass")
            except WorkbenchError as error:
                if operation.open_stage is not None:
                    operation.terminal(
                        "plugins", "fail", error.error_code
                    )
                raise
            config_sha = sha256_bytes(canonical_json(resolved))
            invocation = {
                "command": "run",
                "config_sha256": config_sha,
                "run_id": run_id,
            }
            invocation_sha = sha256_bytes(canonical_json(invocation))
            run_lock, failure_lock, destination = self._run_paths(run_id)
            try:
                with lock_paths([run_lock, failure_lock]):
                    self._binding(
                        run_id, config_sha, invocation_sha, rerun
                    )
                    self._recover_standalone_staging(
                        run_id, invocation_sha, rerun
                    )
                    if destination.exists():
                        try:
                            self._validate_run(destination)
                            manifest = strict_json_bytes(
                                (destination / "manifest.json").read_bytes()
                            )
                            if manifest["invocation"] != invocation:
                                raise ValueError("invocation mismatch")
                        except Exception as error:
                            raise WorkbenchError(
                                "run",
                                "EXISTING_RUN_INVALID",
                                str(error),
                                rerun=rerun,
                            ) from None
                        self._complete_idempotent_events(
                            operation, cancellation, rerun
                        )
                        return {
                            "schema_version": "varp.workbench.run-result.v1",
                            "command": "run",
                            "status": "success",
                            "run_id": run_id,
                            "root": str(
                                destination.relative_to(
                                    self.project_root
                                ).as_posix()
                            ),
                            "manifest_sha256": sha256_file(
                                destination / "manifest.json"
                            ),
                            "idempotent": True,
                        }
                    attempt = self._next_reservation(
                        run_id,
                        invocation_sha,
                        owner_kind="standalone",
                        owner_id=None,
                    )
                    staging = (
                        self.result_root
                        / ".staging/runs"
                        / f"{run_id}.{attempt}"
                    )
                    if staging.exists():
                        raise WorkbenchError(
                            "run",
                            "PROCESS_INTERRUPTED",
                            "reserved staging path already exists",
                            stage="recovery",
                            rerun=rerun,
                        )
                    staging.mkdir(parents=True)
                    operation.bind_sink(staging / "events.jsonl")
                    try:
                        self._write_run_artifacts(
                            staging,
                            run_id=run_id,
                            raw_bytes=raw_bytes,
                            resolved=resolved,
                            operation=operation,
                            commit=commit,
                            sources=sources,
                            plugins=plugins,
                            invocation=invocation,
                            token=cancellation,
                            rerun=rerun,
                        )
                        self._validate_run(staging)
                        destination.parent.mkdir(parents=True, exist_ok=True)
                        try:
                            os.replace(staging, destination)
                        except Exception as error:
                            operation.start("publish")
                            raise WorkbenchError(
                                "run",
                                "INTERNAL_ERROR",
                                f"run publication failed: {type(error).__name__}",
                                stage="publish",
                                rerun=rerun,
                            ) from None
                    except WorkbenchError as error:
                        raise self._retain_failure(
                            staging, run_id, attempt, error, operation
                        )
                    except Exception as error:
                        wrapped = WorkbenchError(
                            "run",
                            "INTERNAL_ERROR",
                            f"run execution failed: {type(error).__name__}",
                            stage=operation.open_stage or "artifacts",
                            rerun=rerun,
                        )
                        raise self._retain_failure(
                            staging, run_id, attempt, wrapped, operation
                        ) from None
            except LockTimeoutError as error:
                raise WorkbenchError(
                    "run",
                    "LOCK_TIMEOUT",
                    str(error),
                    stage="source",
                    rerun=rerun,
                ) from None
            return {
                "schema_version": "varp.workbench.run-result.v1",
                "command": "run",
                "status": "success",
                "run_id": run_id,
                "root": str(
                    destination.relative_to(self.project_root).as_posix()
                ),
                "manifest_sha256": sha256_file(
                    destination / "manifest.json"
                ),
                "idempotent": False,
            }

    def _resolve_run(self, value: Path | str) -> Path:
        raw = Path(value)
        if (
            len(raw.parts) == 1
            and RUN_ID_RE.fullmatch(str(value)) is not None
        ):
            path = self.result_root / "runs" / str(value)
        else:
            path, _ = project_relative_path(
                self.project_root, raw, must_exist=True
            )
        if not path.is_dir() or path.is_symlink():
            raise ValueError("run target is not a nonsymlink directory")
        return path

    def _resolve_target(self, value: Path | str) -> Path:
        raw = Path(value)
        if (
            len(raw.parts) == 1
            and RUN_ID_RE.fullmatch(str(value)) is not None
        ):
            path = self.result_root / "runs" / str(value)
        else:
            path, _ = project_relative_path(
                self.project_root, raw, must_exist=True
            )
        if not path.is_dir() or path.is_symlink():
            raise ValueError("target is not a nonsymlink directory")
        return path

    def _validate_run(
        self, run: Path, *, verify_source: bool = True
    ) -> dict[str, Any]:
        if regular_inventory(run) != RUN_FILES:
            raise ValueError("run inventory mismatch")
        verify_checksum_file(run, RUN_FILES - {"checksums.sha256"})
        manifest = strict_json_bytes((run / "manifest.json").read_bytes())
        expected_fields = {
            "schema_version",
            "run_id",
            "status",
            "config_source",
            "config_input_sha256",
            "config_sha256",
            "seed",
            "producer_commit",
            "g08_contract_version",
            "g08_contract_sha256",
            "request_contract_version",
            "request_contract_sha256",
            "source_inputs",
            "plugins",
            "invocation",
            "files",
        }
        if set(manifest) != expected_fields:
            raise ValueError("manifest field closure mismatch")
        if (
            manifest["schema_version"] != "varp.workbench.run.v1"
            or manifest["status"] != "succeeded"
            or manifest["config_source"] != "canonical_input"
            or not isinstance(manifest["run_id"], str)
            or RUN_ID_RE.fullmatch(manifest["run_id"]) is None
            or not isinstance(manifest["producer_commit"], str)
            or re.fullmatch(
                r"[0-9a-f]{40}", manifest["producer_commit"]
            ) is None
            or manifest["g08_contract_version"] != G08_CONTRACT_VERSION
            or manifest["g08_contract_sha256"] != G08_CONTRACT_SHA256
            or manifest["request_contract_version"]
            != REQUEST_CONTRACT_VERSION
            or manifest["request_contract_sha256"]
            != REQUEST_CONTRACT_SHA256
        ):
            raise ValueError("manifest identity mismatch")
        config_input = (run / "config.input.json").read_bytes()
        raw = strict_json_bytes(config_input)
        if canonical_json(raw) != config_input:
            raise ValueError("config input is not canonical")
        resolved = self._resolve_config(
            "validate",
            raw,
            self._rerun("validate", manifest["run_id"]),
        )
        if manifest["seed"] != resolved["run"]["seed"]:
            raise ValueError("manifest seed mismatch")
        if canonical_json(resolved) != (
            run / "config.resolved.json"
        ).read_bytes():
            raise ValueError("resolved config mismatch")
        if sha256_bytes(config_input) != manifest["config_input_sha256"]:
            raise ValueError("input digest mismatch")
        if (
            sha256_bytes(canonical_json(resolved))
            != manifest["config_sha256"]
        ):
            raise ValueError("config digest mismatch")
        expected_files = [
            {
                "path": path,
                "byte_count": (run / path).stat().st_size,
                "sha256": sha256_file(run / path),
            }
            for path in MANIFEST_FILE_PATHS
        ]
        if manifest["files"] != expected_files:
            raise ValueError("manifest file records mismatch")
        if manifest["source_inputs"] != sorted(
            manifest["source_inputs"], key=lambda item: item["path"]
        ):
            raise ValueError("source inputs are not sorted")
        if any(
            set(item) != {"path", "mode", "sha256"}
            or item["mode"] not in {"100644", "100755"}
            or re.fullmatch(r"[0-9a-f]{64}", item["sha256"]) is None
            for item in manifest["source_inputs"]
        ):
            raise ValueError("source input record closure mismatch")
        if verify_source:
            if (
                source_inputs(
                    self.project_root, manifest["producer_commit"]
                )
                != manifest["source_inputs"]
            ):
                raise ValueError("producer source blob closure mismatch")
        correctness = strict_json_bytes(
            (run / "correctness.json").read_bytes()
        )
        counters = strict_json_bytes((run / "counters.json").read_bytes())
        workload = resolved["workload"]
        trace_bytes = (run / "request.trace.bin").read_bytes()
        direct_values = projection(
            workload["name"],
            k=workload["k"],
            n=workload["n"],
            tile_n=workload["tile_n"],
            request_bytes=workload["request_bytes"],
            seed=resolved["run"]["seed"],
        )
        replay_result = replay(
            trace_bytes,
            workload=workload["name"],
            k=workload["k"],
            n=workload["n"],
            tile_n=workload["tile_n"],
            request_bytes=workload["request_bytes"],
            seed=resolved["run"]["seed"],
        )
        expected_result = pack_direct(direct_values)
        if (
            expected_result != pack_replay(replay_result.values)
            or expected_result != (run / "result.i32le.bin").read_bytes()
        ):
            raise ValueError("independent direct/replay validation failed")
        expected_correctness = {
            "schema_version": "varp.workbench.correctness.v1",
            "trace_sha256": sha256_bytes(trace_bytes),
            "direct_result_sha256": sha256_bytes(expected_result),
            "replay_result_sha256": sha256_bytes(
                pack_replay(replay_result.values)
            ),
            "records": replay_result.records,
            "unique_records": replay_result.unique_records,
            "tagged_bytes": replay_result.tagged_bytes,
            "contributed_bytes": replay_result.contributed_bytes,
            "agreement": True,
        }
        if correctness != expected_correctness:
            raise ValueError("correctness reconstruction mismatch")
        expected_counters = {
            "schema_version": "varp.workbench.counters.v1",
            "request_count": replay_result.records,
            "tagged_bytes": replay_result.tagged_bytes,
            "contributed_bytes": replay_result.contributed_bytes,
            "result_count": len(direct_values),
            "direct_replay_equal": True,
        }
        if counters != expected_counters:
            raise ValueError("counter reconstruction mismatch")
        expected_invocation = {
            "command": "run",
            "config_sha256": manifest["config_sha256"],
            "run_id": manifest["run_id"],
        }
        if manifest["invocation"] != expected_invocation:
            raise ValueError("run invocation closure mismatch")
        source_by_path = {
            item["path"]: item for item in manifest["source_inputs"]
        }
        references = [
            ("workload", resolved["workload"]),
            ("queue", resolved["policies"]["queue"]),
            ("mapping", resolved["policies"]["mapping"]),
            ("prefetch", resolved["policies"]["prefetch"]),
        ]
        expected_plugins: list[dict[str, str]] = []
        for kind, reference in references:
            relative = f"plugins/{kind}/{reference['name']}/manifest.json"
            source_record = source_by_path.get(relative)
            if source_record is None:
                raise ValueError("plugin manifest absent from source closure")
            if verify_source:
                payload = subprocess.run(
                    [
                        "git",
                        "show",
                        f"{manifest['producer_commit']}:{relative}",
                    ],
                    cwd=self.project_root,
                    capture_output=True,
                    check=True,
                ).stdout
            else:
                payload = (self.project_root / relative).read_bytes()
            plugin_manifest = strict_json_bytes(payload)
            if (
                sha256_bytes(payload) != source_record["sha256"]
                or plugin_manifest["kind"] != kind
                or plugin_manifest["name"] != reference["name"]
                or plugin_manifest["api_version"]
                != reference["api_version"]
                or plugin_manifest["implementation_version"]
                != reference["implementation_version"]
            ):
                raise ValueError("producer plugin identity mismatch")
            expected_plugins.append(
                {
                    "kind": kind,
                    "name": reference["name"],
                    "api_version": reference["api_version"],
                    "implementation_version": reference[
                        "implementation_version"
                    ],
                    "manifest_sha256": sha256_bytes(payload),
                }
            )
        if manifest["plugins"] != expected_plugins:
            raise ValueError("plugin identity reconstruction mismatch")
        expected_events: list[dict[str, Any]] = []
        index = 0
        for stage in (
            "source",
            "config",
            "plugins",
            "trace",
            "direct",
            "replay",
            "artifacts",
        ):
            for status in ("start", "pass"):
                expected_events.append(
                    {
                        "schema_version": "varp.workbench.event.v1",
                        "operation_id": f"run:{manifest['run_id']}",
                        "index": index,
                        "command": "run",
                        "stage": stage,
                        "status": status,
                        "message": f"{status} {stage}",
                    }
                )
                index += 1
        expected_event_bytes = b"".join(
            canonical_json(item) for item in expected_events
        )
        if (run / "events.jsonl").read_bytes() != expected_event_bytes:
            raise ValueError("successful event stream mismatch")
        expected_ledger = _csv_bytes(
            [
                "request_id",
                "sequence_id",
                "address_bytes",
                "length_bytes",
                "tile_id",
                "burst_index",
                "burst_count",
                "flags",
                "data_tag",
            ],
            _request_ledger(trace_bytes),
        )
        if (run / "raw_events.csv").read_bytes() != expected_ledger:
            raise ValueError("request ledger reconstruction mismatch")
        expected_metrics = _csv_bytes(
            ["metric_name", "value", "unit", "evidence_type"],
            [
                {
                    "metric_name": "request_count",
                    "value": replay_result.records,
                    "unit": "count",
                    "evidence_type": "measured",
                },
                {
                    "metric_name": "trace_bytes",
                    "value": len(trace_bytes),
                    "unit": "bytes",
                    "evidence_type": "measured",
                },
                {
                    "metric_name": "result_count",
                    "value": len(direct_values),
                    "unit": "count",
                    "evidence_type": "reference",
                },
                {
                    "metric_name": "result_bytes",
                    "value": len(expected_result),
                    "unit": "bytes",
                    "evidence_type": "reference",
                },
            ],
        )
        if (run / "metrics.csv").read_bytes() != expected_metrics:
            raise ValueError("descriptive metrics reconstruction mismatch")
        if (run / "report.md").read_bytes() != _report_payload(
            manifest["run_id"], resolved, counters
        ):
            raise ValueError("deterministic report mismatch")
        return manifest

    def _validate_export(self, root: Path) -> dict[str, Any]:
        expected = (
            RUN_FILES - {"checksums.sha256"}
        ) | {"export.json", "checksums.sha256"}
        if regular_inventory(root) != expected:
            raise ValueError("export inventory mismatch")
        verify_checksum_file(root, expected - {"checksums.sha256"})
        export = strict_json_bytes((root / "export.json").read_bytes())
        if set(export) != {
            "schema_version",
            "run_id",
            "source_inputs_sha256",
            "producer_commit",
            "g08_contract_version",
            "g08_contract_sha256",
            "files",
        } or export["schema_version"] != "varp.workbench.export.v1":
            raise ValueError("export field closure mismatch")
        copied = sorted(RUN_FILES - {"checksums.sha256"})
        expected_files = [
            {
                "path": path,
                "byte_count": (root / path).stat().st_size,
                "sha256": sha256_file(root / path),
            }
            for path in copied
        ]
        if export["files"] != expected_files:
            raise ValueError("export file records mismatch")
        manifest = strict_json_bytes((root / "manifest.json").read_bytes())
        if (
            export["run_id"] != manifest["run_id"]
            or export["producer_commit"] != manifest["producer_commit"]
            or export["g08_contract_version"] != G08_CONTRACT_VERSION
            or export["g08_contract_sha256"] != G08_CONTRACT_SHA256
            or export["source_inputs_sha256"]
            != sha256_bytes(canonical_json(manifest["source_inputs"]))
        ):
            raise ValueError("export provenance mismatch")
        with tempfile.TemporaryDirectory(
            prefix="varp-g08-export-validate-"
        ) as temporary:
            reconstructed = Path(temporary)
            for path in copied:
                shutil.copyfile(root / path, reconstructed / path)
            write_atomic(
                reconstructed / "checksums.sha256",
                checksum_lines(reconstructed, copied),
            )
            self._validate_run(reconstructed)
        return export

    def validate(self, target: Path | str) -> dict[str, Any]:
        try:
            supplied = Path(target)
            candidate = (
                (self.project_root / supplied).resolve(strict=False)
                if not supplied.is_absolute()
                else supplied
            )
            if candidate.is_file():
                raw, raw_bytes, _, _ = self._load_json_input(
                    "validate",
                    supplied,
                    tracked=False,
                    commit=None,
                    kind="CONFIG",
                )
                validated_config = self._resolve_config(
                    "validate",
                    raw,
                    self._rerun("validate", str(target)),
                )
                self._plugin_records(
                    validated_config,
                    "validate",
                    self._rerun("validate", str(target)),
                )
                identity = {
                    "identity": sha256_bytes(
                        canonical_json(validated_config)
                    )
                }
                kind = "config"
                resolved_target = candidate
                checks = [
                    {"name": "parse", "status": "pass"},
                    {"name": "schema", "status": "pass"},
                    {"name": "plugins", "status": "pass"},
                    {"name": "canonical", "status": "pass"},
                ]
            else:
                resolved_target = self._resolve_target(target)
                if (resolved_target / "export.json").exists():
                    identity = self._validate_export(resolved_target)
                    kind = "export"
                    checks = [
                        {"name": "inventory", "status": "pass"},
                        {"name": "checksums", "status": "pass"},
                        {"name": "export_manifest", "status": "pass"},
                        {"name": "run_semantics", "status": "pass"},
                    ]
                else:
                    identity = self._validate_run(resolved_target)
                    kind = "run"
                    checks = [
                        {"name": "inventory", "status": "pass"},
                        {"name": "checksums", "status": "pass"},
                        {"name": "manifest", "status": "pass"},
                        {"name": "source_blobs", "status": "pass"},
                        {"name": "plugins", "status": "pass"},
                        {"name": "events", "status": "pass"},
                        {"name": "csv", "status": "pass"},
                        {"name": "direct_replay", "status": "pass"},
                        {"name": "report", "status": "pass"},
                    ]
                identity["identity"] = identity["run_id"]
            operation_id = (
                "validate:"
                + sha256_bytes(
                    canonical_json(
                        {"kind": kind, "identity": identity["identity"]}
                    )
                )[:16]
            )
        except WorkbenchError as error:
            self._emit_pre_failure("validate", target, error)
            raise
        except Exception as error:
            safe = sha256_bytes(
                b"path\0" + str(target).encode("utf-8")
            )[:16]
            operation = self._operation(
                "validate", f"pre:validate:{safe}"
            )
            with self._serialize(operation.operation_id):
                operation.start("validate")
                code = (
                    "CHECKSUM_MISMATCH"
                    if "checksum" in str(error).lower()
                    else "MANIFEST_MISMATCH"
                )
                operation.terminal("validate", "fail", code)
            raise WorkbenchError(
                "validate",
                code,
                str(error),
                stage="validate",
                rerun=self._rerun("validate", str(target)),
            ) from None
        operation = self._operation("validate", operation_id)
        with self._serialize(operation_id):
            operation.start("validate")
            try:
                operation.terminal("validate", "pass")
                return {
                    "schema_version": "varp.workbench.validate.v1",
                    "command": "validate",
                    "status": "success",
                    "target_kind": kind,
                    "identity": identity["identity"],
                    "checks": checks,
                    "valid": True,
                }
            except WorkbenchError:
                raise
            except Exception as error:
                code = (
                    "CHECKSUM_MISMATCH"
                    if "checksum" in str(error).lower()
                    else "MANIFEST_MISMATCH"
                )
                if operation.open_stage is not None:
                    operation.terminal("validate", "fail", code)
                raise WorkbenchError(
                    "validate",
                    code,
                    str(error),
                    stage="validate",
                    rerun=self._rerun("validate", str(target)),
                ) from None

    def compare(self, runs: list[Path | str]) -> dict[str, Any]:
        if len(runs) < 2:
            error = WorkbenchError(
                "compare",
                "COMPARE_ARITY",
                "compare requires at least two runs",
                rerun=self._rerun("compare", "RUN", "RUN"),
            )
            self._emit_pre_failure("compare", {"runs": list(map(str, runs))}, error)
            raise error
        resolved: list[tuple[Path, dict[str, Any]]] = []
        try:
            for value in runs:
                path = self._resolve_run(value)
                resolved.append((path, self._validate_run(path)))
        except Exception as error:
            wrapped = WorkbenchError(
                "compare",
                "COMPARE_INVALID",
                str(error),
                rerun=self._rerun("compare", *(str(item) for item in runs)),
            )
            self._emit_pre_failure(
                "compare", {"runs": list(map(str, runs))}, wrapped
            )
            raise wrapped from None
        ids = sorted(manifest["run_id"] for _, manifest in resolved)
        operation = self._operation(
            "compare",
            "compare:" + sha256_bytes(canonical_json(ids))[:16],
        )
        with self._serialize(operation.operation_id):
            operation.start("compare")
            ordered = sorted(resolved, key=lambda item: item[1]["run_id"])
            rows: list[dict[str, Any]] = []
            for path, manifest in ordered:
                config = strict_json_bytes(
                    (path / "config.resolved.json").read_bytes()
                )
                metric_reader = csv.DictReader(
                    io.StringIO(
                        (path / "metrics.csv").read_text(encoding="utf-8")
                    )
                )
                metrics = {
                    row["metric_name"]: int(row["value"])
                    for row in metric_reader
                }
                rows.append(
                    {
                        "run_id": manifest["run_id"],
                        "config_sha256": manifest["config_sha256"],
                        "workload": config["workload"]["name"],
                        "plugin_sha256": sha256_bytes(
                            canonical_json(manifest["plugins"])
                        ),
                        "result_sha256": sha256_file(
                            path / "result.i32le.bin"
                        ),
                        **metrics,
                    }
                )
            baseline = rows[0]
            metric_names = [
                "request_count",
                "trace_bytes",
                "result_count",
                "result_bytes",
            ]
            deltas = [
                {
                    "run_id": row["run_id"],
                    **{
                        name: row[name] - baseline[name]
                        for name in metric_names
                    },
                }
                for row in rows
            ]
            operation.terminal("compare", "pass")
            return {
                "schema_version": "varp.workbench.compare.v1",
                "command": "compare",
                "status": "success",
                "run_ids": [row["run_id"] for row in rows],
                "columns": [
                    "run_id",
                    "config_sha256",
                    "workload",
                    "plugin_sha256",
                    "result_sha256",
                    *metric_names,
                ],
                "rows": rows,
                "deltas": deltas,
            }

    def report(
        self, run: Path | str, output: Path | None = None
    ) -> dict[str, Any]:
        try:
            path = self._resolve_run(run)
            manifest = self._validate_run(path)
            config = strict_json_bytes(
                (path / "config.resolved.json").read_bytes()
            )
            counters = strict_json_bytes(
                (path / "counters.json").read_bytes()
            )
            payload = _report_payload(
                manifest["run_id"], config, counters
            )
            if payload != (path / "report.md").read_bytes():
                raise ValueError("regenerated report differs")
        except Exception as error:
            wrapped = WorkbenchError(
                "report",
                "REPORT_MISMATCH",
                str(error),
                stage="report",
                rerun=self._rerun("report", str(run)),
            )
            self._emit_pre_failure("report", run, wrapped)
            raise wrapped from None
        operation = self._operation("report", f"report:{manifest['run_id']}")
        with self._serialize(operation.operation_id):
            operation.start("report")
            output_path: str | None = None
            if output is not None:
                try:
                    destination, output_path = project_relative_path(
                        self.project_root, output, absent=True
                    )
                    write_atomic_absent(destination, payload)
                except FileExistsError:
                    operation.terminal(
                        "report", "fail", "REPORT_OUTPUT_EXISTS"
                    )
                    raise WorkbenchError(
                        "report",
                        "REPORT_OUTPUT_EXISTS",
                        "report output already exists",
                        stage="report",
                        rerun=self._rerun(
                            "report",
                            str(run),
                            "--output",
                            str(output),
                        ),
                    ) from None
                except Exception as error:
                    operation.terminal(
                        "report", "fail", "REPORT_MISMATCH"
                    )
                    raise WorkbenchError(
                        "report",
                        "REPORT_MISMATCH",
                        f"report publication failed: {type(error).__name__}",
                        stage="report",
                        rerun=self._rerun(
                            "report",
                            str(run),
                            "--output",
                            str(output),
                        ),
                    ) from None
            operation.terminal("report", "pass")
            return {
                "schema_version": "varp.workbench.report.v1",
                "command": "report",
                "status": "success",
                "run_id": manifest["run_id"],
                "report_sha256": sha256_bytes(payload),
                "output": output_path,
            }

    @staticmethod
    def _directory_content_digest(root: Path) -> str:
        digest = hashlib.sha256()
        for path in sorted(
            root.rglob("*"),
            key=lambda item: item.relative_to(root).as_posix(),
        ):
            relative = path.relative_to(root).as_posix().encode("utf-8")
            digest.update(len(relative).to_bytes(8, "big"))
            digest.update(relative)
            if path.is_symlink():
                target = os.readlink(path).encode("utf-8")
                digest.update(b"L")
                digest.update(len(target).to_bytes(8, "big"))
                digest.update(target)
            elif path.is_dir():
                digest.update(b"D")
            elif path.is_file():
                digest.update(b"F")
                with path.open("rb") as stream:
                    for block in iter(
                        lambda: stream.read(1024 * 1024), b""
                    ):
                        digest.update(block)
            else:
                digest.update(b"O")
                digest.update(path.lstat().st_mode.to_bytes(8, "big"))
        return digest.hexdigest()

    def evidence(self, run: Path | str, output: Path) -> dict[str, Any]:
        try:
            source = self._resolve_run(run)
            manifest = self._validate_run(source)
        except Exception as error:
            wrapped = WorkbenchError(
                "evidence",
                "EVIDENCE_EXPORT_FAILED",
                str(error),
                stage="evidence",
                rerun=self._rerun(
                    "evidence", str(run), "--output", str(output)
                ),
            )
            self._emit_pre_failure("evidence", run, wrapped)
            raise wrapped from None
        operation = self._operation(
            "evidence", f"evidence:{manifest['run_id']}"
        )
        with self._serialize(operation.operation_id):
            operation.start("evidence")
            try:
                destination, relative = project_relative_path(
                    self.project_root, output, absent=True
                )
            except FileExistsError:
                operation.terminal(
                    "evidence",
                    "fail",
                    "EVIDENCE_DESTINATION_EXISTS",
                )
                raise WorkbenchError(
                    "evidence",
                    "EVIDENCE_DESTINATION_EXISTS",
                    "evidence destination already exists",
                    stage="evidence",
                    rerun=self._rerun(
                        "evidence",
                        str(run),
                        "--output",
                        str(output),
                    ),
                ) from None
            except Exception as error:
                operation.terminal(
                    "evidence", "fail", "EVIDENCE_EXPORT_FAILED"
                )
                raise WorkbenchError(
                    "evidence",
                    "EVIDENCE_EXPORT_FAILED",
                    str(error),
                    stage="evidence",
                    rerun=self._rerun(
                        "evidence",
                        str(run),
                        "--output",
                        str(output),
                    ),
                ) from None
            staging: Path | None = None
            try:
                destination.parent.mkdir(parents=True, exist_ok=True)
                staging = Path(
                    tempfile.mkdtemp(
                        dir=destination.parent,
                        prefix=f".{destination.name}.",
                        suffix=".staging",
                    )
                )
                for item in sorted(RUN_FILES - {"checksums.sha256"}):
                    shutil.copyfile(source / item, staging / item)
                sources_sha = sha256_bytes(
                    canonical_json(manifest["source_inputs"])
                )
                files = [
                    {
                        "path": item,
                        "byte_count": (staging / item).stat().st_size,
                        "sha256": sha256_file(staging / item),
                    }
                    for item in sorted(RUN_FILES - {"checksums.sha256"})
                ]
                write_canonical(
                    staging / "export.json",
                    {
                        "schema_version": "varp.workbench.export.v1",
                        "run_id": manifest["run_id"],
                        "source_inputs_sha256": sources_sha,
                        "producer_commit": manifest["producer_commit"],
                        "g08_contract_version": G08_CONTRACT_VERSION,
                        "g08_contract_sha256": G08_CONTRACT_SHA256,
                        "files": files,
                    },
                )
                covered = sorted(
                    (RUN_FILES - {"checksums.sha256"}) | {"export.json"}
                )
                write_atomic(
                    staging / "checksums.sha256",
                    checksum_lines(staging, covered),
                )
                self._validate_export(staging)
                rename_absent(staging, destination)
                operation.terminal("evidence", "pass")
            except WorkbenchError:
                raise
            except FileExistsError:
                if staging is not None and staging.is_dir():
                    shutil.rmtree(staging)
                if operation.open_stage is not None:
                    operation.terminal(
                        "evidence",
                        "fail",
                        "EVIDENCE_DESTINATION_EXISTS",
                    )
                raise WorkbenchError(
                    "evidence",
                    "EVIDENCE_DESTINATION_EXISTS",
                    "evidence destination already exists",
                    stage="evidence",
                    rerun=self._rerun(
                        "evidence", str(run), "--output", str(output)
                    ),
                ) from None
            except Exception as error:
                if staging is not None and (
                    staging.exists() or staging.is_symlink()
                ):
                    failure_root = (
                        self.result_root / "export_failures"
                    )
                    failure_root.mkdir(parents=True, exist_ok=True)
                    if staging.is_symlink() or not staging.is_dir():
                        staging.unlink()
                    else:
                        digest = self._directory_content_digest(staging)
                        retained = failure_root / digest
                        if retained.exists():
                            if (
                                not retained.is_dir()
                                or retained.is_symlink()
                                or self._directory_content_digest(retained)
                                != digest
                            ):
                                raise WorkbenchError(
                                    "evidence",
                                    "EVIDENCE_EXPORT_FAILED",
                                    "evidence failure retention collision",
                                    stage="evidence",
                                    rerun=self._rerun(
                                        "evidence",
                                        str(run),
                                        "--output",
                                        str(output),
                                    ),
                                ) from None
                            shutil.rmtree(staging)
                        else:
                            os.rename(staging, retained)
                if operation.open_stage is not None:
                    operation.terminal(
                        "evidence", "fail", "EVIDENCE_EXPORT_FAILED"
                    )
                raise WorkbenchError(
                    "evidence",
                    "EVIDENCE_EXPORT_FAILED",
                    f"evidence export failed: {type(error).__name__}",
                    stage="evidence",
                    rerun=self._rerun(
                        "evidence", str(run), "--output", str(output)
                    ),
                ) from None
            return {
                "schema_version": "varp.workbench.evidence.v1",
                "command": "evidence",
                "status": "success",
                "run_id": manifest["run_id"],
                "output": relative,
                "export_manifest_sha256": sha256_file(
                    destination / "export.json"
                ),
                "checksum_entries": 12,
                "exported": True,
            }

    def stop(self, token: CancellationToken) -> dict[str, Any]:
        token.cancel()
        return {
            "schema_version": "varp.workbench.stop.v1",
            "command": "stop",
            "status": "success",
            "canceled": True,
        }

    def _snapshot(
        self,
        sweep_root: Path,
        cases: list[dict[str, Any]],
        attempts: list[dict[str, Any]],
        binding: dict[str, Any],
        base_sha: str,
    ) -> str:
        current_path = sweep_root / "CURRENT"
        parent = (
            current_path.read_text(encoding="ascii").strip()
            if current_path.exists()
            else None
        )
        version = f"{(int(parent) + 1) if parent is not None else 0:08d}"
        final = sweep_root / "snapshots" / version
        staging = sweep_root / f".snapshot-{version}-{os.getpid()}"
        if staging.exists() or final.exists():
            raise ValueError("snapshot version already exists")
        final.parent.mkdir(parents=True, exist_ok=True)
        staging.mkdir(parents=True)
        attempts_payload = b"".join(
            canonical_json(item) for item in attempts
        )
        cases_payload = b"".join(canonical_json(item) for item in cases)
        counts = {
            status: sum(item["status"] == status for item in cases)
            for status in (
                "pending",
                "running",
                "invalid_config",
                "execution_failed",
                "canceled",
                "succeeded",
                "skipped",
            )
        }
        summary = {
            "schema_version": "varp.workbench.sweep-summary.v1",
            "total": len(cases),
            **counts,
        }
        write_atomic(staging / "attempts.jsonl", attempts_payload)
        write_atomic(staging / "cases.jsonl", cases_payload)
        write_canonical(staging / "summary.json", summary)
        state = {
            "schema_version": "varp.workbench.sweep-state.v1",
            "version": version,
            "parent_version": parent,
            "plan_sha256": binding["plan_sha256"],
            "binding_sha256": sha256_bytes(canonical_json(binding)),
            "base_config_sha256": base_sha,
            "attempts_sha256": sha256_bytes(attempts_payload),
            "cases_sha256": sha256_bytes(cases_payload),
            "summary_sha256": sha256_file(staging / "summary.json"),
        }
        write_canonical(staging / "state.json", state)
        covered = {
            "attempts.jsonl",
            "cases.jsonl",
            "state.json",
            "summary.json",
        }
        write_atomic(
            staging / "checksums.sha256",
            checksum_lines(staging, sorted(covered)),
        )
        verify_checksum_file(staging, covered)
        if parent is None:
            write_atomic(
                current_path, f"{version}\n".encode("ascii")
            )
        self._validate_sweep_history(
            sweep_root,
            current_override=version,
            candidate=(version, staging),
        )
        os.replace(staging, final)
        write_atomic(current_path, f"{version}\n".encode("ascii"))
        return version

    def _read_snapshot(
        self, sweep_root: Path
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str]:
        for stale in sweep_root.glob(".snapshot-*"):
            failure_root = (
                self.result_root
                / "sweep_failures"
                / sweep_root.name
            )
            failure_root.mkdir(parents=True, exist_ok=True)
            digest = sha256_bytes(stale.name.encode("utf-8"))
            os.replace(stale, failure_root / digest)
        version = (sweep_root / "CURRENT").read_text(
            encoding="ascii"
        ).strip()
        if re.fullmatch(r"[0-9]{8}", version) is None:
            raise ValueError("invalid sweep CURRENT")
        snapshot_root = sweep_root / "snapshots"
        versions = sorted(
            path.name
            for path in snapshot_root.iterdir()
            if path.is_dir()
            and not path.is_symlink()
            and re.fullmatch(r"[0-9]{8}", path.name)
        )
        later = [item for item in versions if int(item) > int(version)]
        if later:
            expected = f"{int(version) + 1:08d}"
            if later != [expected]:
                raise ValueError(
                    "multiple or noncontiguous orphan sweep snapshots"
                )
            orphan = snapshot_root / expected
            orphan_files = {
                "attempts.jsonl",
                "cases.jsonl",
                "state.json",
                "summary.json",
                "checksums.sha256",
            }
            if regular_inventory(orphan) != orphan_files:
                raise ValueError("orphan sweep snapshot inventory mismatch")
            verify_checksum_file(
                orphan, orphan_files - {"checksums.sha256"}
            )
            orphan_state = strict_json_bytes(
                (orphan / "state.json").read_bytes()
            )
            if (
                orphan_state.get("version") != expected
                or orphan_state.get("parent_version") != version
            ):
                raise ValueError("orphan sweep parent mismatch")
            self._validate_sweep_history(
                sweep_root, current_override=expected
            )
            write_atomic(
                sweep_root / "CURRENT", f"{expected}\n".encode("ascii")
            )
            version = expected
        root = sweep_root / "snapshots" / version
        expected = {
            "attempts.jsonl",
            "cases.jsonl",
            "state.json",
            "summary.json",
            "checksums.sha256",
        }
        if regular_inventory(root) != expected:
            raise ValueError("sweep snapshot inventory mismatch")
        verify_checksum_file(root, expected - {"checksums.sha256"})

        def jsonl(name: str) -> list[dict[str, Any]]:
            payload = (root / name).read_bytes()
            if not payload:
                return []
            return [
                strict_json_bytes(line + b"\n")
                for line in payload.splitlines()
            ]

        cases = jsonl("cases.jsonl")
        attempts = jsonl("attempts.jsonl")
        state = strict_json_bytes((root / "state.json").read_bytes())
        binding_bytes = (sweep_root / "binding.json").read_bytes()
        base_bytes = (sweep_root / "base_config.input.json").read_bytes()
        plan_bytes = (sweep_root / "plan.json").read_bytes()
        if (
            state["version"] != version
            or state["cases_sha256"]
            != sha256_file(root / "cases.jsonl")
            or state["attempts_sha256"]
            != sha256_file(root / "attempts.jsonl")
            or state["summary_sha256"]
            != sha256_file(root / "summary.json")
            or state["binding_sha256"] != sha256_bytes(binding_bytes)
            or state["base_config_sha256"] != sha256_bytes(base_bytes)
            or state["plan_sha256"] != sha256_bytes(plan_bytes)
        ):
            raise ValueError("sweep state digest mismatch")
        return cases, attempts, version

    def _validate_sweep_history(
        self,
        sweep_root: Path,
        *,
        current_override: str | None = None,
        candidate: tuple[str, Path] | None = None,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str]:
        top = {path.name: path for path in sweep_root.iterdir()}
        if candidate is not None:
            candidate_version, candidate_path = candidate
            if top.get(candidate_path.name) != candidate_path:
                raise ValueError("sweep candidate staging is missing")
            del top[candidate_path.name]
        if set(top) != {
            "plan.json",
            "binding.json",
            "base_config.input.json",
            "CURRENT",
            "snapshots",
        }:
            raise ValueError("sweep root inventory mismatch")
        for name in (
            "plan.json",
            "binding.json",
            "base_config.input.json",
            "CURRENT",
        ):
            if not top[name].is_file() or top[name].is_symlink():
                raise ValueError("sweep root contains nonregular file")
        if not top["snapshots"].is_dir() or top["snapshots"].is_symlink():
            raise ValueError("sweep snapshot root is invalid")
        current = current_override or (
            sweep_root / "CURRENT"
        ).read_text(encoding="ascii").strip()
        if re.fullmatch(r"[0-9]{8}", current) is None:
            raise ValueError("invalid sweep CURRENT")
        version_entries = list(top["snapshots"].iterdir())
        if any(
            not path.is_dir() or path.is_symlink()
            for path in version_entries
        ):
            raise ValueError("sweep snapshot history has non-directory entry")
        versions = sorted(
            [path.name for path in version_entries]
            + ([candidate[0]] if candidate is not None else [])
        )
        expected_versions = [
            f"{index:08d}" for index in range(int(current) + 1)
        ]
        if versions != expected_versions:
            raise ValueError("sweep snapshot history is not contiguous")
        prior_attempts: list[dict[str, Any]] = []
        prior_case_ids: list[str] | None = None
        final_cases: list[dict[str, Any]] = []
        final_attempts: list[dict[str, Any]] = []
        binding_bytes = (sweep_root / "binding.json").read_bytes()
        base_bytes = (sweep_root / "base_config.input.json").read_bytes()
        plan_bytes = (sweep_root / "plan.json").read_bytes()
        binding = strict_json_bytes(binding_bytes)
        base = strict_json_bytes(base_bytes)
        plan = strict_json_bytes(plan_bytes)
        if set(binding) != {
            "schema_version",
            "sweep_id",
            "plan_sha256",
            "producer_commit",
            "g08_contract_sha256",
            "request_contract_version",
            "request_contract_sha256",
            "plan_path",
            "base_config_path",
            "base_config_blob_sha256",
            "base_config_input_sha256",
            "source_inputs_sha256",
        } or (
            binding["schema_version"]
            != "varp.workbench.sweep-binding.v1"
            or binding["sweep_id"] != plan["experiment_id"]
            or binding["plan_sha256"] != sha256_bytes(plan_bytes)
            or binding["base_config_input_sha256"]
            != sha256_bytes(base_bytes)
            or binding["g08_contract_sha256"] != G08_CONTRACT_SHA256
            or binding["request_contract_sha256"]
            != REQUEST_CONTRACT_SHA256
        ):
            raise ValueError("sweep binding closure mismatch")
        expanded = self._expand_plan(plan, base)
        expected_cases: list[dict[str, Any]] = []
        for ordinal, (attempted, assignment, seed, repetition) in enumerate(
            expanded
        ):
            case_id = sha256_bytes(
                canonical_json(
                    {
                        "config": attempted,
                        "repetition": repetition,
                        "schema_fingerprint": REQUEST_CONTRACT_SHA256,
                    }
                )
            )
            try:
                resolved_expected = self._resolve_config(
                    "sweep",
                    attempted,
                    self._rerun(
                        "sweep", binding["plan_path"] or "PLAN", "--resume"
                    ),
                )
                config_sha = sha256_bytes(
                    canonical_json(resolved_expected)
                )
            except WorkbenchError:
                config_sha = None
            expected_cases.append(
                {
                    "case_id": case_id,
                    "run_id": f"s-{case_id[:32]}",
                    "ordinal": ordinal,
                    "assignment": assignment,
                    "seed": seed,
                    "repetition": repetition,
                    "attempted_config_sha256": sha256_bytes(
                        canonical_json(attempted)
                    ),
                    "config_sha256": config_sha,
                }
            )
        case_fields = {
            "schema_version",
            "case_id",
            "run_id",
            "ordinal",
            "assignment",
            "seed",
            "repetition",
            "status",
            "attempts",
            "run_attempt",
            "attempted_config_sha256",
            "config_sha256",
            "run_path",
            "failure_path",
            "error",
        }
        attempt_fields = {
            "schema_version",
            "attempt",
            "case_id",
            "run_attempt",
            "status",
            "run_path",
            "failure_path",
            "error",
            "digest",
        }
        for ordinal, version in enumerate(versions):
            root = (
                candidate[1]
                if candidate is not None and version == candidate[0]
                else top["snapshots"] / version
            )
            expected_files = {
                "attempts.jsonl",
                "cases.jsonl",
                "state.json",
                "summary.json",
                "checksums.sha256",
            }
            if regular_inventory(root) != expected_files:
                raise ValueError("sweep snapshot inventory mismatch")
            verify_checksum_file(root, expected_files - {"checksums.sha256"})

            def read_jsonl(name: str) -> list[dict[str, Any]]:
                return [
                    strict_json_bytes(line + b"\n")
                    for line in (root / name).read_bytes().splitlines()
                ]

            attempts = read_jsonl("attempts.jsonl")
            cases = read_jsonl("cases.jsonl")
            if attempts[: len(prior_attempts)] != prior_attempts:
                raise ValueError("sweep attempts are not append-only")
            for attempt in attempts:
                if set(attempt) != attempt_fields:
                    raise ValueError("sweep attempt field closure mismatch")
                digest = attempt["digest"]
                unsigned = {k: v for k, v in attempt.items() if k != "digest"}
                if digest != sha256_bytes(canonical_json(unsigned)):
                    raise ValueError("sweep attempt digest mismatch")
            if any(
                set(case) != case_fields
                or case["ordinal"] != index
                or case["schema_version"]
                != "varp.workbench.sweep-case.v1"
                for index, case in enumerate(cases)
            ):
                raise ValueError("sweep case closure/order mismatch")
            if len(cases) != len(expected_cases):
                raise ValueError("sweep case count mismatch")
            allowed_case_status = {
                "pending",
                "running",
                "invalid_config",
                "execution_failed",
                "canceled",
                "succeeded",
                "skipped",
            }
            for case, expected_case in zip(
                cases, expected_cases, strict=True
            ):
                for key in (
                    "case_id",
                    "run_id",
                    "ordinal",
                    "assignment",
                    "seed",
                    "repetition",
                    "attempted_config_sha256",
                ):
                    if case[key] != expected_case[key]:
                        raise ValueError(
                            f"sweep case derivation mismatch: {key}"
                        )
                if case["status"] not in allowed_case_status:
                    raise ValueError("unknown sweep case status")
                if case["status"] == "invalid_config":
                    if (
                        expected_case["config_sha256"] is not None
                        or case["config_sha256"] is not None
                    ):
                        raise ValueError(
                            "valid case was relabeled invalid"
                        )
                elif (
                    case["status"] not in {"pending", "skipped"}
                    and not (
                        case["status"] == "canceled"
                        and case["run_attempt"] is None
                        and case["config_sha256"] is None
                    )
                ):
                    if (
                        expected_case["config_sha256"] is None
                        or case["config_sha256"]
                        != expected_case["config_sha256"]
                    ):
                        raise ValueError("valid case config digest mismatch")
                if case["status"] in {"pending", "running", "succeeded"}:
                    if case["error"] is not None:
                        raise ValueError("nonfailure case has error")
                else:
                    if not isinstance(case["error"], dict) or set(
                        case["error"]
                    ) != {
                        "schema_version",
                        "status",
                        "command",
                        "stage",
                        "error_code",
                        "message",
                        "log",
                        "rerun",
                    }:
                        raise ValueError("failure case error closure mismatch")
                    if (
                        case["error"]["schema_version"]
                        != "varp.workbench.error.v1"
                        or case["error"]["status"] != "error"
                    ):
                        raise ValueError("failure case error identity mismatch")
                    error_code = case["error"]["error_code"]
                    if (
                        case["status"] == "invalid_config"
                        and error_code
                        not in {
                            "CONFIG_PARSE",
                            "CONFIG_SCHEMA",
                            "CONFIG_PLUGIN",
                            "CONFIG_UNSUPPORTED",
                        }
                    ) or (
                        case["status"] == "skipped"
                        and error_code != "CASE_SKIPPED"
                    ) or (
                        case["status"] == "canceled"
                        and error_code != "RUN_CANCELED"
                    ) or (
                        case["status"] == "execution_failed"
                        and error_code == "RUN_CANCELED"
                    ):
                        raise ValueError("case error/status mismatch")
                if case["status"] == "pending" and any(
                    case[key] is not None
                    for key in (
                        "run_attempt",
                        "run_path",
                        "failure_path",
                    )
                ):
                    raise ValueError("pending case has physical state")
                if case["status"] == "running" and (
                    case["run_attempt"] is None
                    or case["run_path"] is not None
                    or case["failure_path"] is not None
                ):
                    raise ValueError("running case state mismatch")
                if case["status"] == "running":
                    reservation_path = (
                        self.result_root
                        / "reservations"
                        / case["run_id"]
                        / f"{case['run_attempt']}.json"
                    )
                    reservation = strict_json_bytes(
                        reservation_path.read_bytes()
                    )
                    expected_invocation_sha = sha256_bytes(
                        canonical_json(
                            {
                                "command": "run",
                                "config_sha256": case["config_sha256"],
                                "run_id": case["run_id"],
                            }
                        )
                    )
                    if (
                        set(reservation)
                        != {
                            "schema_version",
                            "run_id",
                            "attempt",
                            "invocation_sha256",
                            "owner_kind",
                            "owner_id",
                        }
                        or reservation["schema_version"]
                        != "varp.workbench.reservation.v1"
                        or reservation["run_id"] != case["run_id"]
                        or reservation["attempt"]
                        != case["run_attempt"]
                        or reservation["invocation_sha256"]
                        != expected_invocation_sha
                        or reservation["owner_kind"] != "sweep"
                        or reservation["owner_id"] != case["case_id"]
                    ):
                        raise ValueError(
                            "running reservation binding mismatch"
                        )
                if case["status"] == "succeeded" and (
                    case["run_path"] is None
                    or case["failure_path"] is not None
                ):
                    raise ValueError("succeeded case path mismatch")
                if case["status"] in {"invalid_config", "skipped"} and any(
                    case[key] is not None
                    for key in (
                        "run_attempt",
                        "run_path",
                        "failure_path",
                    )
                ):
                    raise ValueError("non-run terminal case has run state")
            case_ids = [case["case_id"] for case in cases]
            if prior_case_ids is not None and case_ids != prior_case_ids:
                raise ValueError("sweep case identities changed")
            if sum(case["status"] == "running" for case in cases) > 1:
                raise ValueError("multiple running sweep cases")
            for case in cases:
                assignment = case["assignment"]
                if not isinstance(assignment, list) or assignment != sorted(
                    assignment, key=lambda item: item["json_pointer"]
                ):
                    raise ValueError("sweep assignment is not ordered")
                terminal_count = sum(
                    item["case_id"] == case["case_id"] for item in attempts
                )
                expected_count = terminal_count + (
                    1 if case["status"] == "running" else 0
                )
                if case["attempts"] != expected_count:
                    raise ValueError("sweep case attempt count mismatch")
                case_attempts = [
                    item
                    for item in attempts
                    if item["case_id"] == case["case_id"]
                ]
                if [item["attempt"] for item in case_attempts] != list(
                    range(len(case_attempts))
                ):
                    raise ValueError("logical attempt ordinals mismatch")
                if case["status"] in {
                    "invalid_config",
                    "execution_failed",
                    "canceled",
                    "succeeded",
                }:
                    if not case_attempts:
                        raise ValueError("terminal case has no attempt")
                    latest = case_attempts[-1]
                    for key in (
                        "status",
                        "run_attempt",
                        "run_path",
                        "failure_path",
                        "error",
                    ):
                        if case[key] != latest[key]:
                            raise ValueError(
                                "case does not match latest attempt"
                            )
                if case["status"] == "succeeded":
                    run_path = self._resolve_run(Path(case["run_path"]))
                    run_manifest = self._validate_run(run_path)
                    if (
                        run_manifest["run_id"] != case["run_id"]
                        or run_manifest["config_sha256"]
                        != case["config_sha256"]
                    ):
                        raise ValueError("succeeded run binding mismatch")
            allowed_attempt_status = {
                "invalid_config",
                "execution_failed",
                "canceled",
                "succeeded",
            }
            for attempt_record in attempts:
                if (
                    attempt_record["schema_version"]
                    != "varp.workbench.sweep-attempt.v1"
                    or attempt_record["status"]
                    not in allowed_attempt_status
                    or attempt_record["case_id"] not in case_ids
                ):
                    raise ValueError("sweep attempt semantics mismatch")
                attempt_status = attempt_record["status"]
                if attempt_status == "succeeded" and (
                    attempt_record["run_path"] is None
                    or attempt_record["failure_path"] is not None
                    or attempt_record["error"] is not None
                ):
                    raise ValueError("succeeded attempt state mismatch")
                if attempt_status == "invalid_config" and any(
                    attempt_record[key] is not None
                    for key in (
                        "run_attempt",
                        "run_path",
                        "failure_path",
                    )
                ):
                    raise ValueError("invalid attempt has run state")
                if attempt_status == "execution_failed" and (
                    attempt_record["run_attempt"] is None
                    or (
                        attempt_record["failure_path"] is None
                        and (
                            not isinstance(
                                attempt_record["error"], dict
                            )
                            or attempt_record["error"].get("error_code")
                            != "PROCESS_INTERRUPTED"
                        )
                    )
                ):
                    raise ValueError(
                        "execution failure physical state mismatch"
                    )
                if attempt_status == "canceled" and (
                    (
                        attempt_record["run_attempt"] is None
                        and attempt_record["failure_path"] is not None
                    )
                    or (
                        attempt_record["run_attempt"] is not None
                        and attempt_record["failure_path"] is None
                    )
                ):
                    raise ValueError("canceled attempt physical state mismatch")
                if attempt_status in {
                    "invalid_config",
                    "execution_failed",
                    "canceled",
                } and (
                    not isinstance(attempt_record["error"], dict)
                    or attempt_record["run_path"] is not None
                ):
                    raise ValueError("failed attempt state mismatch")
                if (
                    isinstance(attempt_record["error"], dict)
                    and (
                        set(attempt_record["error"])
                        != {
                            "schema_version",
                            "status",
                            "command",
                            "stage",
                            "error_code",
                            "message",
                            "log",
                            "rerun",
                        }
                        or attempt_record["error"]["schema_version"]
                        != "varp.workbench.error.v1"
                        or attempt_record["error"]["status"] != "error"
                    )
                ):
                    raise ValueError("attempt error envelope mismatch")
                if isinstance(attempt_record["error"], dict):
                    attempt_code = attempt_record["error"]["error_code"]
                    if (
                        attempt_status == "invalid_config"
                        and attempt_code
                        not in {
                            "CONFIG_PARSE",
                            "CONFIG_SCHEMA",
                            "CONFIG_PLUGIN",
                            "CONFIG_UNSUPPORTED",
                        }
                    ) or (
                        attempt_status == "canceled"
                        and attempt_code != "RUN_CANCELED"
                    ) or (
                        attempt_status == "execution_failed"
                        and attempt_code == "RUN_CANCELED"
                    ):
                        raise ValueError("attempt error/status mismatch")
                    if (
                        attempt_record["error"]["rerun"][3] == "sweep"
                        and attempt_record["error"]["rerun"]
                        != self._rerun(
                            "sweep",
                            binding["plan_path"] or "PLAN",
                            "--resume",
                        )
                    ):
                        raise ValueError("attempt sweep rerun mismatch")
                run_attempt = attempt_record["run_attempt"]
                if run_attempt is not None:
                    if re.fullmatch(r"[0-9]{8}", run_attempt) is None:
                        raise ValueError("physical attempt is malformed")
                    case = cases[case_ids.index(attempt_record["case_id"])]
                    reservation_path = (
                        self.result_root
                        / "reservations"
                        / case["run_id"]
                        / f"{run_attempt}.json"
                    )
                    reservation = strict_json_bytes(
                        reservation_path.read_bytes()
                    )
                    expected_invocation_sha = sha256_bytes(
                        canonical_json(
                            {
                                "command": "run",
                                "config_sha256": case["config_sha256"],
                                "run_id": case["run_id"],
                            }
                        )
                    )
                    if (
                        set(reservation)
                        != {
                            "schema_version",
                            "run_id",
                            "attempt",
                            "invocation_sha256",
                            "owner_kind",
                            "owner_id",
                        }
                        or reservation.get("schema_version")
                        != "varp.workbench.reservation.v1"
                        or reservation.get("run_id") != case["run_id"]
                        or reservation.get("attempt") != run_attempt
                        or reservation.get("invocation_sha256")
                        != expected_invocation_sha
                        or reservation.get("owner_kind") != "sweep"
                        or reservation.get("owner_id") != case["case_id"]
                    ):
                        raise ValueError("attempt reservation mismatch")
                failure_path = attempt_record["failure_path"]
                if (
                    failure_path is None
                    and isinstance(attempt_record["error"], dict)
                    and attempt_record["error"]["log"] is not None
                ):
                    raise ValueError("unretained attempt has a log path")
                if failure_path is not None:
                    case = cases[
                        case_ids.index(attempt_record["case_id"])
                    ]
                    expected_failure = (
                        self.result_root
                        / "failures"
                        / case["run_id"]
                        / str(run_attempt)
                    )
                    resolved_failure, relative_failure = (
                        project_relative_path(
                            self.project_root,
                            failure_path,
                            must_exist=True,
                        )
                    )
                    if (
                        run_attempt is None
                        or resolved_failure != expected_failure
                        or relative_failure != failure_path
                        or self._validate_failure(resolved_failure)
                        != attempt_record["error"]
                    ):
                        raise ValueError(
                            "attempt retained failure mismatch"
                        )
            summary = strict_json_bytes(
                (root / "summary.json").read_bytes()
            )
            expected_summary = {
                "schema_version": "varp.workbench.sweep-summary.v1",
                "total": len(cases),
                **{
                    status: sum(
                        case["status"] == status for case in cases
                    )
                    for status in (
                        "pending",
                        "running",
                        "invalid_config",
                        "execution_failed",
                        "canceled",
                        "succeeded",
                        "skipped",
                    )
                },
            }
            if summary != expected_summary:
                raise ValueError("sweep summary derivation mismatch")
            state = strict_json_bytes((root / "state.json").read_bytes())
            if set(state) != {
                "schema_version",
                "version",
                "parent_version",
                "plan_sha256",
                "binding_sha256",
                "base_config_sha256",
                "attempts_sha256",
                "cases_sha256",
                "summary_sha256",
            } or state != {
                "schema_version": "varp.workbench.sweep-state.v1",
                "version": version,
                "parent_version": (
                    None if ordinal == 0 else f"{ordinal - 1:08d}"
                ),
                "plan_sha256": sha256_bytes(plan_bytes),
                "binding_sha256": sha256_bytes(binding_bytes),
                "base_config_sha256": sha256_bytes(base_bytes),
                "attempts_sha256": sha256_file(
                    root / "attempts.jsonl"
                ),
                "cases_sha256": sha256_file(root / "cases.jsonl"),
                "summary_sha256": sha256_file(root / "summary.json"),
            }:
                raise ValueError("sweep state closure mismatch")
            prior_attempts = attempts
            prior_case_ids = case_ids
            final_cases, final_attempts = cases, attempts
        return final_cases, final_attempts, current

    @staticmethod
    def _attempt_record(
        case: dict[str, Any],
        *,
        status: str,
        run_attempt: str | None,
        run_path: str | None,
        failure_path: str | None,
        error: dict[str, Any] | None,
    ) -> dict[str, Any]:
        record = {
            "schema_version": "varp.workbench.sweep-attempt.v1",
            "attempt": (
                case["attempts"] - 1
                if case["status"] == "running"
                else case["attempts"]
            ),
            "case_id": case["case_id"],
            "run_attempt": run_attempt,
            "status": status,
            "run_path": run_path,
            "failure_path": failure_path,
            "error": error,
        }
        record["digest"] = sha256_bytes(canonical_json(record))
        return record

    def _execute_sweep_case(
        self,
        *,
        raw_bytes: bytes,
        resolved: dict[str, Any],
        commit: str,
        sources: list[dict[str, str]],
        plugins: list[dict[str, str]],
        sweep_id: str,
        case_id: str,
        run_id: str,
        token: CancellationToken | None,
        on_reserved: Callable[[str], None],
        rerun: list[str],
        lock_deadline: float,
    ) -> tuple[dict[str, Any], str | None]:
        operation = self._operation("run", f"run:{run_id}")
        for stage in ("source", "config", "plugins"):
            self._prepared_stage(operation, stage, token, rerun)
        config_sha = sha256_bytes(canonical_json(resolved))
        invocation = {
            "command": "run",
            "config_sha256": config_sha,
            "run_id": run_id,
        }
        invocation_sha = sha256_bytes(canonical_json(invocation))
        run_lock, failure_lock, destination = self._run_paths(run_id)
        try:
            with lock_paths(
                [run_lock, failure_lock], deadline=lock_deadline
            ):
                self._binding(
                    run_id, config_sha, invocation_sha, rerun
                )
                if destination.exists():
                    self._validate_run(destination)
                    manifest = strict_json_bytes(
                        (destination / "manifest.json").read_bytes()
                    )
                    if manifest["invocation"] != invocation:
                        raise WorkbenchError(
                            "sweep",
                            "SWEEP_CASE_COLLISION",
                            f"case {case_id} run ID collision",
                            stage="sweep",
                            rerun=rerun,
                        )
                    self._complete_idempotent_events(operation, token, rerun)
                    return (
                        {
                            "run_path": str(
                                destination.relative_to(
                                    self.project_root
                                ).as_posix()
                            ),
                            "failure_path": None,
                        },
                        None,
                    )
                attempt = self._next_reservation(
                    run_id,
                    invocation_sha,
                    owner_kind="sweep",
                    owner_id=case_id,
                )
                on_reserved(attempt)
                staging = (
                    self.result_root
                    / ".staging/runs"
                    / f"{run_id}.{attempt}"
                )
                staging.mkdir(parents=True)
                operation.bind_sink(staging / "events.jsonl")
                try:
                    self._write_run_artifacts(
                        staging,
                        run_id=run_id,
                        raw_bytes=raw_bytes,
                        resolved=resolved,
                        operation=operation,
                        commit=commit,
                        sources=sources,
                        plugins=plugins,
                        invocation=invocation,
                        token=token,
                        rerun=rerun,
                    )
                    self._validate_run(staging)
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    try:
                        os.replace(staging, destination)
                    except Exception as error:
                        operation.start("publish")
                        raise WorkbenchError(
                            "run",
                            "INTERNAL_ERROR",
                            "run publication failed: "
                            f"{type(error).__name__}",
                            stage="publish",
                            rerun=rerun,
                        ) from None
                    return (
                        {
                            "run_path": str(
                                destination.relative_to(
                                    self.project_root
                                ).as_posix()
                            ),
                            "failure_path": None,
                        },
                        attempt,
                    )
                except WorkbenchError as error:
                    retained = self._retain_failure(
                        staging, run_id, attempt, error, operation
                    )
                    raise retained
                except Exception as error:
                    wrapped = WorkbenchError(
                        "run",
                        "INTERNAL_ERROR",
                        f"run execution failed: {type(error).__name__}",
                        stage=operation.open_stage or "artifacts",
                        rerun=rerun,
                    )
                    raise self._retain_failure(
                        staging, run_id, attempt, wrapped, operation
                    ) from None
        except LockTimeoutError as error:
            raise WorkbenchError(
                "sweep",
                "LOCK_TIMEOUT",
                str(error),
                stage="sweep",
                rerun=rerun,
            ) from None

    def _expand_plan(
        self,
        plan: dict[str, Any],
        base: dict[str, Any],
    ) -> list[tuple[dict[str, Any], list[dict[str, Any]], int, int]]:
        if plan["expected_case_count"] > 256:
            raise WorkbenchError(
                "sweep",
                "PLAN_UNSUPPORTED",
                "G08 sweep case cap is 256",
                stage="sweep",
            )
        decoded: list[tuple[str, list[str], dict[str, Any]]] = []
        seen: set[tuple[str, ...]] = set()
        for factor in plan["factors"]:
            pointer = factor["json_pointer"]
            parts = [
                item.replace("~1", "/").replace("~0", "~")
                for item in pointer.lstrip("/").split("/")
            ]
            key = tuple(parts)
            if key in seen:
                raise WorkbenchError(
                    "sweep",
                    "PLAN_SCHEMA",
                    f"duplicate factor pointer: {pointer}",
                    stage="sweep",
                )
            if any(
                key[: len(other)] == other
                or other[: len(key)] == key
                for other in seen
            ):
                raise WorkbenchError(
                    "sweep",
                    "PLAN_SCHEMA",
                    "factor pointers overlap",
                    stage="sweep",
                )
            target: Any = base
            try:
                for part in parts:
                    target = target[part]
            except (KeyError, TypeError):
                raise WorkbenchError(
                    "sweep",
                    "PLAN_SCHEMA",
                    f"factor pointer does not name an existing leaf: {pointer}",
                    stage="sweep",
                ) from None
            if isinstance(target, (dict, list)) or target is None:
                raise WorkbenchError(
                    "sweep",
                    "PLAN_SCHEMA",
                    f"factor pointer is not a scalar leaf: {pointer}",
                    stage="sweep",
                )
            values = factor["values"]
            if len({canonical_json(item) for item in values}) != len(values):
                raise WorkbenchError(
                    "sweep",
                    "PLAN_SCHEMA",
                    f"factor values are not unique: {pointer}",
                    stage="sweep",
                )
            if any(type(item) is not type(target) for item in values):
                raise WorkbenchError(
                    "sweep",
                    "PLAN_SCHEMA",
                    f"factor value type mismatch: {pointer}",
                    stage="sweep",
                )
            seen.add(key)
            decoded.append((pointer, parts, factor))
        factors = [
            factor
            for _, _, factor in sorted(decoded, key=lambda item: item[1])
        ]
        values = [factor["values"] for factor in factors]
        combinations = itertools.product(*values) if values else [()]
        result: list[
            tuple[dict[str, Any], list[dict[str, Any]], int, int]
        ] = []
        repetitions = base["run"]["repetitions"]
        for combination in combinations:
            assignment = [
                {
                    "json_pointer": factor["json_pointer"],
                    "value": deepcopy(value),
                }
                for factor, value in zip(factors, combination, strict=True)
            ]
            for seed in plan["seeds"]:
                for repetition in range(repetitions):
                    attempted = deepcopy(base)
                    for item in assignment:
                        _set_pointer(
                            attempted,
                            item["json_pointer"],
                            item["value"],
                        )
                    attempted["run"]["seed"] = seed
                    attempted["run"]["repetitions"] = 1
                    result.append(
                        (
                            attempted,
                            deepcopy(assignment),
                            seed,
                            repetition,
                        )
                    )
        if len(result) != plan["expected_case_count"]:
            raise WorkbenchError(
                "sweep",
                "PLAN_SCHEMA",
                "expected_case_count differs from expansion",
                stage="sweep",
            )
        return result

    def _initial_sweep(
        self,
        destination: Path,
        *,
        plan_bytes: bytes,
        base_bytes: bytes,
        binding: dict[str, Any],
        expanded: list[
            tuple[dict[str, Any], list[dict[str, Any]], int, int]
        ],
    ) -> None:
        staging = destination.with_name(
            f".{destination.name}.{os.getpid()}.initial"
        )
        for stale in destination.parent.glob(
            f".{destination.name}.*.initial"
        ):
            failure_root = (
                self.result_root
                / "sweep_failures"
                / destination.name
            )
            failure_root.mkdir(parents=True, exist_ok=True)
            digest = sha256_bytes(stale.name.encode("utf-8"))
            os.replace(stale, failure_root / digest)
        staging.mkdir(parents=True)
        write_atomic(staging / "plan.json", plan_bytes)
        write_atomic(staging / "base_config.input.json", base_bytes)
        write_canonical(staging / "binding.json", binding)
        cases: list[dict[str, Any]] = []
        seen_run_ids: dict[str, str] = {}
        for ordinal, (attempted, assignment, seed, repetition) in enumerate(
            expanded
        ):
            attempted_sha = sha256_bytes(canonical_json(attempted))
            case_id = sha256_bytes(
                canonical_json(
                    {
                        "config": attempted,
                        "repetition": repetition,
                        "schema_fingerprint": REQUEST_CONTRACT_SHA256,
                    }
                )
            )
            run_id = f"s-{case_id[:32]}"
            if run_id in seen_run_ids and seen_run_ids[run_id] != case_id:
                raise WorkbenchError(
                    "sweep",
                    "SWEEP_CASE_COLLISION",
                    "truncated sweep run ID collision",
                    stage="sweep",
                )
            seen_run_ids[run_id] = case_id
            cases.append(
                {
                    "schema_version": "varp.workbench.sweep-case.v1",
                    "case_id": case_id,
                    "run_id": run_id,
                    "ordinal": ordinal,
                    "assignment": assignment,
                    "seed": seed,
                    "repetition": repetition,
                    "status": "pending",
                    "attempts": 0,
                    "run_attempt": None,
                    "attempted_config_sha256": attempted_sha,
                    "config_sha256": None,
                    "run_path": None,
                    "failure_path": None,
                    "error": None,
                }
            )
        self._snapshot(
            staging,
            cases,
            [],
            binding,
            sha256_bytes(base_bytes),
        )
        destination.parent.mkdir(parents=True, exist_ok=True)
        os.replace(staging, destination)

    def _skip_after(
        self,
        cases: list[dict[str, Any]],
        blocker: str,
        plan_path: str | None,
    ) -> None:
        for case in cases:
            if case["status"] != "pending":
                continue
            error = WorkbenchError(
                "sweep",
                "CASE_SKIPPED",
                f"skipped after {blocker}",
                stage="sweep",
                rerun=self._rerun(
                    "sweep", plan_path or "PLAN", "--resume"
                ),
            )
            case.update(
                status="skipped",
                run_attempt=None,
                run_path=None,
                failure_path=None,
                error=error.envelope(),
            )

    def _reconcile_running(
        self,
        sweep_root: Path,
        cases: list[dict[str, Any]],
        case: dict[str, Any],
        attempts: list[dict[str, Any]],
        binding: dict[str, Any],
        base_sha: str,
        lock_deadline: float,
    ) -> None:
        run_id = case["run_id"]
        attempt = case["run_attempt"]
        if not isinstance(attempt, str) or re.fullmatch(
            r"[0-9]{8}", attempt
        ) is None:
            raise ValueError("running case has no physical attempt")
        run_lock, failure_lock, destination = self._run_paths(run_id)
        with lock_paths(
            [run_lock, failure_lock], deadline=lock_deadline
        ):
            reservation_path = (
                self.result_root
                / "reservations"
                / run_id
                / f"{attempt}.json"
            )
            reservation = strict_json_bytes(reservation_path.read_bytes())
            expected_invocation_sha = sha256_bytes(
                canonical_json(
                    {
                        "command": "run",
                        "config_sha256": case["config_sha256"],
                        "run_id": run_id,
                    }
                )
            )
            if (
                set(reservation)
                != {
                    "schema_version",
                    "run_id",
                    "attempt",
                    "invocation_sha256",
                    "owner_kind",
                    "owner_id",
                }
                or reservation.get("schema_version")
                != "varp.workbench.reservation.v1"
                or reservation.get("run_id") != run_id
                or reservation.get("attempt") != attempt
                or reservation.get("invocation_sha256")
                != expected_invocation_sha
                or reservation.get("owner_kind") != "sweep"
                or reservation.get("owner_id") != case["case_id"]
            ):
                raise ValueError("running case reservation mismatch")

            run_path: str | None = None
            failure_path: str | None = None
            error_payload: dict[str, Any] | None = None
            if destination.exists():
                manifest = self._validate_run(destination)
                if (
                    manifest["run_id"] != run_id
                    or manifest["config_sha256"] != case["config_sha256"]
                ):
                    raise ValueError("recovered published run mismatch")
                status = "succeeded"
                run_path = str(
                    destination.relative_to(self.project_root).as_posix()
                )
            else:
                failure = (
                    self.result_root / "failures" / run_id / attempt
                )
                staging = (
                    self.result_root
                    / ".staging/runs"
                    / f"{run_id}.{attempt}"
                )
                if failure.exists():
                    error_payload = self._validate_failure(failure)
                    if error_payload.get("log") != str(
                        failure.relative_to(self.project_root).as_posix()
                    ):
                        raise ValueError("recovered failure log mismatch")
                    failure_path = error_payload["log"]
                elif staging.exists():
                    events_path = staging / "events.jsonl"
                    events = (
                        [
                            strict_json_bytes(line + b"\n")
                            for line in events_path.read_bytes().splitlines()
                        ]
                        if events_path.exists()
                        else []
                    )
                    open_stage = (
                        events[-1]["stage"]
                        if events and events[-1]["status"] == "start"
                        else "recovery"
                    )
                    next_index = len(events)
                    if open_stage == "recovery":
                        events.append(
                            {
                                "schema_version":
                                    "varp.workbench.event.v1",
                                "operation_id": f"run:{run_id}",
                                "index": next_index,
                                "command": "run",
                                "stage": "recovery",
                                "status": "start",
                                "message": "start recovery",
                            }
                        )
                        next_index += 1
                    events.append(
                        {
                            "schema_version": "varp.workbench.event.v1",
                            "operation_id": f"run:{run_id}",
                            "index": next_index,
                            "command": "run",
                            "stage": open_stage,
                            "status": "fail",
                            "message":
                                f"fail {open_stage}: PROCESS_INTERRUPTED",
                        }
                    )
                    write_atomic(
                        events_path,
                        b"".join(canonical_json(item) for item in events),
                    )
                    failure.parent.mkdir(parents=True, exist_ok=True)
                    failure_path = str(
                        failure.relative_to(self.project_root).as_posix()
                    )
                    error = WorkbenchError(
                        "run",
                        "PROCESS_INTERRUPTED",
                        "interrupted physical run attempt",
                        stage=open_stage,
                        log=failure_path,
                        rerun=self._rerun(
                            "sweep", binding["plan_path"] or "PLAN", "--resume"
                        ),
                    )
                    error_payload = error.envelope()
                    for path in list(staging.iterdir()):
                        if path.name not in {
                            "config.input.json",
                            "events.jsonl",
                        }:
                            if path.is_dir():
                                shutil.rmtree(path)
                            else:
                                path.unlink()
                    write_canonical(staging / "error.json", error_payload)
                    os.replace(staging, failure)
                else:
                    error = WorkbenchError(
                        "sweep",
                        "PROCESS_INTERRUPTED",
                        "reserved attempt has no staging, failure, or run",
                        stage="recovery",
                        log=None,
                        rerun=self._rerun(
                            "sweep", binding["plan_path"] or "PLAN", "--resume"
                        ),
                    )
                    error_payload = error.envelope()
                status = (
                    "canceled"
                    if error_payload["error_code"] == "RUN_CANCELED"
                    else "execution_failed"
                )
            record = self._attempt_record(
                case,
                status=status,
                run_attempt=attempt,
                run_path=run_path,
                failure_path=failure_path,
                error=error_payload,
            )
            attempts.append(record)
            case.update(
                status=status,
                run_attempt=attempt,
                run_path=run_path,
                failure_path=failure_path,
                error=error_payload,
            )
            self._snapshot(
                sweep_root,
                cases,
                attempts,
                binding,
                base_sha,
            )

    def sweep(
        self,
        plan: Path | dict,
        resume: bool = False,
        cancellation: CancellationToken | None = None,
    ) -> dict[str, Any]:
        plan_arg = str(plan) if isinstance(plan, Path) else "PLAN"
        rerun = self._rerun("sweep", plan_arg, "--resume")
        try:
            commit, sources = self._producer_source("sweep", rerun)
        except WorkbenchError as error:
            self._emit_pre_failure("sweep", plan, error)
            raise
        try:
            raw_plan, plan_bytes, plan_path, _ = self._load_json_input(
                "sweep",
                plan,
                tracked=True,
                commit=commit,
                kind="PLAN",
            )
        except WorkbenchError as error:
            self._emit_pre_failure("sweep", plan, error)
            raise
        rerun = self._rerun(
            "sweep", plan_path or "PLAN", "--resume"
        )
        try:
            validate_instance(
                load_schema("experiment_plan.schema.json"), raw_plan
            )
        except Exception as error:
            wrapped = WorkbenchError(
                "sweep",
                "PLAN_SCHEMA",
                str(error),
                stage="sweep",
                rerun=rerun,
            )
            self._emit_pre_failure("sweep", plan, wrapped)
            raise wrapped from None
        if raw_plan["max_concurrency"] != 1:
            wrapped = WorkbenchError(
                "sweep",
                "PLAN_UNSUPPORTED",
                "G08 requires max_concurrency=1",
                stage="sweep",
                rerun=rerun,
            )
            self._emit_pre_failure("sweep", plan, wrapped)
            raise wrapped
        sweep_id = raw_plan["experiment_id"]
        operation = self._operation("sweep", f"sweep:{sweep_id}")
        try:
            base_path, base_relative, base_blob_sha = verify_tracked_input(
                self.project_root, raw_plan["base_config"], commit
            )
            base_raw = strict_json_bytes(base_path.read_bytes())
            if not isinstance(base_raw, dict):
                raise ValueError("base config must be an object")
            base_bytes = canonical_json(base_raw)
        except Exception as error:
            wrapped = WorkbenchError(
                "sweep",
                "PLAN_PARSE",
                str(error),
                stage="sweep",
                rerun=rerun,
            )
            self._emit_identified_failure(operation, wrapped)
            raise wrapped from None
        try:
            expanded = self._expand_plan(raw_plan, base_raw)
        except WorkbenchError as error:
            self._emit_identified_failure(operation, error)
            raise
        binding = {
            "schema_version": "varp.workbench.sweep-binding.v1",
            "sweep_id": sweep_id,
            "plan_sha256": sha256_bytes(plan_bytes),
            "producer_commit": commit,
            "g08_contract_sha256": G08_CONTRACT_SHA256,
            "request_contract_version": REQUEST_CONTRACT_VERSION,
            "request_contract_sha256": REQUEST_CONTRACT_SHA256,
            "plan_path": plan_path,
            "base_config_path": base_relative,
            "base_config_blob_sha256": base_blob_sha,
            "base_config_input_sha256": sha256_bytes(base_bytes),
            "source_inputs_sha256": sha256_bytes(canonical_json(sources)),
        }
        sweep_root = self.result_root / "sweeps" / sweep_id
        sweep_lock = (
            self.result_root / ".locks/sweeps" / f"{sweep_id}.lock"
        )
        lock_deadline = time.monotonic() + 30.0
        with self._serialize(operation.operation_id):
            operation.start("sweep")
            try:
                with lock_paths([sweep_lock], deadline=lock_deadline):
                    if sweep_root.exists():
                        if not resume:
                            raise WorkbenchError(
                                "sweep",
                                "SWEEP_EXISTS",
                                f"sweep {sweep_id} already exists",
                                stage="sweep",
                                rerun=rerun,
                            )
                        observed_binding = strict_json_bytes(
                            (sweep_root / "binding.json").read_bytes()
                        )
                        if observed_binding != binding:
                            raise WorkbenchError(
                                "sweep",
                                "SWEEP_PLAN_COLLISION",
                                "sweep binding differs from producer plan",
                                stage="sweep",
                                rerun=rerun,
                            )
                        cases, attempts, _ = self._read_snapshot(
                            sweep_root
                        )
                        cases, attempts, _ = (
                            self._validate_sweep_history(sweep_root)
                        )
                        running_cases = [
                            case
                            for case in cases
                            if case["status"] == "running"
                        ]
                        if len(running_cases) > 1:
                            raise ValueError(
                                "single-concurrency sweep has multiple "
                                "running cases"
                            )
                        if running_cases:
                            self._reconcile_running(
                                sweep_root,
                                cases,
                                running_cases[0],
                                attempts,
                                binding,
                                sha256_bytes(base_bytes),
                                lock_deadline,
                            )
                        for case in cases:
                            if case["status"] == "succeeded":
                                run_path = self._resolve_run(
                                    Path(case["run_path"])
                                )
                                run_manifest = self._validate_run(run_path)
                                if (
                                    run_manifest["run_id"] != case["run_id"]
                                    or run_manifest["config_sha256"]
                                    != case["config_sha256"]
                                ):
                                    raise ValueError(
                                        "succeeded sweep run binding mismatch"
                                    )
                        resumed = True
                    else:
                        if resume:
                            raise WorkbenchError(
                                "sweep",
                                "SWEEP_PLAN_COLLISION",
                                "cannot resume a missing sweep",
                                stage="sweep",
                                rerun=rerun,
                            )
                        self._initial_sweep(
                            sweep_root,
                            plan_bytes=plan_bytes,
                            base_bytes=base_bytes,
                            binding=binding,
                            expanded=expanded,
                        )
                        cases, attempts, _ = self._read_snapshot(
                            sweep_root
                        )
                        cases, attempts, _ = (
                            self._validate_sweep_history(sweep_root)
                        )
                        resumed = False
                    attempted_by_id: dict[str, dict[str, Any]] = {}
                    for attempted, _, _, repetition in expanded:
                        case_id = sha256_bytes(
                            canonical_json(
                                {
                                    "config": attempted,
                                    "repetition": repetition,
                                    "schema_fingerprint":
                                        REQUEST_CONTRACT_SHA256,
                                }
                            )
                        )
                        attempted_by_id[case_id] = attempted

                    if resumed:
                        invalid_blocker = next(
                            (
                                case
                                for case in cases
                                if case["status"] == "invalid_config"
                            ),
                            None,
                        )
                        for case in cases:
                            if case["status"] in {
                                "execution_failed",
                                "canceled",
                            }:
                                case.update(
                                    status="pending",
                                    run_attempt=None,
                                    run_path=None,
                                    failure_path=None,
                                    error=None,
                                )
                            elif (
                                case["status"] == "skipped"
                                and invalid_blocker is None
                            ):
                                case.update(status="pending", error=None)

                    for case in cases:
                        if case["status"] != "pending":
                            continue
                        if cancellation is not None and cancellation.canceled:
                            error = WorkbenchError(
                                "sweep",
                                "RUN_CANCELED",
                                "sweep canceled before case execution",
                                stage="sweep",
                                rerun=rerun,
                            )
                            record = self._attempt_record(
                                case,
                                status="canceled",
                                run_attempt=None,
                                run_path=None,
                                failure_path=None,
                                error=error.envelope(),
                            )
                            attempts.append(record)
                            case.update(
                                status="canceled",
                                attempts=case["attempts"] + 1,
                                error=error.envelope(),
                            )
                            self._skip_after(
                                cases, case["case_id"], plan_path
                            )
                            self._snapshot(
                                sweep_root,
                                cases,
                                attempts,
                                binding,
                                sha256_bytes(base_bytes),
                            )
                            raise error

                        attempted = attempted_by_id[case["case_id"]]
                        case_rerun = self._rerun(
                            "sweep", plan_path or "PLAN", "--resume"
                        )
                        try:
                            resolved = self._resolve_config(
                                "sweep", attempted, case_rerun
                            )
                            plugins = self._plugin_records(
                                resolved, "sweep", case_rerun
                            )
                            case["config_sha256"] = sha256_bytes(
                                canonical_json(resolved)
                            )
                        except WorkbenchError as error:
                            error.stage = "sweep"
                            record = self._attempt_record(
                                case,
                                status="invalid_config",
                                run_attempt=None,
                                run_path=None,
                                failure_path=None,
                                error=error.envelope(),
                            )
                            attempts.append(record)
                            case.update(
                                status="invalid_config",
                                attempts=case["attempts"] + 1,
                                run_attempt=None,
                                run_path=None,
                                failure_path=None,
                                error=error.envelope(),
                            )
                            if (
                                raw_plan["stop_policy"]
                                == "stop_on_first_failure"
                            ):
                                self._skip_after(
                                    cases, case["case_id"], plan_path
                                )
                            self._snapshot(
                                sweep_root,
                                cases,
                                attempts,
                                binding,
                                sha256_bytes(base_bytes),
                            )
                            if (
                                raw_plan["stop_policy"]
                                == "stop_on_first_failure"
                            ):
                                break
                            continue

                        def on_reserved(attempt: str) -> None:
                            case.update(
                                status="running",
                                attempts=case["attempts"] + 1,
                                run_attempt=attempt,
                                run_path=None,
                                failure_path=None,
                                error=None,
                            )
                            self._snapshot(
                                sweep_root,
                                cases,
                                attempts,
                                binding,
                                sha256_bytes(base_bytes),
                            )

                        before_attempts = case["attempts"]
                        try:
                            result, physical = self._execute_sweep_case(
                                raw_bytes=canonical_json(attempted),
                                resolved=resolved,
                                commit=commit,
                                sources=sources,
                                plugins=plugins,
                                sweep_id=sweep_id,
                                case_id=case["case_id"],
                                run_id=case["run_id"],
                                token=cancellation,
                                on_reserved=on_reserved,
                                rerun=case_rerun,
                                lock_deadline=lock_deadline,
                            )
                            record = self._attempt_record(
                                case,
                                status="succeeded",
                                run_attempt=physical,
                                run_path=result["run_path"],
                                failure_path=None,
                                error=None,
                            )
                            attempts.append(record)
                            case.update(
                                status="succeeded",
                                attempts=(
                                    before_attempts + 1
                                    if physical is None
                                    else case["attempts"]
                                ),
                                run_attempt=physical,
                                run_path=result["run_path"],
                                failure_path=None,
                                error=None,
                            )
                        except WorkbenchError as error:
                            physical = case["run_attempt"]
                            if (
                                physical is None
                                and error.error_code != "RUN_CANCELED"
                            ):
                                raise
                            status = (
                                "canceled"
                                if error.error_code == "RUN_CANCELED"
                                else "execution_failed"
                            )
                            record = self._attempt_record(
                                case,
                                status=status,
                                run_attempt=physical,
                                run_path=None,
                                failure_path=error.log,
                                error=error.envelope(),
                            )
                            attempts.append(record)
                            case.update(
                                status=status,
                                attempts=(
                                    case["attempts"]
                                    if case["status"] == "running"
                                    else before_attempts + 1
                                ),
                                run_attempt=physical,
                                run_path=None,
                                failure_path=error.log,
                                error=error.envelope(),
                            )
                            if (
                                status == "canceled"
                                or raw_plan["stop_policy"]
                                == "stop_on_first_failure"
                            ):
                                self._skip_after(
                                    cases, case["case_id"], plan_path
                                )
                        self._snapshot(
                            sweep_root,
                            cases,
                            attempts,
                            binding,
                            sha256_bytes(base_bytes),
                        )
                        if case["status"] == "canceled" or (
                            case["status"] == "execution_failed"
                            and raw_plan["stop_policy"]
                            == "stop_on_first_failure"
                        ):
                            if case["status"] == "canceled":
                                raise WorkbenchError(
                                    "sweep",
                                    "RUN_CANCELED",
                                    "sweep canceled",
                                    stage="sweep",
                                    log=case["failure_path"],
                                    rerun=rerun,
                                )
                            break
                    _, _, version = self._read_snapshot(sweep_root)
                    cases, attempts, version = (
                        self._validate_sweep_history(sweep_root)
                    )
                    summary = {
                        status: sum(
                            case["status"] == status for case in cases
                        )
                        for status in (
                            "pending",
                            "running",
                            "invalid_config",
                            "execution_failed",
                            "canceled",
                            "succeeded",
                            "skipped",
                        )
                    }
            except LockTimeoutError as error:
                if operation.open_stage is not None:
                    operation.terminal(
                        "sweep", "fail", "LOCK_TIMEOUT"
                    )
                raise WorkbenchError(
                    "sweep",
                    "LOCK_TIMEOUT",
                    str(error),
                    stage="sweep",
                    rerun=rerun,
                ) from None
            except WorkbenchError as error:
                if operation.open_stage is not None:
                    operation.terminal(
                        "sweep", "fail", error.error_code
                    )
                raise
            operation.terminal("sweep", "pass")
            return {
                "schema_version": "varp.workbench.sweep.v1",
                "command": "sweep",
                "status": "success",
                "sweep_id": sweep_id,
                "plan_sha256": binding["plan_sha256"],
                "total": len(cases),
                **summary,
                "root": str(
                    sweep_root.relative_to(self.project_root).as_posix()
                ),
                "current_version": version,
                "resumed": resumed,
            }

    # Reproduce uses producer-archive code through a private entry point.

    def _run_with_context(
        self,
        config: dict[str, Any],
        run_id: str,
        context: ProducerContext,
        destination_root: Path,
        cancellation: CancellationToken | None = None,
    ) -> Path:
        """Private archive-only executor; caller must verify the context."""

        if (
            re.fullmatch(r"[0-9a-f]{40}", context.commit) is None
            or not context.source_inputs
        ):
            raise ValueError("invalid producer context")
        raw_bytes = canonical_json(config)
        rerun = self._rerun("run", "CONFIG", "--run-id", run_id)
        operation = self._operation("run", f"run:{run_id}")
        self._prepared_stage(operation, "source", cancellation, rerun)
        operation.start("config")
        try:
            self._check_cancel(
                "run", cancellation, stage="config", rerun=rerun
            )
        except WorkbenchError as error:
            operation.terminal("config", "fail", error.error_code)
            raise
        resolved = self._resolve_config("run", config, rerun)
        operation.terminal("config", "pass")
        operation.start("plugins")
        try:
            self._check_cancel(
                "run", cancellation, stage="plugins", rerun=rerun
            )
        except WorkbenchError as error:
            operation.terminal("plugins", "fail", error.error_code)
            raise
        plugins = self._plugin_records(resolved, "run", rerun)
        operation.terminal("plugins", "pass")
        destination = destination_root / "runs" / run_id
        staging = destination_root / ".staging" / run_id
        staging.mkdir(parents=True)
        operation.bind_sink(staging / "events.jsonl")
        invocation = {
            "command": "run",
            "config_sha256": sha256_bytes(canonical_json(resolved)),
            "run_id": run_id,
        }
        self._write_run_artifacts(
            staging,
            run_id=run_id,
            raw_bytes=raw_bytes,
            resolved=resolved,
            operation=operation,
            commit=context.commit,
            sources=list(context.source_inputs),
            plugins=plugins,
            invocation=invocation,
            token=cancellation,
            rerun=rerun,
        )
        self._validate_run(staging, verify_source=False)
        destination.parent.mkdir(parents=True, exist_ok=True)
        os.replace(staging, destination)
        return destination

    def reproduce(
        self,
        run: Path | str,
        cancellation: CancellationToken | None = None,
    ) -> dict[str, Any]:
        try:
            self._producer_source(
                "reproduce", self._rerun("reproduce", str(run))
            )
        except WorkbenchError as wrapped:
            self._emit_pre_failure("reproduce", run, wrapped)
            raise wrapped from None
        try:
            source = self._resolve_run(run)
            manifest = self._validate_run(source)
            commit = manifest["producer_commit"]
            if re.fullmatch(r"[0-9a-f]{40}", commit) is None:
                raise ValueError("producer commit is malformed")
            if git(self.project_root, "cat-file", "-t", commit) != "commit":
                raise ValueError("producer commit is unavailable")
            observed_sources = source_inputs(self.project_root, commit)
            if observed_sources != manifest["source_inputs"]:
                raise ValueError("producer source manifest mismatch")
        except Exception as error:
            wrapped = WorkbenchError(
                "reproduce",
                "REPRODUCE_MISMATCH",
                str(error),
                stage="reproduce",
                rerun=self._rerun("reproduce", str(run)),
            )
            self._emit_pre_failure("reproduce", run, wrapped)
            raise wrapped from None
        operation = self._operation(
            "reproduce", f"reproduce:{manifest['run_id']}"
        )
        with self._serialize(operation.operation_id):
            operation.start("reproduce")
            try:
                self._check_cancel(
                    "reproduce",
                    cancellation,
                    stage="reproduce",
                    rerun=self._rerun("reproduce", str(run)),
                )
                with tempfile.TemporaryDirectory(
                    prefix="varp-g08-reproduce-"
                ) as temporary:
                    temporary_root = Path(temporary)
                    archive_path = temporary_root / "source.tar"
                    archive = subprocess.run(
                        ["git", "archive", "--format=tar", commit],
                        cwd=self.project_root,
                        capture_output=True,
                        check=True,
                    ).stdout
                    write_atomic(archive_path, archive)
                    source_root = temporary_root / "source"
                    source_root.mkdir()
                    with tarfile.open(archive_path, "r:") as stream:
                        for member in stream.getmembers():
                            member_path = (source_root / member.name).resolve()
                            if (
                                member_path != source_root
                                and source_root.resolve()
                                not in member_path.parents
                            ):
                                raise ValueError(
                                    "producer archive path escapes root"
                                )
                        stream.extractall(source_root)
                    context_path = temporary_root / "context.json"
                    write_canonical(
                        context_path,
                        {
                            "commit": commit,
                            "source_inputs": manifest["source_inputs"],
                        },
                    )
                    config_path = temporary_root / "config.json"
                    write_atomic(
                        config_path,
                        (source / "config.input.json").read_bytes(),
                    )
                    output_root = temporary_root / "output"
                    cancel_path = temporary_root / "CANCEL"
                    code = (
                        "from pathlib import Path;"
                        "from varp.workbench import _archive_reproduce_entry;"
                        "_archive_reproduce_entry("
                        "Path(__import__('sys').argv[1]),"
                        "Path(__import__('sys').argv[2]),"
                        "Path(__import__('sys').argv[3]),"
                        "__import__('sys').argv[4],"
                        "Path(__import__('sys').argv[5]))"
                    )
                    environment = dict(os.environ)
                    environment["PYTHONPATH"] = str(source_root / "src")
                    process = subprocess.Popen(
                        [
                            sys.executable,
                            "-c",
                            code,
                            config_path.as_posix(),
                            context_path.as_posix(),
                            output_root.as_posix(),
                            manifest["run_id"],
                            cancel_path.as_posix(),
                        ],
                        cwd=source_root,
                        env=environment,
                        text=True,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                    )
                    cancel_started: float | None = None
                    while process.poll() is None:
                        if cancellation is not None and cancellation.canceled:
                            if cancel_started is None:
                                write_atomic(cancel_path, b"canceled\n")
                                cancel_started = time.monotonic()
                            elif time.monotonic() - cancel_started > 5:
                                process.terminate()
                        time.sleep(0.02)
                    stdout, stderr = process.communicate()
                    if cancellation is not None and cancellation.canceled:
                        raise WorkbenchError(
                            "reproduce",
                            "RUN_CANCELED",
                            "reproduce canceled",
                            stage="reproduce",
                            rerun=self._rerun(
                                "reproduce", str(run)
                            ),
                        )
                    if process.returncode:
                        raise ValueError(
                            "producer archive execution failed: "
                            + stderr.strip()
                        )
                    reproduced = (
                        output_root / "runs" / manifest["run_id"]
                    )
                    compared = sorted(RUN_FILES)
                    for relative in compared:
                        if (source / relative).read_bytes() != (
                            reproduced / relative
                        ).read_bytes():
                            raise ValueError(
                                f"reproduced bytes differ: {relative}"
                            )
                operation.terminal("reproduce", "pass")
                return {
                    "schema_version": "varp.workbench.reproduce.v1",
                    "command": "reproduce",
                    "status": "success",
                    "run_id": manifest["run_id"],
                    "producer_commit": commit,
                    "compared_paths": compared,
                    "reproduced": True,
                }
            except WorkbenchError:
                if operation.open_stage is not None:
                    operation.terminal(
                        "reproduce", "fail", "RUN_CANCELED"
                    )
                raise
            except Exception as error:
                if operation.open_stage is not None:
                    operation.terminal(
                        "reproduce", "fail", "REPRODUCE_MISMATCH"
                    )
                raise WorkbenchError(
                    "reproduce",
                    "REPRODUCE_MISMATCH",
                    str(error),
                    stage="reproduce",
                    rerun=self._rerun("reproduce", str(run)),
                ) from None


def _archive_reproduce_entry(
    config_path: Path,
    context_path: Path,
    output_root: Path,
    run_id: str,
    cancel_path: Path,
) -> None:
    """Private subprocess entry used only after the caller verifies blobs."""

    config = strict_json_bytes(config_path.read_bytes())
    context_raw = strict_json_bytes(context_path.read_bytes())
    if not isinstance(config, dict) or set(context_raw) != {
        "commit",
        "source_inputs",
    }:
        raise ValueError("invalid archive reproduce input")
    root = Path.cwd().resolve()
    expected = tuple(context_raw["source_inputs"])
    for item in expected:
        path = root / item["path"]
        if (
            not path.is_file()
            or path.is_symlink()
            or sha256_file(path) != item["sha256"]
        ):
            raise ValueError(f"archive source blob mismatch: {item['path']}")
        observed_mode = "100755" if os.access(path, os.X_OK) else "100644"
        if observed_mode != item["mode"]:
            raise ValueError(f"archive source mode mismatch: {item['path']}")
    workbench = Workbench(root)
    workbench._run_with_context(
        config,
        run_id,
        ProducerContext(context_raw["commit"], expected),
        output_root,
        _FileCancellationToken(cancel_path),
    )
