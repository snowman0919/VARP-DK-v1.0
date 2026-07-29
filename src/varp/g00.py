"""G00 read-only legacy intake and 16x4 INT8 MatVec baseline evidence."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import statistics
import subprocess
import tempfile
from typing import Any, Iterable


EXPECTED_OUTPUTS = (-271, 239, 287, 797)
EXPECTED_CYCLES = 65
INPUT_DIM = 16
OUTPUT_DIM = 4
SOURCE_FILE = Path("src/main/scala/qk/DecodeMatVecInt8.scala")
TEST_FILE = Path("src/test/scala/qk/DecodeMatVecInt8Sim.scala")
BOARD_CSV = Path("fpga_jtag_matvec.csv")
BOARD_SUMMARY = Path("fpga_jtag_summary.json")
BOARD_MANIFEST = Path("BOARD_RUN_MANIFEST.md")
REQUIRED_RUN_FILES = {
    "manifest.json",
    "config.resolved.yaml",
    "environment.json",
    "git_state.json",
    "stdout.log",
    "stderr.log",
    "raw_events.csv",
    "counters.json",
    "metrics.csv",
    "correctness.json",
    "waveform.vcd",
    "baseline.csv",
    "report.md",
    "checksums.sha256",
    "legacy_hdl_manifest.json",
    "legacy_data_manifest.json",
    "legacy_integrity.json",
    "waveform_provenance.json",
    "known_differences.md",
    "claim_audit.json",
}


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_json(path: Path, payload: Any) -> None:
    path.write_text(
        json.dumps(payload, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def tool_version(command: str, *arguments: str) -> dict[str, Any]:
    executable = shutil.which(command)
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


def resolve_roots() -> tuple[Path, Path, Path]:
    missing = [
        name
        for name in ("PROJECT_ROOT", "LEGACY_HDL_ROOT", "LEGACY_DATA_ROOT")
        if not os.environ.get(name)
    ]
    if missing:
        raise ValueError(f"missing environment variables: {', '.join(missing)}")
    project = Path(os.environ["PROJECT_ROOT"]).resolve(strict=True)
    hdl = Path(os.environ["LEGACY_HDL_ROOT"]).resolve(strict=True)
    data = Path(os.environ["LEGACY_DATA_ROOT"]).resolve(strict=True)
    for name, path in (
        ("PROJECT_ROOT", project),
        ("LEGACY_HDL_ROOT", hdl),
        ("LEGACY_DATA_ROOT", data),
    ):
        if not path.is_dir():
            raise ValueError(f"{name} is not a directory: {path}")
    if project == hdl or project == data:
        raise ValueError("project and legacy roots must be distinct")
    if project.is_relative_to(hdl) or project.is_relative_to(data):
        raise ValueError("project root must not be nested below a legacy root")
    if hdl.is_relative_to(project) or data.is_relative_to(project):
        raise ValueError("legacy roots must not be nested below the project")
    return project, hdl, data


def file_manifest(root: Path) -> dict[str, Any]:
    files: list[dict[str, Any]] = []
    for path in sorted(candidate for candidate in root.rglob("*") if candidate.is_file()):
        stat = path.stat()
        files.append(
            {
                "path": path.relative_to(root).as_posix(),
                "bytes": stat.st_size,
                "sha256": sha256(path),
            }
        )
    canonical = json.dumps(files, separators=(",", ":"), sort_keys=True).encode()
    return {
        "root": str(root),
        "file_count": len(files),
        "total_bytes": sum(item["bytes"] for item in files),
        "manifest_sha256": hashlib.sha256(canonical).hexdigest(),
        "files": files,
    }


def deterministic_activation(input_dim: int = INPUT_DIM) -> list[int]:
    activation: list[int] = []
    for index in range(input_dim):
        raw = ((index * 9 + 5) % 31) - 15
        adjusted = (11 if index % 2 == 0 else -11) if raw == 0 else raw
        activation.append(max(-128, min(127, adjusted)))
    return activation


def deterministic_weight(output_index: int, input_index: int) -> int:
    raw = ((output_index + 3) * (input_index + 5) + output_index * 7) % 29
    signed = raw - 14
    adjusted = signed if (output_index + input_index) % 2 == 0 else -signed
    if adjusted == 0:
        adjusted = output_index - input_index
    return max(-128, min(127, adjusted))


def cpu_reference() -> tuple[int, ...]:
    activation = deterministic_activation()
    return tuple(
        sum(
            value * deterministic_weight(output_index, input_index)
            for input_index, value in enumerate(activation)
        )
        for output_index in range(OUTPUT_DIM)
    )


def parse_outputs(value: str) -> tuple[int, ...]:
    return tuple(int(item) for item in value.split())


def load_board_rows(data_root: Path) -> list[dict[str, str]]:
    path = data_root / BOARD_CSV
    with path.open(newline="", encoding="utf-8") as stream:
        rows = list(csv.DictReader(stream))
    if not rows:
        raise ValueError(f"board CSV has no rows: {path}")
    for row in rows:
        if int(row["input_dim"]) != INPUT_DIM or int(row["output_dim"]) != OUTPUT_DIM:
            raise ValueError("board CSV contains a non-16x4 result")
        if int(row["compute_cycles"]) != EXPECTED_CYCLES:
            raise ValueError("board CSV contains a non-65-cycle result")
        if row["correctness_pass"].lower() != "true" or row["run_status"] != "pass":
            raise ValueError("board CSV contains a failed result")
        if parse_outputs(row["reference"]) != EXPECTED_OUTPUTS:
            raise ValueError("board CSV reference differs from the CPU reference")
        if parse_outputs(row["result"]) != EXPECTED_OUTPUTS:
            raise ValueError("board CSV result differs from the CPU reference")
    return rows


def copy_legacy_project(hdl_root: Path, destination: Path) -> None:
    shutil.copy2(hdl_root / "build.sbt", destination / "build.sbt")
    shutil.copytree(hdl_root / "project", destination / "project")
    shutil.copytree(hdl_root / "src", destination / "src")


def run_rtl_baseline(
    project_root: Path,
    hdl_root: Path,
    *,
    seed: int,
) -> tuple[str, str, Path, tuple[int, ...], int, int, str]:
    build_root = project_root / "build"
    build_root.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="g00-", dir=build_root) as temporary:
        work = Path(temporary) / "hw/spinal"
        work.mkdir(parents=True)
        copy_legacy_project(hdl_root, work)
        execution_test = work / TEST_FILE
        original_test = execution_test.read_text(encoding="utf-8")
        seed_marker = ".doSim { dut =>"
        if original_test.count(seed_marker) != 1:
            raise RuntimeError(
                "legacy harness no longer has one adaptable doSim call"
            )
        adapted_test = original_test.replace(
            seed_marker,
            f".doSim(seed = {seed}) {{ dut =>",
        )
        execution_test.write_text(adapted_test, encoding="utf-8")
        execution_test_sha256 = sha256(execution_test)
        completed = subprocess.run(
            [
                "sbt",
                "testOnly qk.DecodeMatVecInt8Sim -- "
                '-t "DecodeMatVecInt8 matches deterministic software reference"',
            ],
            cwd=work,
            check=False,
            capture_output=True,
            text=True,
            timeout=600,
        )
        combined = completed.stdout + "\n" + completed.stderr
        match = re.search(
            r"DecodeMatVecInt8Sim PASS: expected=\[([^\]]+)\] "
            r"observed=\[([^\]]+)\] cycles=(\d+)",
            combined,
        )
        if completed.returncode != 0 or match is None:
            raise RuntimeError(
                "legacy RTL baseline failed; inspect captured sbt output"
            )
        expected = tuple(int(item) for item in match.group(1).split(","))
        observed = tuple(int(item) for item in match.group(2).split(","))
        cycles = int(match.group(3))
        seed_match = re.search(r"Start DecodeMatVecInt8 test simulation with seed (\d+)", combined)
        simulator_seed = int(seed_match.group(1)) if seed_match else -1
        if simulator_seed != seed:
            raise RuntimeError(
                f"simulator seed mismatch: requested={seed}, observed={simulator_seed}"
            )
        wave = work / "generated/simWorkspace/DecodeMatVecInt8/test/wave.vcd"
        if not wave.is_file():
            raise RuntimeError(f"RTL baseline did not produce waveform: {wave}")
        retained_wave = project_root / "build" / "g00-waveform.vcd"
        shutil.copy2(wave, retained_wave)
        return (
            completed.stdout,
            completed.stderr,
            retained_wave,
            observed,
            cycles,
            simulator_seed,
            execution_test_sha256,
        )


def git_payload(project_root: Path, legacy_root: Path) -> dict[str, Any]:
    def git(command: Iterable[str], cwd: Path) -> str:
        completed = subprocess.run(
            ["git", *command],
            cwd=cwd,
            check=False,
            capture_output=True,
            text=True,
        )
        return completed.stdout.strip()

    return {
        "project_commit": git(("rev-parse", "HEAD"), project_root) or "unborn",
        "project_status": git(("status", "--short"), project_root),
        "legacy_repository": str(legacy_root),
        "legacy_commit": git(("rev-parse", "HEAD"), legacy_root) or "unknown",
        "legacy_scoped_status": git(
            (
                "status",
                "--short",
                "--",
                str(Path(os.environ["LEGACY_HDL_ROOT"]).resolve()),
                str(Path(os.environ["LEGACY_DATA_ROOT"]).resolve()),
            ),
            legacy_root,
        ),
    }


def environment_payload(build_sbt_version: str | None = None) -> dict[str, Any]:
    tools = {
        "git": tool_version("git", "--version"),
        "java": tool_version("java", "-version"),
        "sbt_wrapper": tool_version("sbt", "--script-version"),
        "verilator": tool_version("verilator", "--version"),
        "python3": tool_version("python3", "--version"),
    }
    if build_sbt_version is not None:
        tools["sbt_build"] = {
            "available": True,
            "path": "project/build.properties",
            "version": build_sbt_version,
        }
    return {
        "host": {
            "platform": platform.platform(),
            "machine": platform.machine(),
            "python": platform.python_version(),
        },
        "tools": tools,
    }


def write_csv(path: Path, fieldnames: list[str], rows: list[dict[str, Any]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def generate_evidence(run_id: str, *, seed: int = 1) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9_-]+", run_id):
        raise ValueError("run-id may contain only letters, digits, '-' and '_'")
    if seed < 0 or seed > 2**31 - 1:
        raise ValueError("seed must be in the range 0..2147483647")
    project_root, hdl_root, data_root = resolve_roots()
    for required in (SOURCE_FILE, TEST_FILE):
        if not (hdl_root / required).is_file():
            raise ValueError(f"legacy HDL file is missing: {required}")
    for required in (BOARD_CSV, BOARD_SUMMARY, BOARD_MANIFEST):
        if not (data_root / required).is_file():
            raise ValueError(f"legacy data file is missing: {required}")

    before_hdl = file_manifest(hdl_root)
    before_data = file_manifest(data_root)
    legacy_repo = hdl_root
    while legacy_repo.parent != legacy_repo and not (legacy_repo / ".git").exists():
        legacy_repo = legacy_repo.parent
    initial_git_payload = git_payload(project_root, legacy_repo)
    board_rows = load_board_rows(data_root)
    reference = cpu_reference()
    if reference != EXPECTED_OUTPUTS:
        raise AssertionError(f"CPU reference changed: {reference}")

    (
        stdout,
        stderr,
        retained_wave,
        rtl_outputs,
        rtl_cycles,
        simulator_seed,
        execution_test_sha256,
    ) = (
        run_rtl_baseline(project_root, hdl_root, seed=seed)
    )
    after_hdl = file_manifest(hdl_root)
    after_data = file_manifest(data_root)
    if before_hdl["manifest_sha256"] != after_hdl["manifest_sha256"]:
        raise RuntimeError("LEGACY_HDL_ROOT changed during G00")
    if before_data["manifest_sha256"] != after_data["manifest_sha256"]:
        raise RuntimeError("LEGACY_DATA_ROOT changed during G00")
    if rtl_outputs != reference or rtl_cycles != EXPECTED_CYCLES:
        raise RuntimeError(
            f"RTL baseline mismatch: outputs={rtl_outputs}, cycles={rtl_cycles}"
        )

    run_dir = project_root / "results/runs" / run_id
    if run_dir.exists():
        shutil.rmtree(run_dir)
    run_dir.mkdir(parents=True)
    shutil.copy2(retained_wave, run_dir / "waveform.vcd")
    retained_wave.unlink()
    (run_dir / "stdout.log").write_text(stdout, encoding="utf-8")
    (run_dir / "stderr.log").write_text(stderr, encoding="utf-8")
    write_json(run_dir / "legacy_hdl_manifest.json", before_hdl)
    write_json(run_dir / "legacy_data_manifest.json", before_data)
    sbt_match = re.search(r"welcome to sbt ([0-9][^\s]*)", stdout)
    if sbt_match is None:
        raise RuntimeError("could not identify the sbt build version")
    write_json(
        run_dir / "environment.json",
        environment_payload(build_sbt_version=sbt_match.group(1)),
    )

    write_json(run_dir / "git_state.json", initial_git_payload)
    config_text = (
        "goal: G00\n"
        f"run_id: {run_id}\n"
        "workload:\n"
        "  type: int8_matvec\n"
        f"  input_dim: {INPUT_DIM}\n"
        f"  output_dim: {OUTPUT_DIM}\n"
        "baseline:\n"
        f"  expected_cycles: {EXPECTED_CYCLES}\n"
        f"  simulator_seed: {seed}\n"
        "  seed_control: pre_execution_harness_input\n"
        "claim_labels:\n"
        "  board_csv: physical_measured\n"
        "  local_rerun: rtl_simulated\n"
    )
    (run_dir / "config.resolved.yaml").write_text(config_text, encoding="utf-8")
    config_sha256 = sha256(run_dir / "config.resolved.yaml")

    raw_rows: list[dict[str, Any]] = []
    for row in board_rows:
        raw_rows.append(
            {
                "evidence_type": "physical_measured",
                "sequence": row["seq"],
                "input_dim": row["input_dim"],
                "output_dim": row["output_dim"],
                "compute_cycles": row["compute_cycles"],
                "clock_hz": row["clock_hz"],
                "outputs": row["result"],
                "correctness_pass": row["correctness_pass"].lower(),
                "source": BOARD_CSV.as_posix(),
            }
        )
    raw_rows.append(
        {
            "evidence_type": "rtl_simulated",
            "sequence": 0,
            "input_dim": INPUT_DIM,
            "output_dim": OUTPUT_DIM,
            "compute_cycles": rtl_cycles,
            "clock_hz": "",
            "outputs": " ".join(str(value) for value in rtl_outputs),
            "correctness_pass": "true",
            "source": TEST_FILE.as_posix(),
        }
    )
    raw_fields = [
        "evidence_type",
        "sequence",
        "input_dim",
        "output_dim",
        "compute_cycles",
        "clock_hz",
        "outputs",
        "correctness_pass",
        "source",
    ]
    write_csv(run_dir / "raw_events.csv", raw_fields, raw_rows)

    board_cycles = [int(row["compute_cycles"]) for row in board_rows]
    baseline_rows = [
        {
            "evidence_type": "physical_measured",
            "runs": len(board_rows),
            "pass_count": len(board_rows),
            "cycles_mean": statistics.mean(board_cycles),
            "cycles_p50": statistics.median(board_cycles),
            "cycles_p95": sorted(board_cycles)[int(0.95 * (len(board_cycles) - 1))],
            "outputs": " ".join(str(value) for value in reference),
            "claim_scope": "DE10-Lite 16x4 primitive internal counter",
        },
        {
            "evidence_type": "rtl_simulated",
            "runs": 1,
            "pass_count": 1,
            "cycles_mean": rtl_cycles,
            "cycles_p50": rtl_cycles,
            "cycles_p95": rtl_cycles,
            "outputs": " ".join(str(value) for value in rtl_outputs),
            "claim_scope": "local SpinalHDL/Verilator 16x4 regression",
        },
        {
            "evidence_type": "modeled",
            "runs": 1,
            "pass_count": 1,
            "cycles_mean": "",
            "cycles_p50": "",
            "cycles_p95": "",
            "outputs": " ".join(str(value) for value in reference),
            "claim_scope": "integer functional reference; no timing claim",
        },
    ]
    baseline_fields = [
        "evidence_type",
        "runs",
        "pass_count",
        "cycles_mean",
        "cycles_p50",
        "cycles_p95",
        "outputs",
        "claim_scope",
    ]
    write_csv(run_dir / "baseline.csv", baseline_fields, baseline_rows)
    write_csv(run_dir / "metrics.csv", baseline_fields, baseline_rows)
    write_json(
        run_dir / "counters.json",
        {
            "physical_board": {
                "runs": len(board_rows),
                "compute_cycles_mean": statistics.mean(board_cycles),
                "compute_cycles_p50": statistics.median(board_cycles),
                "compute_cycles_p95": sorted(board_cycles)[
                    int(0.95 * (len(board_cycles) - 1))
                ],
            },
            "rtl_simulation": {
                "runs": 1,
                "compute_cycles": rtl_cycles,
                "simulator_seed": simulator_seed,
            },
        },
    )
    write_json(
        run_dir / "correctness.json",
        {
            "status": "pass",
            "cpu_reference": list(reference),
            "board_rows_checked": len(board_rows),
            "board_all_exact": True,
            "rtl_outputs": list(rtl_outputs),
            "rtl_exact": rtl_outputs == reference,
            "cycles_exact": rtl_cycles == EXPECTED_CYCLES,
            "legacy_hdl_unchanged": True,
            "legacy_data_unchanged": True,
        },
    )
    write_json(
        run_dir / "manifest.json",
        {
            "schema_version": 1,
            "goal": "G00",
            "run_id": run_id,
            "workload": "16x4 INT8 MatVec",
            "legacy_hdl_root": str(hdl_root),
            "legacy_data_root": str(data_root),
            "legacy_source": SOURCE_FILE.as_posix(),
            "legacy_test": TEST_FILE.as_posix(),
            "board_data": BOARD_CSV.as_posix(),
            "simulator_seed": simulator_seed,
            "expected_outputs": list(reference),
            "expected_cycles": EXPECTED_CYCLES,
            "inputs": [
                {
                    "role": "rtl_source",
                    "path": SOURCE_FILE.as_posix(),
                    "sha256": sha256(hdl_root / SOURCE_FILE),
                },
                {
                    "role": "rtl_test",
                    "path": TEST_FILE.as_posix(),
                    "sha256": sha256(hdl_root / TEST_FILE),
                    "execution_copy_sha256": execution_test_sha256,
                    "execution_adaptation": f"doSim(seed = {seed})",
                },
                {
                    "role": "historical_board_csv",
                    "path": BOARD_CSV.as_posix(),
                    "sha256": sha256(data_root / BOARD_CSV),
                },
            ],
            "license_status": (
                "legacy repository has no root license; no legacy source is "
                "imported into the implementation tree"
            ),
        },
    )
    write_json(
        run_dir / "waveform_provenance.json",
        {
            "schema_version": 1,
            "run_id": run_id,
            "backend": "verilator",
            "evidence_type": "rtl_simulated",
            "format": "VCD",
            "top": "DecodeMatVecInt8",
            "source_path": SOURCE_FILE.as_posix(),
            "source_sha256": sha256(hdl_root / SOURCE_FILE),
            "test_path": TEST_FILE.as_posix(),
            "test_sha256": sha256(hdl_root / TEST_FILE),
            "simulator_seed": simulator_seed,
            "timescale_ps": 1,
            "clock_period_ps": 10,
            "verilator_version": environment_payload()["tools"]["verilator"][
                "version"
            ],
            "resolved_config": "config.resolved.yaml",
            "resolved_config_sha256": config_sha256,
            "capture_command": (
                f"make g00 G00_RUN_ID={run_id} G00_SEED={seed}"
            ),
            "capture_cwd": str(project_root),
            "internal_command": [
                "sbt",
                (
                    "testOnly qk.DecodeMatVecInt8Sim -- "
                    '-t "DecodeMatVecInt8 matches deterministic software reference"'
                ),
            ],
            "start_event": "io_start deasserted after one sampled assertion",
            "stop_event": "io_done observed high at a sampled clock edge",
            "latency_definition": (
                "waitSampling polls after start deassertion until done is high"
            ),
            "required_signals": [
                "clk",
                "reset",
                "io_start",
                "io_busy",
                "io_done",
                "io_outputs_0",
                "io_outputs_1",
                "io_outputs_2",
                "io_outputs_3",
            ],
            "waveform": "waveform.vcd",
            "waveform_sha256": sha256(run_dir / "waveform.vcd"),
        },
    )
    known_differences = """# G00 known differences

1. The current Linux run is a Verilator simulation, not a new DE10-Lite run.
2. The historical board CSV records SOF SHA-256 `d3e07b8b...`, while another
   checked legacy Quartus output is `40a4f841...`; the available records do not
   close the source → compiled SOF → programmed-board chain.
3. The board manifest names source revision `70953945`; the inspected legacy
   repository is at a later commit. The fixed tileDim=1 behavior agrees, but
   artifact identity is not inferred from that agreement.
4. The legacy repository has no root LICENSE/COPYING/NOTICE/SPDX declaration.
   No legacy HDL, Quartus IP, or SOF is imported or redistributed here.
5. `65 cycles` is an internal counter/polling-boundary observation. The board
   record's 1.3 µs value is a derived `65 / 50 MHz` conversion, not an external
   latency measurement. JTAG wall time is host-tool overhead.
6. The legacy directories are owner-writable on this host. G00 proves that
   their complete pre/post SHA-256 manifests are equal; it does not claim an
   OS-enforced read-only mount.
"""
    (run_dir / "known_differences.md").write_text(
        known_differences, encoding="utf-8"
    )
    write_json(
        run_dir / "legacy_integrity.json",
        {
            "schema_version": 1,
            "hdl": {
                "before_manifest_sha256": before_hdl["manifest_sha256"],
                "after_manifest_sha256": after_hdl["manifest_sha256"],
                "equal": before_hdl["manifest_sha256"]
                == after_hdl["manifest_sha256"],
                "file_count_before": before_hdl["file_count"],
                "file_count_after": after_hdl["file_count"],
            },
            "data": {
                "before_manifest_sha256": before_data["manifest_sha256"],
                "after_manifest_sha256": after_data["manifest_sha256"],
                "equal": before_data["manifest_sha256"]
                == after_data["manifest_sha256"],
                "file_count_before": before_data["file_count"],
                "file_count_after": after_data["file_count"],
            },
        },
    )
    write_json(
        run_dir / "claim_audit.json",
        {
            "schema_version": 1,
            "claims": [
                {
                    "id": "G00-C01",
                    "label": "rtl_simulated",
                    "status": "supported",
                    "claim": (
                        "The fresh fixed 16x4 INT8 MatVec simulation is "
                        "bit-exact with the integer reference."
                    ),
                    "evidence": ["stdout.log", "correctness.json", "waveform.vcd"],
                },
                {
                    "id": "G00-C02",
                    "label": "rtl_simulated",
                    "status": "supported",
                    "claim": (
                        "The defined completion polling interval is 65 cycles."
                    ),
                    "evidence": ["stdout.log", "counters.json", "waveform.vcd"],
                },
                {
                    "id": "G00-C03",
                    "label": "physical_measured",
                    "status": "historical_provenance_incomplete",
                    "claim": (
                        "The preserved legacy DE10-Lite records report 20/20 "
                        "exact runs and an on-board internal counter of 65."
                    ),
                    "evidence": [
                        "raw_events.csv",
                        "legacy_data_manifest.json",
                        "known_differences.md",
                    ],
                },
                {
                    "id": "G00-C04",
                    "label": "modeled",
                    "status": "supported_but_not_used_as_measured_latency",
                    "claim": "65 cycles / assumed 50 MHz equals 1.3 microseconds.",
                    "evidence": ["raw_events.csv", "known_differences.md"],
                },
            ],
            "provenance_checks": [
                {
                    "id": "G00-P01",
                    "status": "supported",
                    "check": "Legacy pre/post file manifests are identical.",
                    "evidence": [
                        "legacy_integrity.json",
                        "legacy_hdl_manifest.json",
                        "legacy_data_manifest.json",
                    ],
                }
            ],
            "prohibited_claims": [
                "actual DDR3 effective bandwidth",
                "projection-scale latency",
                "end-to-end ONNX or LLM speedup",
                "physical power or product performance",
            ],
        },
    )
    report = f"""# G00 16×4 INT8 MatVec baseline

## Result

- CPU reference: `{list(reference)}`
- Preserved DE10-Lite evidence: {len(board_rows)}/{len(board_rows)} exact,
  {EXPECTED_CYCLES} internal compute cycles (`physical measured`)
- Fresh SpinalHDL/Verilator rerun: exact outputs, {rtl_cycles} cycles
  (`RTL simulated`)
- Legacy HDL manifest unchanged:
  `{before_hdl['manifest_sha256']}`
- Legacy data manifest unchanged:
  `{before_data['manifest_sha256']}`

## Known differences and limits

The board CSV is preserved evidence from Windows Pocket4/DE10-Lite; this Linux
run did not access the board. The fresh waveform comes from Verilator. JTAG
wall time is not compute latency. Neither result demonstrates projection-scale
latency, actual DDR3 bandwidth, end-to-end ONNX speedup, power, or product
performance. The legacy repository has no root license, so G00 records an
interface/import plan and uses only a temporary execution copy; no legacy HDL
is imported into the new implementation source tree.

## Reproduce

```bash
export PROJECT_ROOT={project_root}
export LEGACY_HDL_ROOT={hdl_root}
export LEGACY_DATA_ROOT={data_root}
make reproduce
```
"""
    (run_dir / "report.md").write_text(report, encoding="utf-8")
    checksum_lines = [
        f"{sha256(path)}  {path.relative_to(run_dir).as_posix()}"
        for path in sorted(run_dir.rglob("*"))
        if path.is_file() and path.name != "checksums.sha256"
    ]
    (run_dir / "checksums.sha256").write_text(
        "\n".join(checksum_lines) + "\n",
        encoding="utf-8",
    )
    tables_dir = project_root / "results/tables"
    reports_dir = project_root / "results/reports"
    tables_dir.mkdir(parents=True, exist_ok=True)
    reports_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(run_dir / "baseline.csv", tables_dir / "G00_baseline.csv")
    shutil.copy2(run_dir / "report.md", reports_dir / "G00_baseline_report.md")
    return run_dir


def validate_evidence(run_id: str) -> dict[str, Any]:
    project_root, hdl_root, data_root = resolve_roots()
    run_dir = project_root / "results/runs" / run_id
    if not run_dir.is_dir():
        raise ValueError(f"run does not exist: {run_dir}")
    missing = sorted(REQUIRED_RUN_FILES - {path.name for path in run_dir.iterdir()})
    if missing:
        raise ValueError(f"run is missing required files: {', '.join(missing)}")
    for line in (run_dir / "checksums.sha256").read_text(encoding="utf-8").splitlines():
        expected, relative = line.split("  ", 1)
        path = run_dir / relative
        if not path.is_file() or sha256(path) != expected:
            raise ValueError(f"checksum mismatch: {relative}")
    correctness = json.loads(
        (run_dir / "correctness.json").read_text(encoding="utf-8")
    )
    if correctness.get("status") != "pass":
        raise ValueError("correctness status is not pass")
    if not all(
        correctness.get(key) is True
        for key in (
            "board_all_exact",
            "rtl_exact",
            "cycles_exact",
            "legacy_hdl_unchanged",
            "legacy_data_unchanged",
        )
    ):
        raise ValueError("one or more G00 correctness gates failed")

    manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    input_paths = {
        "rtl_source": hdl_root / SOURCE_FILE,
        "rtl_test": hdl_root / TEST_FILE,
        "historical_board_csv": data_root / BOARD_CSV,
    }
    for source in manifest.get("inputs", []):
        role = source.get("role")
        if role not in input_paths:
            raise ValueError(f"unknown manifest input role: {role}")
        if sha256(input_paths[role]) != source.get("sha256"):
            raise ValueError(f"manifest input hash mismatch: {role}")
    if set(input_paths) != {
        item.get("role") for item in manifest.get("inputs", [])
    }:
        raise ValueError("manifest input roles are incomplete")

    with (run_dir / "baseline.csv").open(newline="", encoding="utf-8") as stream:
        baseline = {row["evidence_type"]: row for row in csv.DictReader(stream)}
    if set(baseline) != {"physical_measured", "rtl_simulated", "modeled"}:
        raise ValueError("baseline evidence taxonomy mismatch")
    for label in ("physical_measured", "rtl_simulated"):
        if int(float(baseline[label]["cycles_mean"])) != EXPECTED_CYCLES:
            raise ValueError(f"baseline cycle mismatch: {label}")
        if parse_outputs(baseline[label]["outputs"]) != EXPECTED_OUTPUTS:
            raise ValueError(f"baseline output mismatch: {label}")
    if int(baseline["physical_measured"]["runs"]) != 20:
        raise ValueError("historical physical baseline must have 20 rows")

    with (run_dir / "raw_events.csv").open(
        newline="", encoding="utf-8"
    ) as stream:
        raw_rows = list(csv.DictReader(stream))
    physical_rows = [
        row for row in raw_rows if row["evidence_type"] == "physical_measured"
    ]
    rtl_rows = [
        row for row in raw_rows if row["evidence_type"] == "rtl_simulated"
    ]
    if len(physical_rows) != 20 or len(rtl_rows) != 1:
        raise ValueError("raw event evidence must contain 20 physical + 1 RTL rows")
    for row in [*physical_rows, *rtl_rows]:
        if int(row["compute_cycles"]) != EXPECTED_CYCLES:
            raise ValueError("raw event cycle mismatch")
        if parse_outputs(row["outputs"]) != EXPECTED_OUTPUTS:
            raise ValueError("raw event output mismatch")
        if row["correctness_pass"] != "true":
            raise ValueError("raw event correctness mismatch")

    counters = json.loads((run_dir / "counters.json").read_text(encoding="utf-8"))
    if counters["physical_board"]["runs"] != 20:
        raise ValueError("counter physical run count mismatch")
    if counters["rtl_simulation"]["compute_cycles"] != EXPECTED_CYCLES:
        raise ValueError("counter RTL cycle mismatch")

    config_text = (run_dir / "config.resolved.yaml").read_text(encoding="utf-8")
    seed_match = re.search(r"^\s*simulator_seed:\s*(\d+)\s*$", config_text, re.MULTILINE)
    if seed_match is None:
        raise ValueError("resolved config lacks simulator_seed")
    seed = int(seed_match.group(1))
    if counters["rtl_simulation"]["simulator_seed"] != seed:
        raise ValueError("resolved config/counter seed mismatch")
    if manifest.get("simulator_seed") != seed:
        raise ValueError("resolved config/manifest seed mismatch")

    environment = json.loads(
        (run_dir / "environment.json").read_text(encoding="utf-8")
    )
    sbt_build = environment.get("tools", {}).get("sbt_build", {})
    stdout = (run_dir / "stdout.log").read_text(encoding="utf-8")
    sbt_match = re.search(r"welcome to sbt ([0-9][^\s]*)", stdout)
    if sbt_match is None or sbt_build.get("version") != sbt_match.group(1):
        raise ValueError("actual sbt build version is not recorded correctly")

    provenance = json.loads(
        (run_dir / "waveform_provenance.json").read_text(encoding="utf-8")
    )
    waveform = run_dir / provenance.get("waveform", "")
    if provenance.get("waveform_sha256") != sha256(waveform):
        raise ValueError("waveform provenance hash mismatch")
    if provenance.get("simulator_seed") != seed:
        raise ValueError("waveform provenance seed mismatch")
    if provenance.get("resolved_config_sha256") != sha256(
        run_dir / "config.resolved.yaml"
    ):
        raise ValueError("waveform resolved-config hash mismatch")
    if provenance.get("timescale_ps") != 1 or provenance.get("clock_period_ps") != 10:
        raise ValueError("waveform timebase metadata mismatch")
    waveform_text = waveform.read_text(encoding="utf-8", errors="replace")
    if "$timescale 1ps $end" not in waveform_text:
        raise ValueError("waveform timescale is not 1ps")
    for signal in provenance.get("required_signals", []):
        if signal not in waveform_text:
            raise ValueError(f"waveform lacks required signal: {signal}")

    claim_audit = json.loads(
        (run_dir / "claim_audit.json").read_text(encoding="utf-8")
    )
    allowed_labels = {
        "physical_measured",
        "rtl_simulated",
        "dram_simulated",
        "modeled",
        "proposed",
    }
    labels = {claim.get("label") for claim in claim_audit.get("claims", [])}
    if not labels or not labels <= allowed_labels:
        raise ValueError(f"claim label taxonomy mismatch: {sorted(labels)}")
    if any(claim.get("id") == "G00-C05" for claim in claim_audit["claims"]):
        raise ValueError("provenance check must not be represented as G00-C05")

    integrity = json.loads(
        (run_dir / "legacy_integrity.json").read_text(encoding="utf-8")
    )
    for label in ("hdl", "data"):
        entry = integrity[label]
        if not entry.get("equal"):
            raise ValueError(f"legacy {label} integrity is false")
        if entry["before_manifest_sha256"] != entry["after_manifest_sha256"]:
            raise ValueError(f"legacy {label} before/after digest mismatch")
    if (
        integrity["hdl"]["before_manifest_sha256"]
        != json.loads(
            (run_dir / "legacy_hdl_manifest.json").read_text(encoding="utf-8")
        )["manifest_sha256"]
        or integrity["data"]["before_manifest_sha256"]
        != json.loads(
            (run_dir / "legacy_data_manifest.json").read_text(encoding="utf-8")
        )["manifest_sha256"]
    ):
        raise ValueError("legacy integrity/manifests are inconsistent")
    return {
        "goal": "G00",
        "run_id": run_id,
        "status": "valid",
        "required_files": len(REQUIRED_RUN_FILES),
        "checksums": len(
            (run_dir / "checksums.sha256")
            .read_text(encoding="utf-8")
            .splitlines()
        ),
    }


def doctor() -> dict[str, Any]:
    project, hdl, data = resolve_roots()
    payload = environment_payload()
    payload["paths"] = {
        "PROJECT_ROOT": str(project),
        "LEGACY_HDL_ROOT": str(hdl),
        "LEGACY_DATA_ROOT": str(data),
    }
    payload["g00_inputs"] = {
        "source": (hdl / SOURCE_FILE).is_file(),
        "test": (hdl / TEST_FILE).is_file(),
        "board_csv": (data / BOARD_CSV).is_file(),
    }
    return payload


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m varp.g00")
    subcommands = parser.add_subparsers(dest="command", required=True)
    subcommands.add_parser("doctor")
    run = subcommands.add_parser("run")
    run.add_argument("--run-id", default="g00-baseline")
    run.add_argument("--seed", type=int, default=1)
    validate = subcommands.add_parser("validate")
    validate.add_argument("--run-id", default="g00-baseline")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "doctor":
            print(json.dumps(doctor(), indent=2, sort_keys=True))
        elif args.command == "run":
            print(generate_evidence(args.run_id, seed=args.seed))
        else:
            print(json.dumps(validate_evidence(args.run_id), indent=2, sort_keys=True))
        return 0
    except (OSError, RuntimeError, subprocess.SubprocessError, ValueError) as error:
        print(f"G00 FAILED: {error}", file=os.sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
