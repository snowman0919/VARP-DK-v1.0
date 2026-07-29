"""Clean-commit evidence producer and validator for the G09 GUI."""

from __future__ import annotations

import argparse
import csv
import importlib.util
import io
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
from typing import Any

from PySide6 import QtCore, QtGui, QtWidgets
import PySide6

from varp.g08 import (
    _all_regular_files,
    _compare_trees,
    _run_regression,
    _verify_recursive_checksums,
    _write_recursive_checksums,
)
from varp.gui import FONT, FONT_SHA256, TABS, create_application
from varp.gui_smoke import EXPORT, RUN_D, run as run_smoke
from varp.workbench import Workbench
from varp.workbench_support import (
    G08_CONTRACT_SHA256,
    G08_CONTRACT_VERSION,
    G09_CONTRACT_SHA256,
    G09_CONTRACT_VERSION,
    REQUEST_CONTRACT_SHA256,
    REQUEST_CONTRACT_VERSION,
    canonical_json,
    g09_source_inputs,
    producer_commit,
    project_relative_path,
    require_clean_source,
    sha256_bytes,
    sha256_file,
    strict_json_bytes,
    write_atomic,
    write_canonical,
)


ROOT = Path(__file__).resolve().parents[2]
EVIDENCE_RELATIVE = Path("results/runs/g09-gui-workbench")
TOP_FILES = {
    "checksums.sha256",
    "claim_audit.md",
    "clean_source_manifest.json",
    "environment.json",
    "gui_smoke.json",
    "report.md",
    "screenshot.png",
    "service_events.jsonl",
}
TOP_DIRECTORIES = {"workbench_export", "workbench_run"}


def _report(smoke: dict[str, Any], environment: dict[str, Any]) -> str:
    return f"""# G09 GUI Research Workbench Evidence

## Outcome

The real PySide6 offscreen smoke passed all ten tabs, valid Structure A and
Structure D runs, active Stop cancellation, recorded metric presentation,
comparison, waveform dry-run, and atomic evidence export.

## Verification

- Producer commit: `{producer_commit(ROOT)}`
- Core-only regression: {environment["core_tests"]} tests
- GUI regression: {environment["gui_tests"]} tests
- Runs: `{smoke["runs"]["a"]["run_id"]}`, `{smoke["runs"]["d"]["run_id"]}`
- Active Stop: `{smoke["stop"]["error"]["error_code"]}`
- Comparison baseline: `{smoke["comparison"]["run_ids"][0]}`
- Tabs: {", ".join(smoke["tabs"])}
- Metrics: {", ".join(row["metric_name"] for row in smoke["metrics"])}
- Waveform dry-run: `{json.dumps(smoke["waveform"], sort_keys=True)}`
- Export manifest SHA-256: `{smoke["evidence"]["export_manifest_sha256"]}`
- Screenshot SHA-256: `{smoke["screenshot"]["sha256"]}`

## Claim boundary

The screenshot and GUI state establish presentation and control wiring only.
They do not establish RTL execution, DRAM timing, bandwidth, latency,
energy, physical-memory behavior, model quality, or an architecture winner.
"""


def produce(output: Path, commit: str, core_tests: int) -> Path:
    if require_clean_source(ROOT) != commit:
        raise ValueError("G09 producer commit mismatch")
    output_path, _ = project_relative_path(ROOT, output, absent=True)
    smoke_dir = ROOT / "build/g09-smoke"
    if smoke_dir.exists():
        shutil.rmtree(smoke_dir)
    smoke, events = run_smoke(smoke_dir.relative_to(ROOT), root=ROOT)
    gui_tests = _run_regression(ROOT, ROOT / ".venv/bin/python")
    app = create_application([])
    environment = {
        "schema_version": "varp.g09.environment.v1",
        "python": platform.python_version(),
        "pyside6": PySide6.__version__,
        "qt": QtCore.__version__,
        "qpa_platform": QtGui.QGuiApplication.platformName(),
        "style": "Fusion",
        "locale": "C",
        "font_family": app.font().family(),
        "font_point_size": app.font().pointSize(),
        "font_sha256": sha256_file(FONT),
        "device_pixel_ratio": int(app.primaryScreen().devicePixelRatio()),
        "core_tests": core_tests,
        "gui_tests": gui_tests,
    }
    expected_environment = {
        "python": "3.11.9",
        "pyside6": "6.11.1",
        "qt": "6.11.1",
        "qpa_platform": "offscreen",
        "style": "Fusion",
        "locale": "C",
        "font_family": "DejaVu Sans",
        "font_point_size": 15,
        "font_sha256": FONT_SHA256,
        "device_pixel_ratio": 1,
    }
    if {
        key: environment[key] for key in expected_environment
    } != expected_environment:
        raise ValueError("G09 environment mismatch")
    output_path.mkdir(parents=True)
    write_canonical(
        output_path / "clean_source_manifest.json",
        {
            "schema_version": "varp.g09.source.v1",
            "producer_commit": commit,
            "g09_contract_version": G09_CONTRACT_VERSION,
            "g09_contract_sha256": G09_CONTRACT_SHA256,
            "g08_contract_version": G08_CONTRACT_VERSION,
            "g08_contract_sha256": G08_CONTRACT_SHA256,
            "request_contract_version": REQUEST_CONTRACT_VERSION,
            "request_contract_sha256": REQUEST_CONTRACT_SHA256,
            "inputs": g09_source_inputs(ROOT, commit),
        },
    )
    write_canonical(output_path / "environment.json", environment)
    smoke["screenshot"]["path"] = "screenshot.png"
    write_canonical(output_path / "gui_smoke.json", smoke)
    write_atomic(
        output_path / "service_events.jsonl",
        b"".join(
            canonical_json(
                {
                    "schema_version": "varp.g09.service-event.v1",
                    **row,
                }
            )
            for row in events
        ),
    )
    shutil.copyfile(smoke_dir / "screenshot.png", output_path / "screenshot.png")
    shutil.copyfile(
        ROOT / "docs/claim_audits/G09.md", output_path / "claim_audit.md"
    )
    write_atomic(
        output_path / "report.md",
        _report(smoke, environment).encode("utf-8"),
    )
    shutil.copytree(
        ROOT / "results/workbench/runs" / RUN_D,
        output_path / "workbench_run",
    )
    shutil.copytree(ROOT / EXPORT, output_path / "workbench_export")
    _write_recursive_checksums(output_path)
    return output_path


def _jsonl(path: Path) -> list[dict[str, Any]]:
    return [
        strict_json_bytes(line + b"\n")
        for line in path.read_bytes().splitlines()
    ]


def _closed(value: dict[str, Any], fields: set[str], label: str) -> None:
    if not isinstance(value, dict) or set(value) != fields:
        raise ValueError(f"G09 {label} closure mismatch")


def verify(bundle: Path, core_tests: int) -> dict[str, Any]:
    bundle_path, _ = project_relative_path(ROOT, bundle, must_exist=True)
    expected_top = TOP_FILES | TOP_DIRECTORIES
    if {path.name for path in bundle_path.iterdir()} != expected_top:
        raise ValueError("G09 top inventory mismatch")
    checksums = _verify_recursive_checksums(bundle_path)
    source = strict_json_bytes(
        (bundle_path / "clean_source_manifest.json").read_bytes()
    )
    commit = source["producer_commit"]
    if source != {
        "schema_version": "varp.g09.source.v1",
        "producer_commit": commit,
        "g09_contract_version": G09_CONTRACT_VERSION,
        "g09_contract_sha256": G09_CONTRACT_SHA256,
        "g08_contract_version": G08_CONTRACT_VERSION,
        "g08_contract_sha256": G08_CONTRACT_SHA256,
        "request_contract_version": REQUEST_CONTRACT_VERSION,
        "request_contract_sha256": REQUEST_CONTRACT_SHA256,
        "inputs": g09_source_inputs(ROOT, commit),
    }:
        raise ValueError("G09 source manifest mismatch")
    smoke = strict_json_bytes((bundle_path / "gui_smoke.json").read_bytes())
    smoke_fields = {
        "schema_version",
        "status",
        "tabs",
        "scale_percent",
        "minimum_size",
        "presets",
        "runs",
        "stop",
        "metrics",
        "comparison",
        "waveform",
        "evidence",
        "error",
        "screenshot",
    }
    if (
        set(smoke) != smoke_fields
        or smoke["schema_version"] != "varp.g09.gui-smoke.v1"
        or smoke["status"] != "pass"
        or smoke["tabs"] != list(TABS)
        or smoke["scale_percent"] != 150
        or smoke["minimum_size"] != [1280, 800]
        or smoke["runs"]["d"]["run_id"] != RUN_D
        or smoke["comparison"]["run_ids"]
        != ["g09-structure-a", "g09-structure-d"]
        or smoke["stop"]["error"]["error_code"] != "RUN_CANCELED"
        or smoke["error"]["error_code"]
        != "EVIDENCE_DESTINATION_EXISTS"
    ):
        raise ValueError("G09 smoke closure mismatch")
    _closed(smoke["presets"], {"a", "d"}, "preset container")
    for key, expected in (
        ("a", {"structure": "A", "channels": 1, "links": 0}),
        ("d", {"structure": "D", "channels": 4, "links": 2}),
    ):
        if smoke["presets"][key] != expected:
            raise ValueError("G09 preset semantics mismatch")
    _closed(smoke["runs"], {"a", "d"}, "run container")
    run_fields = {
        "schema_version",
        "command",
        "status",
        "run_id",
        "root",
        "manifest_sha256",
        "idempotent",
    }
    for key, run_id in (("a", "g09-structure-a"), ("d", RUN_D)):
        _closed(smoke["runs"][key], run_fields, "run result")
        if (
            smoke["runs"][key]["schema_version"]
            != "varp.workbench.run-result.v1"
            or smoke["runs"][key]["command"] != "run"
            or smoke["runs"][key]["status"] != "success"
            or smoke["runs"][key]["run_id"] != run_id
            or smoke["runs"][key]["idempotent"] is not False
        ):
            raise ValueError("G09 run result semantics mismatch")
    error_fields = {
        "schema_version",
        "status",
        "command",
        "stage",
        "error_code",
        "message",
        "log",
        "rerun",
        "exit_code",
    }
    _closed(
        smoke["stop"],
        {"run_id", "button_clicked", "token_transition", "error"},
        "stop",
    )
    _closed(smoke["stop"]["error"], error_fields, "stop error")
    if (
        smoke["stop"]["run_id"] != "g09-stop-active"
        or smoke["stop"]["button_clicked"] is not True
        or smoke["stop"]["token_transition"] != [False, True]
        or smoke["stop"]["error"]["error_code"] != "RUN_CANCELED"
        or smoke["stop"]["error"]["exit_code"] != 4
    ):
        raise ValueError("G09 stop semantics mismatch")
    if len(smoke["metrics"]) != 4 or any(
        set(row) != {"metric_name", "value", "unit", "evidence_type"}
        for row in smoke["metrics"]
    ):
        raise ValueError("G09 metric closure mismatch")
    _closed(
        smoke["comparison"],
        {
            "schema_version",
            "command",
            "status",
            "run_ids",
            "columns",
            "rows",
            "deltas",
        },
        "comparison",
    )
    if smoke["waveform"] != {
        "program": "gtkwave",
        "arguments": ["results/runs/g04-memory-fpga/waveform.vcd"],
    }:
        raise ValueError("G09 waveform record mismatch")
    _closed(
        smoke["evidence"],
        {
            "schema_version",
            "command",
            "status",
            "run_id",
            "output",
            "export_manifest_sha256",
            "checksum_entries",
            "exported",
        },
        "evidence",
    )
    _closed(smoke["error"], error_fields, "evidence error")
    _closed(
        smoke["screenshot"],
        {"path", "width", "height", "sha256"},
        "screenshot",
    )
    if smoke["screenshot"]["path"] != "screenshot.png" or (
        smoke["screenshot"]["width"],
        smoke["screenshot"]["height"],
    ) != (1600, 1000):
        raise ValueError("G09 screenshot record mismatch")
    events = _jsonl(bundle_path / "service_events.jsonl")
    if not events or any(
        set(row) != {"schema_version", "run_id", "event"}
        or row["schema_version"] != "varp.g09.service-event.v1"
        for row in events
    ):
        raise ValueError("G09 service event closure mismatch")
    grouped: dict[str, list[dict[str, Any]]] = {}
    event_fields = {
        "schema_version",
        "operation_id",
        "index",
        "command",
        "stage",
        "status",
        "message",
    }
    for row in events:
        run_id = row["run_id"]
        event = row["event"]
        if (
            run_id not in {
                "g09-structure-a",
                "g09-structure-d",
                "g09-stop-active",
            }
            or not isinstance(event, dict)
            or set(event) != event_fields
            or event["schema_version"] != "varp.workbench.event.v1"
            or event["operation_id"] != f"run:{run_id}"
            or event["command"] != "run"
        ):
            raise ValueError("G09 service event semantics mismatch")
        grouped.setdefault(run_id, []).append(event)
    stages = [
        "source",
        "config",
        "plugins",
        "trace",
        "direct",
        "replay",
        "artifacts",
    ]
    for run_id in ("g09-structure-a", "g09-structure-d"):
        observed = grouped.get(run_id, [])
        expected = []
        for stage in stages:
            expected.extend(
                [
                    (stage, "start", f"start {stage}"),
                    (stage, "pass", f"pass {stage}"),
                ]
            )
        if len(observed) != 14 or [
            (
                event["index"],
                event["stage"],
                event["status"],
                event["message"],
            )
            for event in observed
        ] != [
            (index, stage, status, message)
            for index, (stage, status, message) in enumerate(expected)
        ]:
            raise ValueError("G09 successful event sequence mismatch")
    canceled = grouped.get("g09-stop-active", [])
    expected_canceled = [
        ("source", "start", "start source"),
        ("source", "pass", "pass source"),
        ("config", "start", "start config"),
        ("config", "pass", "pass config"),
        ("plugins", "start", "start plugins"),
        ("plugins", "pass", "pass plugins"),
        ("trace", "start", "start trace"),
        ("trace", "fail", "fail trace: RUN_CANCELED"),
    ]
    if [
        (
            event["index"],
            event["stage"],
            event["status"],
            event["message"],
        )
        for event in canceled
    ] != [
        (index, stage, status, message)
        for index, (stage, status, message) in enumerate(expected_canceled)
    ]:
        raise ValueError("G09 canceled event sequence mismatch")
    workbench = Workbench(ROOT)
    run_manifest = workbench._validate_run(bundle_path / "workbench_run")
    export_manifest = workbench._validate_export(
        bundle_path / "workbench_export"
    )
    if run_manifest["run_id"] != RUN_D or export_manifest["run_id"] != RUN_D:
        raise ValueError("G09 copied artifact identity mismatch")
    run_root = bundle_path / "workbench_run"
    metric_rows = list(
        csv.DictReader(
            io.StringIO(
                (run_root / "metrics.csv").read_text(encoding="utf-8")
            )
        )
    )
    if metric_rows != smoke["metrics"]:
        raise ValueError("G09 plotted metrics differ from copied run")
    config = strict_json_bytes(
        (run_root / "config.resolved.json").read_bytes()
    )
    numeric_metrics = {
        row["metric_name"]: int(row["value"]) for row in metric_rows
    }
    expected_d_row = {
        "run_id": RUN_D,
        "config_sha256": run_manifest["config_sha256"],
        "workload": config["workload"]["name"],
        "plugin_sha256": sha256_bytes(
            canonical_json(run_manifest["plugins"])
        ),
        "result_sha256": sha256_file(run_root / "result.i32le.bin"),
        **numeric_metrics,
    }
    comparison_rows = smoke["comparison"]["rows"]
    if (
        len(comparison_rows) != 2
        or comparison_rows[1] != expected_d_row
    ):
        raise ValueError("G09 comparison copied-run binding mismatch")
    metric_names = [
        "request_count",
        "trace_bytes",
        "result_count",
        "result_bytes",
    ]
    baseline = comparison_rows[0]
    expected_deltas = [
        {
            "run_id": row["run_id"],
            **{
                name: row[name] - baseline[name]
                for name in metric_names
            },
        }
        for row in comparison_rows
    ]
    if smoke["comparison"]["deltas"] != expected_deltas:
        raise ValueError("G09 comparison delta mismatch")
    if (
        smoke["evidence"]["output"] != EXPORT.as_posix()
        or smoke["evidence"]["run_id"] != RUN_D
        or smoke["evidence"]["export_manifest_sha256"]
        != sha256_file(bundle_path / "workbench_export/export.json")
        or smoke["evidence"]["checksum_entries"]
        != len(
            (
                bundle_path / "workbench_export/checksums.sha256"
            ).read_bytes().splitlines()
        )
    ):
        raise ValueError("G09 evidence export binding mismatch")
    expected_evidence_error = {
        "schema_version": "varp.workbench.error.v1",
        "status": "error",
        "command": "evidence",
        "stage": "evidence",
        "error_code": "EVIDENCE_DESTINATION_EXISTS",
        "message": "evidence destination already exists",
        "log": None,
        "rerun": [
            "python",
            "-m",
            "varp.cli",
            "evidence",
            RUN_D,
            "--output",
            EXPORT.as_posix(),
        ],
        "exit_code": 6,
    }
    expected_stop_error = {
        "schema_version": "varp.workbench.error.v1",
        "status": "error",
        "command": "run",
        "stage": "trace",
        "error_code": "RUN_CANCELED",
        "message": "run canceled",
        "log": (
            "results/workbench/failures/"
            "g09-stop-active/00000000"
        ),
        "rerun": [
            "python",
            "-m",
            "varp.cli",
            "run",
            "CONFIG",
            "--run-id",
            "g09-stop-active",
        ],
        "exit_code": 4,
    }
    if (
        smoke["error"] != expected_evidence_error
        or smoke["stop"]["error"] != expected_stop_error
    ):
        raise ValueError("G09 exact error envelope mismatch")
    if sha256_file(bundle_path / "screenshot.png") != smoke["screenshot"]["sha256"]:
        raise ValueError("G09 screenshot digest mismatch")
    if not (bundle_path / "screenshot.png").read_bytes().startswith(
        b"\x89PNG\r\n\x1a\n"
    ):
        raise ValueError("G09 screenshot signature mismatch")
    image = QtGui.QImage(str(bundle_path / "screenshot.png"))
    if image.size() != QtCore.QSize(1600, 1000):
        raise ValueError("G09 screenshot size mismatch")
    environment = strict_json_bytes(
        (bundle_path / "environment.json").read_bytes()
    )
    environment_fields = {
        "schema_version",
        "python",
        "pyside6",
        "qt",
        "qpa_platform",
        "style",
        "locale",
        "font_family",
        "font_point_size",
        "font_sha256",
        "device_pixel_ratio",
        "core_tests",
        "gui_tests",
    }
    if (
        set(environment) != environment_fields
        or environment["schema_version"] != "varp.g09.environment.v1"
        or environment["core_tests"] != core_tests
        or {
            key: environment[key]
            for key in (
                "python",
                "pyside6",
                "qt",
                "qpa_platform",
                "style",
                "locale",
                "font_family",
                "font_point_size",
                "font_sha256",
                "device_pixel_ratio",
            )
        }
        != {
            "python": "3.11.9",
            "pyside6": "6.11.1",
            "qt": "6.11.1",
            "qpa_platform": "offscreen",
            "style": "Fusion",
            "locale": "C",
            "font_family": "DejaVu Sans",
            "font_point_size": 15,
            "font_sha256": FONT_SHA256,
            "device_pixel_ratio": 1,
        }
    ):
        raise ValueError("G09 core test count mismatch")
    if (bundle_path / "report.md").read_text(encoding="utf-8") != _report(
        smoke, environment
    ):
        raise ValueError("G09 report mismatch")
    if (bundle_path / "claim_audit.md").read_bytes() != (
        ROOT / "docs/claim_audits/G09.md"
    ).read_bytes():
        raise ValueError("G09 claim audit mismatch")
    rebuilt = ROOT / "build/g09-rebuilt/bundle"
    rebuilt.parent.mkdir(parents=True, exist_ok=True)
    produce(rebuilt.relative_to(ROOT), commit, core_tests)
    _compare_trees(bundle_path, rebuilt)
    return {
        "goal": "G09",
        "status": "valid",
        "producer_commit": commit,
        "checksums": checksums,
        "core_tests": core_tests,
        "gui_tests": environment["gui_tests"],
        "service_events": len(events),
        "byte_identical_reproduction": True,
    }


def _bootstrap(source: Path) -> tuple[Path, int]:
    subprocess.run([sys.executable, "scripts/bootstrap.py"], cwd=source, check=True)
    python = source / ".venv/bin/python"
    probe = subprocess.run(
        [str(python), "-c", "import importlib.util; assert importlib.util.find_spec('PySide6') is None"],
        cwd=source,
        check=False,
    )
    if probe.returncode:
        raise ValueError("G09 core environment unexpectedly has PySide6")
    subprocess.run(
        [
            str(python),
            "-c",
            (
                "import varp, varp.cli, varp.workbench, varp.gui_model; "
                "print('G09_CORE_IMPORT PASS')"
            ),
        ],
        cwd=source,
        env={**os.environ, "PYTHONPATH": str(source / "src")},
        check=True,
    )
    tests = _run_regression(source, python)
    subprocess.run([str(python), "scripts/bootstrap_gui.py"], cwd=source, check=True)
    doctor = subprocess.run(
        [str(python), "-m", "varp.doctor", "--gui"],
        cwd=source,
        env={
            **os.environ,
            "PYTHONPATH": str(source / "src"),
            "QT_QPA_PLATFORM": "offscreen",
        },
        text=True,
        capture_output=True,
        check=True,
    )
    gui = json.loads(doctor.stdout)["gui"]
    if (
        gui["status"] != "ready"
        or gui["PySide6_version"] != "6.11.1"
        or gui["Qt_version"] != "6.11.1"
        or gui["platform_plugin"] != "offscreen"
    ):
        raise ValueError("G09 GUI doctor mismatch")
    return python, tests


def _worktree(commit: str, room: Path) -> Path:
    source = room / "source"
    if room.exists():
        shutil.rmtree(room)
    room.mkdir(parents=True)
    subprocess.run(
        ["git", "worktree", "add", "--detach", str(source), commit],
        cwd=ROOT,
        check=True,
    )
    return source


def _remove(source: Path) -> None:
    subprocess.run(
        ["git", "worktree", "remove", "--force", "--force", str(source)],
        cwd=ROOT,
        check=False,
    )
    if source.parent.exists():
        shutil.rmtree(source.parent)
    subprocess.run(["git", "worktree", "prune"], cwd=ROOT, check=True)


def generate() -> Path:
    commit = require_clean_source(ROOT)
    source = _worktree(commit, ROOT / "build/g09-producer-room")
    try:
        python, core_tests = _bootstrap(source)
        produced = Path("build/g09-produced/bundle")
        env = {
            **os.environ,
            "PYTHONPATH": str(source / "src"),
            "QT_QPA_PLATFORM": "offscreen",
            "QT_STYLE_OVERRIDE": "Fusion",
            "QT_SCALE_FACTOR": "1",
            "QT_FONT_DPI": "96",
            "LC_ALL": "C",
        }
        subprocess.run(
            [
                str(python),
                "-m",
                "varp.g09",
                "produce",
                "--output",
                str(produced),
                "--producer-commit",
                commit,
                "--core-tests",
                str(core_tests),
            ],
            cwd=source,
            env=env,
            check=True,
        )
        target = ROOT / EVIDENCE_RELATIVE
        if target.exists():
            raise ValueError("G09 evidence destination already exists")
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(source / produced, target)
    finally:
        _remove(source)
    return ROOT / EVIDENCE_RELATIVE


def validate(bundle: Path = EVIDENCE_RELATIVE) -> dict[str, Any]:
    bundle_path, _ = project_relative_path(ROOT, bundle, must_exist=True)
    source_manifest = strict_json_bytes(
        (bundle_path / "clean_source_manifest.json").read_bytes()
    )
    commit = source_manifest["producer_commit"]
    if re.fullmatch(r"[0-9a-f]{40}", commit) is None:
        raise ValueError("G09 producer commit malformed")
    source = _worktree(commit, ROOT / "build/g09-validator-room")
    try:
        python, core_tests = _bootstrap(source)
        copied = source / "build/g09-input/bundle"
        copied.parent.mkdir(parents=True)
        shutil.copytree(bundle_path, copied)
        env = {
            **os.environ,
            "PYTHONPATH": str(source / "src"),
            "QT_QPA_PLATFORM": "offscreen",
            "QT_STYLE_OVERRIDE": "Fusion",
            "QT_SCALE_FACTOR": "1",
            "QT_FONT_DPI": "96",
            "LC_ALL": "C",
        }
        process = subprocess.run(
            [
                str(python),
                "-m",
                "varp.g09",
                "verify",
                "--bundle",
                "build/g09-input/bundle",
                "--core-tests",
                str(core_tests),
            ],
            cwd=source,
            env=env,
            text=True,
            capture_output=True,
            check=False,
        )
        if process.returncode:
            raise ValueError("detached G09 validation failed: " + process.stderr)
        return strict_json_bytes(process.stdout.encode())
    finally:
        _remove(source)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("run")
    validate_parser = commands.add_parser("validate")
    validate_parser.add_argument("--bundle", type=Path, default=EVIDENCE_RELATIVE)
    for name in ("produce", "verify"):
        child = commands.add_parser(name)
        if name == "produce":
            child.add_argument("--output", type=Path, required=True)
            child.add_argument("--producer-commit", required=True)
        else:
            child.add_argument("--bundle", type=Path, required=True)
        child.add_argument("--core-tests", type=int, required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "run":
            print(generate())
        elif args.command == "validate":
            print(json.dumps(validate(args.bundle), indent=2, sort_keys=True))
        elif args.command == "produce":
            print(produce(args.output, args.producer_commit, args.core_tests))
        else:
            print(json.dumps(verify(args.bundle, args.core_tests), sort_keys=True))
        return 0
    except (OSError, RuntimeError, ValueError) as error:
        print(f"G09 FAILED: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
