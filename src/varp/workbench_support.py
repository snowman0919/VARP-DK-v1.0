"""Closed, deterministic filesystem and provenance helpers for G08."""

from __future__ import annotations

from contextlib import ExitStack, contextmanager
import ctypes
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
from typing import Any, Iterator


G08_CONTRACT_VERSION = "1.0.0"
G08_CONTRACT_SHA256 = (
    "e4f2a82678449e9a5a260b2bd367b2502f3793ffb387d4c6f693b21f4c530b6c"
)
G09_CONTRACT_VERSION = "1.0.0"
G09_CONTRACT_SHA256 = (
    "8190cfdf7342983fd85163ca3eeb5984f07df42ca94227b453abb768e9d7694c"
)
REQUEST_CONTRACT_VERSION = "2.0.0"
REQUEST_CONTRACT_SHA256 = (
    "7c9fcf3f32c210d8610d290f5121b7686378a8fe00ce66638f5081c46ebcdd05"
)
SOURCE_FILES = (
    ".gitignore",
    "CMakeLists.txt",
    "Makefile",
    "architecture.md",
    "build.sbt",
    "pyproject.toml",
)
SOURCE_ROOTS = (
    "configs",
    "docs/claim_audits",
    "docs/decisions",
    "docs/stage_reports",
    "hw/src",
    "native",
    "plugins",
    "project",
    "schemas",
    "scripts",
    "src",
    "tests",
)
G09_SOURCE_FILES = (
    "assets/fonts/DejaVuSans.ttf",
    "assets/fonts/LICENSE.txt",
)
RUN_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")


class DuplicateKeyError(ValueError):
    """Strict JSON rejected a duplicate object member."""


class LockTimeoutError(TimeoutError):
    """A sidecar lock could not be acquired before its shared deadline."""


def canonical_json(value: Any) -> bytes:
    return (
        json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        )
        + "\n"
    ).encode("utf-8")


def sha256_bytes(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in items:
        if key in result:
            raise DuplicateKeyError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def strict_json_bytes(payload: bytes) -> Any:
    def reject_constant(value: str) -> None:
        raise ValueError(f"non-finite JSON number: {value}")

    value = json.loads(
        payload.decode("utf-8"),
        object_pairs_hook=_pairs,
        parse_constant=reject_constant,
    )
    canonical_json(value)
    return value


def write_atomic(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    with temporary.open("wb") as stream:
        stream.write(payload)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)
    fsync_dir(path.parent)


def write_atomic_absent(path: Path, payload: bytes) -> None:
    """Publish a new file atomically without replacing a concurrent writer."""

    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        dir=path.parent, prefix=f".{path.name}."
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temporary, path)
        fsync_dir(path.parent)
    finally:
        temporary.unlink(missing_ok=True)


def write_canonical(path: Path, value: Any) -> None:
    write_atomic(path, canonical_json(value))


def rename_absent(source: Path, destination: Path) -> None:
    """Atomically rename a path without replacing an existing destination."""

    libc = ctypes.CDLL(None, use_errno=True)
    renameat2 = getattr(libc, "renameat2", None)
    if renameat2 is None:
        raise OSError("renameat2 is unavailable")
    renameat2.argtypes = [
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_uint,
    ]
    renameat2.restype = ctypes.c_int
    if renameat2(
        -100,
        os.fsencode(source),
        -100,
        os.fsencode(destination),
        1,
    ):
        error_number = ctypes.get_errno()
        raise OSError(
            error_number,
            os.strerror(error_number),
            str(destination),
        )
    fsync_dir(destination.parent)


def fsync_dir(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def project_relative_path(
    root: Path,
    value: Path | str,
    *,
    must_exist: bool = False,
    regular: bool = False,
    absent: bool = False,
) -> tuple[Path, str]:
    supplied = Path(value)
    if supplied.is_absolute() or ".." in supplied.parts:
        raise ValueError("path must be project-relative and contain no '..'")
    resolved = (root / supplied).resolve(strict=False)
    root_resolved = root.resolve()
    if resolved != root_resolved and root_resolved not in resolved.parents:
        raise ValueError("path escapes project root")
    cursor = root_resolved
    for part in supplied.parts:
        cursor = cursor / part
        if cursor.is_symlink():
            raise ValueError("symbolic links are not accepted")
    lexical = str(supplied.as_posix())
    if must_exist and not resolved.exists():
        raise ValueError("path does not exist")
    if regular and (
        not resolved.exists()
        or not resolved.is_file()
        or resolved.is_symlink()
    ):
        raise ValueError("path must be a nonsymlink regular file")
    if absent and resolved.exists():
        raise FileExistsError(lexical)
    return resolved, lexical


def git(root: Path, *arguments: str, check: bool = True) -> str:
    process = subprocess.run(
        ["git", *arguments],
        cwd=root,
        text=True,
        capture_output=True,
        check=False,
    )
    if check and process.returncode:
        raise ValueError(process.stderr.strip() or "git command failed")
    return process.stdout.strip()


def producer_commit(root: Path) -> str:
    commit = git(root, "rev-parse", "--verify", "HEAD^{commit}")
    if re.fullmatch(r"[0-9a-f]{40}", commit) is None:
        raise ValueError("producer commit is not a full lowercase SHA")
    return commit


def require_clean_source(root: Path) -> str:
    status = git(
        root,
        "status",
        "--porcelain=v1",
        "--untracked-files=all",
        "--ignore-submodules=none",
    )
    if status:
        raise ValueError("producer source worktree is dirty")
    commit = producer_commit(root)
    if git(root, "cat-file", "-t", commit) != "commit":
        raise ValueError("producer commit is unavailable")
    return commit


def _tree_entries(root: Path, commit: str) -> dict[str, tuple[str, str]]:
    output = subprocess.run(
        ["git", "ls-tree", "-r", "-z", commit],
        cwd=root,
        capture_output=True,
        check=True,
    ).stdout
    entries: dict[str, tuple[str, str]] = {}
    for record in output.split(b"\0"):
        if not record:
            continue
        metadata, raw_path = record.split(b"\t", 1)
        mode, kind, object_id = metadata.decode("ascii").split(" ")
        path = raw_path.decode("utf-8")
        selected = path in SOURCE_FILES or any(
            path.startswith(f"{prefix}/") for prefix in SOURCE_ROOTS
        )
        if selected:
            if kind != "blob":
                raise ValueError(
                    f"source closure contains non-blob {kind}: {path}"
                )
            entries[path] = (mode, object_id)
    return entries


def source_inputs(root: Path, commit: str) -> list[dict[str, str]]:
    entries = _tree_entries(root, commit)
    expected_files = set(SOURCE_FILES)
    if not expected_files.issubset(entries):
        missing = ", ".join(sorted(expected_files - set(entries)))
        raise ValueError(f"source closure is missing fixed files: {missing}")
    for prefix in SOURCE_ROOTS:
        if not any(path.startswith(f"{prefix}/") for path in entries):
            raise ValueError(f"source closure is missing root: {prefix}")
    result: list[dict[str, str]] = []
    for path in sorted(entries):
        mode, object_id = entries[path]
        if mode not in {"100644", "100755"}:
            raise ValueError(f"unsupported source mode {mode}: {path}")
        payload = subprocess.run(
            ["git", "cat-file", "blob", object_id],
            cwd=root,
            capture_output=True,
            check=True,
        ).stdout
        result.append(
            {"path": path, "mode": mode, "sha256": sha256_bytes(payload)}
        )
    return result


def g09_source_inputs(root: Path, commit: str) -> list[dict[str, str]]:
    """Extend the unchanged G08 closure with the two locked G09 font files."""
    result = source_inputs(root, commit)
    for path in G09_SOURCE_FILES:
        record = subprocess.run(
            ["git", "ls-tree", commit, "--", path],
            cwd=root,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        if not record:
            raise ValueError(f"G09 source closure is missing: {path}")
        metadata, observed_path = record.split("\t", 1)
        mode, kind, object_id = metadata.split(" ")
        if observed_path != path or kind != "blob" or mode not in {
            "100644",
            "100755",
        }:
            raise ValueError(f"G09 source closure entry mismatch: {path}")
        payload = subprocess.run(
            ["git", "cat-file", "blob", object_id],
            cwd=root,
            capture_output=True,
            check=True,
        ).stdout
        result.append(
            {"path": path, "mode": mode, "sha256": sha256_bytes(payload)}
        )
    return sorted(result, key=lambda item: item["path"])


def verify_tracked_input(
    root: Path, path: Path | str, commit: str
) -> tuple[Path, str, str]:
    resolved, relative = project_relative_path(
        root, path, must_exist=True, regular=True
    )
    git(root, "ls-files", "--error-unmatch", "--", relative)
    line = git(root, "ls-tree", commit, "--", relative)
    if not line:
        raise ValueError("input is absent from producer commit")
    metadata, observed = line.split("\t", 1)
    mode, kind, object_id = metadata.split(" ")
    if observed != relative or kind != "blob" or mode not in {
        "100644",
        "100755",
    }:
        raise ValueError("input is not a regular producer blob")
    payload = subprocess.run(
        ["git", "cat-file", "blob", object_id],
        cwd=root,
        capture_output=True,
        check=True,
    ).stdout
    if payload != resolved.read_bytes():
        raise ValueError("input bytes differ from producer blob")
    return resolved, relative, sha256_bytes(payload)


@contextmanager
def lock_paths(
    paths: list[Path],
    timeout: float = 30.0,
    *,
    deadline: float | None = None,
) -> Iterator[None]:
    shared_deadline = (
        deadline if deadline is not None else time.monotonic() + timeout
    )
    with ExitStack() as stack:
        for path in paths:
            path.parent.mkdir(parents=True, exist_ok=True)
            stream = stack.enter_context(path.open("a+b"))
            while True:
                try:
                    fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= shared_deadline:
                        raise LockTimeoutError(
                            "lock acquisition deadline exceeded"
                        )
                    time.sleep(0.01)
        yield


def checksum_lines(root: Path, paths: list[str]) -> bytes:
    return "".join(
        f"{sha256_file(root / relative)}  {relative}\n"
        for relative in sorted(paths)
    ).encode("ascii")


def verify_checksum_file(root: Path, expected_paths: set[str]) -> None:
    checksum = root / "checksums.sha256"
    if not checksum.is_file() or checksum.is_symlink():
        raise ValueError("checksum file is missing")
    lines = checksum.read_text(encoding="ascii").splitlines()
    observed: list[str] = []
    for line in lines:
        if not re.fullmatch(r"[0-9a-f]{64}  [A-Za-z0-9_./-]+", line):
            raise ValueError("checksum line is malformed")
        digest, relative = line.split("  ", 1)
        if relative in observed:
            raise ValueError("checksum path is duplicated")
        path = root / relative
        if not path.is_file() or path.is_symlink():
            raise ValueError(f"checksummed file is missing: {relative}")
        if sha256_file(path) != digest:
            raise ValueError(f"checksum mismatch: {relative}")
        observed.append(relative)
    if observed != sorted(expected_paths):
        raise ValueError("checksum inventory mismatch")


def regular_inventory(root: Path) -> set[str]:
    result: set[str] = set()
    for path in root.rglob("*"):
        if path.is_symlink() or not path.is_file():
            raise ValueError(
                "inventory contains a nonregular entry: "
                + str(path.relative_to(root).as_posix())
            )
        result.add(str(path.relative_to(root).as_posix()))
    return result
