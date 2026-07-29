"""Build and run one clean G06 Verilator/DRAMsim3 channel case."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Any, Iterator


BASE_CONFIG_SHA256 = (
    "cf97f4dc11301d070e5f83a46a24d98fc63246eb791e80cb5ce20af6924f0d25"
)
DRAMSIM_COMMIT = "29817593b3389f1337235d63cac515024ab8fd6e"


def shared_lock_path(dramsim_root: Path) -> Path:
    return dramsim_root.parent / f".{dramsim_root.name}.varp-g06.lock"


@contextmanager
def _exclusive_lock(path: Path) -> Iterator[None]:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def derive_ini(base: Path, destination: Path, channels: int) -> dict[str, Any]:
    if channels not in (1, 2, 4):
        raise ValueError("G06 channels must be 1, 2, or 4")
    if sha256(base) != BASE_CONFIG_SHA256:
        raise ValueError("G06 base DDR3 INI hash mismatch")
    original = base.read_text(encoding="utf-8")
    marker = "channels = 1"
    if original.count(marker) != 1:
        raise ValueError("G06 base INI channel marker is not unique")
    derived = original.replace(marker, f"channels = {channels}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(derived, encoding="utf-8")
    original_lines = original.splitlines()
    derived_lines = derived.splitlines()
    differences = [
        (index + 1, left, right)
        for index, (left, right) in enumerate(
            zip(original_lines, derived_lines, strict=True)
        )
        if left != right
    ]
    marker_line = original_lines.index(marker) + 1
    expected = (
        []
        if channels == 1
        else [(marker_line, marker, f"channels = {channels}")]
    )
    if differences != expected:
        raise ValueError(
            f"G06 derived INI semantic diff is invalid: {differences}"
        )
    return {
        "channels": channels,
        "base_sha256": sha256(base),
        "derived_sha256": sha256(destination),
        "differences": [
            {"line": line, "base": left, "derived": right}
            for line, left, right in differences
        ],
    }


def _run(command: list[str], *, cwd: Path) -> str:
    print("+", " ".join(command), flush=True)
    completed = subprocess.run(
        command,
        cwd=cwd,
        check=False,
        capture_output=True,
        text=True,
        timeout=1800,
    )
    sys.stdout.write(completed.stdout)
    sys.stderr.write(completed.stderr)
    if completed.returncode:
        raise RuntimeError(
            f"G06 command failed ({completed.returncode}): "
            + " ".join(command)
        )
    return completed.stdout


def _resolve_tool(path: Path, source_root: Path) -> Path:
    if path.parent != Path("."):
        return path.resolve()
    resolved = shutil.which(str(path))
    if resolved is not None:
        return Path(resolved).resolve()
    project_tool = source_root / ".venv/bin" / path
    if project_tool.is_file():
        return project_tool.resolve()
    raise ValueError(f"G06 required tool is unavailable: {path}")


def run_case(
    *,
    source_root: Path,
    dramsim_root: Path,
    rtl_source: Path,
    canonical_rtl_root: Path,
    case_dir: Path,
    channels: int,
    requests: int,
    cmake: Path,
    ninja: Path,
    fst: bool,
    fence_every: int = 0,
) -> dict[str, Any]:
    if not 1 <= requests <= 4096:
        raise ValueError("G06 request count must be in [1, 4096]")
    commit = _run(
        ["git", "-C", str(dramsim_root), "rev-parse", "HEAD"],
        cwd=source_root,
    ).strip()
    status = _run(
        ["git", "-C", str(dramsim_root), "status", "--short"],
        cwd=source_root,
    ).strip()
    if commit != DRAMSIM_COMMIT or status:
        raise ValueError("G06 DRAMsim3 checkout is not the clean pinned tree")
    base = dramsim_root / "configs/DDR3_4Gb_x8_1600.ini"
    if not rtl_source.is_file():
        raise ValueError(f"G06 RTL source is missing: {rtl_source}")
    canonical_rtl = canonical_rtl_root / f"ch{channels}/G06CosimTop.v"
    derived = case_dir / "derived.ini"
    dram_output = case_dir / "dram"
    build_dir = source_root / "build" / f"g06-native-ch{channels}"
    with _exclusive_lock(shared_lock_path(dramsim_root)):
        with _exclusive_lock(canonical_rtl_root / ".lock"):
            canonical_rtl.parent.mkdir(parents=True, exist_ok=True)
            if case_dir.exists():
                shutil.rmtree(case_dir)
            case_dir.mkdir(parents=True)
            diff = derive_ini(base, derived, channels)
            (case_dir / "ini_provenance.json").write_text(
                json.dumps(diff, indent=2, sort_keys=True) + "\n",
                encoding="utf-8",
            )
            dram_output.mkdir()
            if build_dir.exists():
                shutil.rmtree(build_dir)
            canonical_rtl.write_bytes(rtl_source.read_bytes())
            if sha256(canonical_rtl) != sha256(rtl_source):
                raise RuntimeError("G06 canonical RTL copy is inconsistent")
            configure = [
                str(cmake),
                "-S",
                str(source_root),
                "-B",
                str(build_dir),
                "-G",
                "Ninja",
                f"-DCMAKE_MAKE_PROGRAM={ninja}",
                "-DCMAKE_BUILD_TYPE=Release",
                "-DCMAKE_EXPORT_COMPILE_COMMANDS=ON",
                "-DCMAKE_POLICY_VERSION_MINIMUM=3.5",
                f"-DDRAMSIM3_ROOT={dramsim_root}",
                "-DTHERMAL=OFF",
                "-DCMD_TRACE=ON",
                "-DADDR_TRACE=OFF",
                f"-DG06_RTL_SOURCE={canonical_rtl}",
                f"-DG06_CHANNELS={channels}",
            ]
            _run(configure, cwd=source_root)
            _run(
                [
                    str(cmake),
                    "--build",
                    str(build_dir),
                    "--target",
                    "varp_g06_cosim",
                    "varp_g06_adapter_test",
                ],
                cwd=source_root,
            )
            _run(
                [
                    str(build_dir / "varp_g06_adapter_test"),
                ],
                cwd=source_root,
            )
            executable = build_dir / "varp_g06_cosim"
            command = [
                str(executable),
                "--config",
                str(derived),
                "--output-dir",
                str(dram_output),
                "--raw-events",
                str(case_dir / "raw_events.csv"),
                "--summary",
                str(case_dir / "summary.json"),
                "--requests",
                str(requests),
            ]
            if fst:
                command += ["--fst", str(case_dir / "waveform.fst")]
            if fence_every:
                command += ["--fence-every", str(fence_every)]
            _run(command, cwd=source_root)
            summary = json.loads(
                (case_dir / "summary.json").read_text(encoding="utf-8")
            )
            summary["dramsim_library_sha256"] = sha256(
                dramsim_root / "libdramsim3.so"
            )
            (case_dir / "summary.json").write_text(
                json.dumps(summary, indent=2) + "\n",
                encoding="utf-8",
            )
            summary["derived_ini_sha256"] = diff["derived_sha256"]
            summary["executable"] = str(executable)
            summary["dramsim_library"] = str(
                dramsim_root / "libdramsim3.so"
            )
    print("G06_CASE " + json.dumps(summary, sort_keys=True))
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--dramsim-root", type=Path, required=True)
    parser.add_argument("--rtl-source", type=Path, required=True)
    parser.add_argument("--canonical-rtl-root", type=Path, required=True)
    parser.add_argument("--case-dir", type=Path, required=True)
    parser.add_argument("--channels", type=int, choices=(1, 2, 4), required=True)
    parser.add_argument("--requests", type=int, default=16)
    parser.add_argument(
        "--cmake",
        type=Path,
        default=Path(os.environ.get("VARP_CMAKE", "cmake")),
    )
    parser.add_argument(
        "--ninja",
        type=Path,
        default=Path(os.environ.get("VARP_NINJA", "ninja")),
    )
    parser.add_argument("--fst", action="store_true")
    parser.add_argument("--fence-every", type=int, default=0)
    args = parser.parse_args(argv)
    try:
        source_root = args.source_root.resolve()
        run_case(
            source_root=source_root,
            dramsim_root=args.dramsim_root.resolve(),
            rtl_source=args.rtl_source.resolve(),
            canonical_rtl_root=args.canonical_rtl_root.resolve(),
            case_dir=args.case_dir.resolve(),
            channels=args.channels,
            requests=args.requests,
            cmake=_resolve_tool(args.cmake, source_root),
            ninja=_resolve_tool(args.ninja, source_root),
            fst=args.fst,
            fence_every=args.fence_every,
        )
        return 0
    except (OSError, RuntimeError, ValueError) as error:
        print(f"G06_CASE FAILED: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
