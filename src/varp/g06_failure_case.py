"""Run and independently check one expected G06 terminal failure."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Any

from varp.g06_case import _exclusive_lock, shared_lock_path


def _reject_constant(value: str) -> None:
    raise ValueError(f"non-finite JSON constant: {value}")


def _finite(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, dict):
        return all(_finite(item) for item in value.values())
    if isinstance(value, list):
        return all(_finite(item) for item in value)
    if isinstance(value, str):
        return True
    return (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and math.isfinite(value)
    )


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _run_failure_unlocked(
    *,
    executable: Path,
    config: Path,
    case_dir: Path,
    expected_event: str,
    max_time_fs: int,
    deadlock_fs: int,
) -> dict[str, Any]:
    if expected_event not in {"timeout", "deadlock"}:
        raise ValueError("expected failure must be timeout or deadlock")
    if case_dir.exists():
        shutil.rmtree(case_dir)
    dram = case_dir / "dram"
    dram.mkdir(parents=True)
    raw = case_dir / "raw_events.csv"
    summary_path = case_dir / "summary.json"
    command = [
        str(executable),
        "--config",
        str(config),
        "--output-dir",
        str(dram),
        "--raw-events",
        str(raw),
        "--summary",
        str(summary_path),
        "--requests",
        "16",
        "--max-time-fs",
        str(max_time_fs),
        "--deadlock-fs",
        str(deadlock_fs),
    ]
    completed = subprocess.run(
        command,
        check=False,
        capture_output=True,
        text=True,
    )
    if completed.returncode == 0:
        raise ValueError("expected-failure simulation returned success")
    summary = json.loads(
        summary_path.read_text(encoding="utf-8"),
        parse_constant=_reject_constant,
    )
    if (
        summary.get("contract_version") != "2.0.0"
        or summary.get("status") != "failed"
        or summary.get("failure_event") != expected_event
        or not _finite(summary)
    ):
        raise ValueError("preserved failure summary is invalid")
    with raw.open(newline="", encoding="utf-8") as stream:
        rows = list(csv.DictReader(stream))
    terminal_rows = [
        row
        for row in rows
        if row.get("event_type") in {"timeout", "deadlock"}
    ]
    if (
        not rows
        or len(terminal_rows) != 1
        or rows[-1].get("event_type") != expected_event
        or not rows[-1].get("reason")
    ):
        raise ValueError("raw ledger lacks the terminal failure row")
    stats_path = dram / "dramsim3.json"
    stats = json.loads(
        stats_path.read_text(encoding="utf-8"),
        parse_constant=_reject_constant,
    )
    if not isinstance(stats, dict) or set(stats) != {"0"} or not _finite(stats):
        raise ValueError("preserved DRAM final JSON is invalid")
    result = {
        "expected_event": expected_event,
        "returncode": completed.returncode,
        "raw_rows": len(rows),
        "summary_event": summary["failure_event"],
        "dramsim_channels": sorted(stats),
    }
    print("G06_FAILURE_GATE " + json.dumps(result, sort_keys=True))
    return result


def run_failure(
    *,
    executable: Path,
    config: Path,
    case_dir: Path,
    dramsim_root: Path,
    expected_event: str,
    max_time_fs: int,
    deadlock_fs: int,
) -> dict[str, Any]:
    with _exclusive_lock(shared_lock_path(dramsim_root)):
        result = _run_failure_unlocked(
            executable=executable,
            config=config,
            case_dir=case_dir,
            expected_event=expected_event,
            max_time_fs=max_time_fs,
            deadlock_fs=deadlock_fs,
        )
        summary_path = case_dir / "summary.json"
        summary = json.loads(summary_path.read_text(encoding="utf-8"))
        summary["dramsim_library_sha256"] = _sha256(
            dramsim_root / "libdramsim3.so"
        )
        summary_path.write_text(
            json.dumps(summary, indent=2) + "\n", encoding="utf-8"
        )
        return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--executable", type=Path, required=True)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--case-dir", type=Path, required=True)
    parser.add_argument("--dramsim-root", type=Path, required=True)
    parser.add_argument(
        "--expected-event", choices=("timeout", "deadlock"), required=True
    )
    parser.add_argument("--max-time-fs", type=int, required=True)
    parser.add_argument("--deadlock-fs", type=int, required=True)
    args = parser.parse_args(argv)
    try:
        run_failure(
            executable=args.executable.resolve(),
            config=args.config.resolve(),
            case_dir=args.case_dir.resolve(),
            dramsim_root=args.dramsim_root.resolve(),
            expected_event=args.expected_event,
            max_time_fs=args.max_time_fs,
            deadlock_fs=args.deadlock_fs,
        )
        return 0
    except (OSError, ValueError, json.JSONDecodeError) as error:
        print(f"G06_FAILURE_GATE FAILED: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
