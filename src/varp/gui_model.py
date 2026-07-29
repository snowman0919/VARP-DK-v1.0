"""Qt-free state and input boundary for the G09 desktop workbench."""

from __future__ import annotations

from copy import deepcopy
import csv
from dataclasses import dataclass
import io
from pathlib import Path
import shutil
from typing import Any

from varp.workbench import Workbench
from varp.workbench_support import project_relative_path, strict_json_bytes


ROOT = Path(__file__).resolve().parents[2]
REFERENCE_CONFIG = Path("configs/examples/g08_reference.json")
WAVEFORM_SUFFIXES = {".vcd", ".fst", ".ghw"}


@dataclass(frozen=True)
class ComparisonView:
    baseline: str
    columns: tuple[str, ...]
    rows: tuple[tuple[Any, ...], ...]
    deltas: tuple[tuple[Any, ...], ...]


@dataclass(frozen=True)
class EvidenceDestination:
    path: Path
    relative: str


class GuiError(ValueError):
    """Closed non-scientific GUI input or tool failure."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message

    def envelope(self) -> dict[str, Any]:
        return {
            "schema_version": "varp.gui.error.v1",
            "status": "error",
            "error_code": self.code,
            "message": self.message,
        }


def reference_config(root: Path = ROOT) -> dict[str, Any]:
    value = strict_json_bytes((root / REFERENCE_CONFIG).read_bytes())
    if not isinstance(value, dict):
        raise GuiError("GUI_CONFIG_INVALID", "reference config is not an object")
    return value


def preset_candidate(
    config: dict[str, Any], structure: str
) -> dict[str, Any]:
    candidate = deepcopy(config)
    if structure == "A":
        candidate["architecture"].update(
            structure="A", double_buffer_depth=0
        )
        candidate["memory"]["channels"] = 1
        candidate["links"]["count"] = 0
        candidate["clocks"]["memory_fpga"]["active"] = False
        candidate["clocks"]["link"]["active"] = False
        candidate["policies"]["prefetch"]["name"] = "none"
    elif structure == "D":
        candidate["architecture"].update(
            structure="D", double_buffer_depth=0
        )
        candidate["memory"]["channels"] = 4
        candidate["links"]["count"] = 2
        candidate["clocks"]["memory_fpga"]["active"] = True
        candidate["clocks"]["link"]["active"] = True
        candidate["policies"]["prefetch"]["name"] = "none"
    else:
        raise GuiError("GUI_PRESET_INVALID", "unknown architecture preset")
    return candidate


def structure_preset(
    config: dict[str, Any],
    structure: str,
    *,
    root: Path = ROOT,
) -> tuple[dict[str, Any], dict[str, Any]]:
    candidate = preset_candidate(config, structure)
    inspected = Workbench(root).inspect(candidate)
    return candidate, inspected


def load_metrics(run: Path | str, *, root: Path = ROOT) -> dict[str, Any]:
    workbench = Workbench(root)
    workbench.validate(run)
    run_path = workbench._resolve_run(run)
    payload = (run_path / "metrics.csv").read_text(encoding="utf-8")
    reader = csv.DictReader(io.StringIO(payload), lineterminator="\n")
    expected = ["metric_name", "value", "unit", "evidence_type"]
    if reader.fieldnames != expected:
        raise GuiError("GUI_METRICS_INVALID", "metrics header mismatch")
    rows = list(reader)
    if len(rows) != 4:
        raise GuiError("GUI_METRICS_INVALID", "metrics row count mismatch")
    counters = strict_json_bytes((run_path / "counters.json").read_bytes())
    if counters.get("schema_version") != "varp.workbench.counters.v1":
        raise GuiError("GUI_METRICS_INVALID", "counters schema mismatch")
    return {"metrics": rows, "counters": counters}


def load_report(run: Path | str, *, root: Path = ROOT) -> str:
    workbench = Workbench(root)
    workbench.validate(run)
    run_path = workbench._resolve_run(run)
    return (run_path / "report.md").read_text(encoding="utf-8")


def comparison_view(result: dict[str, Any]) -> ComparisonView:
    columns = tuple(result["columns"])
    return ComparisonView(
        baseline=result["run_ids"][0],
        columns=columns,
        rows=tuple(
            tuple(row[column] for column in columns)
            for row in result["rows"]
        ),
        deltas=tuple(
            tuple(
                (
                    f"delta:{row['run_id']}"
                    if column == "run_id"
                    else row.get(column, "")
                )
                for column in columns
            )
            for row in result["deltas"]
        ),
    )


def evidence_destination(
    value: Path | str, *, root: Path = ROOT
) -> EvidenceDestination:
    # Keep traversal and symlink checks in the Qt-free model, but leave the
    # authoritative absent-destination check to Workbench.evidence so the GUI
    # receives its exact closed error envelope on a repeated export.
    path, relative = project_relative_path(root, value)
    return EvidenceDestination(path=path, relative=relative)


def waveform_record(
    waveform: Path | str,
    *,
    root: Path = ROOT,
    dry_run: bool = True,
) -> dict[str, Any]:
    path, relative = project_relative_path(
        root, waveform, must_exist=True, regular=True
    )
    if path.is_symlink() or path.suffix.lower() not in WAVEFORM_SUFFIXES:
        raise GuiError("GUI_WAVEFORM_INVALID", "invalid waveform target")
    record = {"program": "gtkwave", "arguments": [relative]}
    if not dry_run and shutil.which("gtkwave") is None:
        raise GuiError(
            "GUI_TOOL_MISSING", "gtkwave executable is unavailable"
        )
    return record
