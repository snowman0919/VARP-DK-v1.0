"""Content-addressed native executable cache for G10 RTL variants."""

from __future__ import annotations

import errno
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
from typing import Any, Callable

from varp.g10_variant import (
    elaboration_key_sha256,
    validate_elaboration_key,
)
from varp.workbench_support import (
    canonical_json,
    rename_absent,
    sha256_file,
    strict_json_bytes,
    write_atomic,
)


SCHEMA_VERSION = "varp.g10.native-variant.v1"
MANIFEST_KEYS = {
    "schema_version",
    "elaboration_key_sha256",
    "elaboration_key",
    "rtl_sha256",
    "executable_path",
    "executable_sha256",
    "compile_log_path",
    "compile_log_sha256",
}


class NativeCompileError(RuntimeError):
    """A native build failed and carries its normalized command log."""

    def __init__(self, message: str, log: bytes) -> None:
        super().__init__(message)
        self.log = log


def _normalized_log(payload: bytes, project_root: Path, build_root: Path) -> bytes:
    return payload.replace(
        str(project_root).encode("utf-8"), b"/varp/source"
    ).replace(str(build_root).encode("utf-8"), b"/varp/build")


def _rtl_identity(
    rtl_variant_root: Path,
    key: dict[str, Any],
) -> tuple[Path, str]:
    if (
        rtl_variant_root.is_symlink()
        or not rtl_variant_root.is_dir()
        or {path.name for path in rtl_variant_root.iterdir()}
        != {"manifest.json", "rtl", "compile.log"}
        or {path.name for path in (rtl_variant_root / "rtl").iterdir()}
        != {"G10CosimTop.v"}
    ):
        raise ValueError("G10 native variant RTL inventory mismatch")
    manifest = strict_json_bytes(
        (rtl_variant_root / "manifest.json").read_bytes()
    )
    digest = elaboration_key_sha256(key)
    if (
        manifest.get("schema_version") != "varp.g10.rtl-variant.v1"
        or manifest.get("elaboration_key_sha256") != digest
        or manifest.get("elaboration_key") != key
        or manifest.get("verilog_path") != "rtl/G10CosimTop.v"
        or manifest.get("compile_log_path") != "compile.log"
    ):
        raise ValueError("G10 native variant RTL binding mismatch")
    rtl = rtl_variant_root / manifest["verilog_path"]
    compile_log = rtl_variant_root / manifest["compile_log_path"]
    if (
        not rtl.is_file()
        or rtl.is_symlink()
        or sha256_file(rtl) != manifest.get("verilog_sha256")
        or not compile_log.is_file()
        or compile_log.is_symlink()
        or sha256_file(compile_log)
        != manifest.get("compile_log_sha256")
    ):
        raise ValueError("G10 native variant RTL digest mismatch")
    return rtl, manifest["verilog_sha256"]


def _validate_cached(
    root: Path,
    key: dict[str, Any],
    rtl_sha256: str,
) -> dict[str, Any]:
    if (
        root.is_symlink()
        or not root.is_dir()
        or {path.name for path in root.iterdir()}
        != {"manifest.json", "bin", "compile.log"}
        or {path.name for path in (root / "bin").iterdir()}
        != {"varp_g10_cosim"}
    ):
        raise ValueError("G10 native variant cache inventory mismatch")
    manifest = strict_json_bytes((root / "manifest.json").read_bytes())
    digest = elaboration_key_sha256(key)
    if (
        not isinstance(manifest, dict)
        or set(manifest) != MANIFEST_KEYS
        or manifest["schema_version"] != SCHEMA_VERSION
        or manifest["elaboration_key_sha256"] != digest
        or manifest["elaboration_key"] != key
        or manifest["rtl_sha256"] != rtl_sha256
        or manifest["executable_path"] != "bin/varp_g10_cosim"
        or manifest["compile_log_path"] != "compile.log"
    ):
        raise ValueError("G10 native variant manifest mismatch")
    executable = root / manifest["executable_path"]
    log = root / manifest["compile_log_path"]
    if (
        not executable.is_file()
        or executable.is_symlink()
        or executable.stat().st_mode & 0o111 == 0
        or sha256_file(executable) != manifest["executable_sha256"]
        or not log.is_file()
        or log.is_symlink()
        or sha256_file(log) != manifest["compile_log_sha256"]
    ):
        raise ValueError("G10 native variant payload mismatch")
    return manifest


def _default_compile(
    project_root: Path,
    build_root: Path,
    rtl: Path,
    key: dict[str, Any],
    cmake: str,
) -> bytes:
    configure = (
        cmake,
        "-S",
        str(project_root),
        "-B",
        str(build_root),
        "-G",
        "Ninja",
        f"-DG10_RTL_SOURCE={rtl}",
        f"-DG10_CHANNELS={key['channels']}",
        f"-DG10_TOPOLOGY={key['topology']}",
        (
            "-DDRAMSIM3_ROOT="
            f"{project_root / 'build/deps/DRAMsim3-g10'}"
        ),
        "-DVARP_G10_DRAMSIM_INSTRUMENTATION=ON",
        "-DCMD_TRACE=ON",
    )
    build = (
        cmake,
        "--build",
        str(build_root),
        "--target",
        "varp_g10_cosim",
        "--parallel",
        "2",
    )
    outputs = []
    for command in (configure, build):
        completed = subprocess.run(
            command,
            cwd=project_root,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            check=False,
        )
        outputs.append(b"$ " + b" ".join(
            item.encode("utf-8") for item in command
        ) + b"\n" + completed.stdout)
        if completed.returncode:
            log = _normalized_log(
                b"".join(outputs), project_root, build_root
            )
            raise NativeCompileError(
                (
                    "G10 native variant command failed with exit status "
                    f"{completed.returncode}: {command[0]}"
                ),
                log,
            )
    return _normalized_log(b"".join(outputs), project_root, build_root)


def compile_native_variant(
    project_root: Path,
    cache_root: Path,
    rtl_variant_root: Path,
    key: dict[str, Any],
    *,
    cmake: str = ".venv/bin/cmake",
    compiler: Callable[
        [Path, Path, Path, dict[str, Any], str], bytes
    ]
    | None = None,
) -> tuple[Path, dict[str, Any], bool, int]:
    """Compile or strictly reuse one executable; return compile nanoseconds."""

    validate_elaboration_key(key)
    rtl, rtl_sha = _rtl_identity(rtl_variant_root, key)
    digest = elaboration_key_sha256(key)
    destination = cache_root / digest
    if destination.exists():
        return (
            destination,
            _validate_cached(destination, key, rtl_sha),
            True,
            0,
        )
    cache_root.mkdir(parents=True, exist_ok=True)
    staging = Path(
        tempfile.mkdtemp(prefix=f".{digest}.", dir=cache_root)
    )
    build_root = Path(
        tempfile.mkdtemp(prefix=f"g10-native-{digest[:12]}.")
    )
    try:
        start = time.monotonic_ns()
        output = (
            compiler(project_root, build_root, rtl, key, cmake)
            if compiler is not None
            else _default_compile(
                project_root, build_root, rtl, key, cmake
            )
        )
        output = _normalized_log(output, project_root, build_root)
        compile_ns = time.monotonic_ns() - start
        executable = build_root / "varp_g10_cosim"
        if (
            compile_ns <= 0
            or not executable.is_file()
            or executable.is_symlink()
            or executable.stat().st_mode & 0o111 == 0
        ):
            raise ValueError("G10 native compiler did not emit executable")
        target = staging / "bin"
        target.mkdir()
        shutil.copy2(executable, target / "varp_g10_cosim")
        write_atomic(staging / "compile.log", output)
        manifest = {
            "schema_version": SCHEMA_VERSION,
            "elaboration_key_sha256": digest,
            "elaboration_key": key,
            "rtl_sha256": rtl_sha,
            "executable_path": "bin/varp_g10_cosim",
            "executable_sha256": sha256_file(
                target / "varp_g10_cosim"
            ),
            "compile_log_path": "compile.log",
            "compile_log_sha256": sha256_file(staging / "compile.log"),
        }
        write_atomic(staging / "manifest.json", canonical_json(manifest))
        try:
            rename_absent(staging, destination)
        except OSError as error:
            if error.errno != errno.EEXIST:
                raise
            shutil.rmtree(staging)
            return (
                destination,
                _validate_cached(destination, key, rtl_sha),
                True,
                0,
            )
        return (
            destination,
            _validate_cached(destination, key, rtl_sha),
            False,
            compile_ns,
        )
    except NativeCompileError as error:
        write_atomic(staging / "compile.failed.log", error.log)
        raise
    finally:
        shutil.rmtree(build_root, ignore_errors=True)
