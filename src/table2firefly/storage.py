"""Filesystem safety helpers: read-only inputs, link rejection, atomic publish.

All paths are treated as untrusted.  Symlinks and Windows directory junctions
(reparse points) are rejected along user supplied path chains and inside scanned
input/decision directories.  Outputs are published as a complete directory via
a same-volume temporary directory and a no-overwrite rename; an existing target
is reused only when it is byte-identical, otherwise reported as a conflict.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import stat
import tempfile
from pathlib import Path

from .models import Problem

FILE_ATTRIBUTE_REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)


def _is_reparse_result(st: os.stat_result) -> bool:
    attrs = getattr(st, "st_file_attributes", 0)
    return bool(attrs & FILE_ATTRIBUTE_REPARSE_POINT)


def is_unsafe_link(path: Path) -> bool:
    """Return True when ``path`` itself is a symlink or reparse point."""
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISLNK(st.st_mode) or _is_reparse_result(st)


def reject_link_chain(path: Path) -> None:
    """Reject any existing component of an absolute path that is a link/junction."""
    absolute = Path(os.path.abspath(os.fspath(path)))
    chain: list[Path] = []
    cur = absolute
    while True:
        chain.append(cur)
        parent = cur.parent
        if parent == cur:
            break
        cur = parent
    for node in reversed(chain):
        try:
            st = os.lstat(node)
        except FileNotFoundError:
            return
        except OSError:
            raise Problem("path_unreadable", 7) from None
        if stat.S_ISLNK(st.st_mode) or _is_reparse_result(st):
            raise Problem("unsafe_path", 7)


def normalized_abs(path: str | os.PathLike[str]) -> str:
    return os.path.normcase(os.path.realpath(os.path.abspath(os.fspath(path))))


def paths_overlap(first: str | os.PathLike[str], second: str | os.PathLike[str]) -> bool:
    """True when the two paths are equal or one contains the other."""
    a = normalized_abs(first)
    b = normalized_abs(second)
    if a == b:
        return True
    sep = os.sep
    return a.startswith(b + sep) or b.startswith(a + sep)


def reject_overlap(
    path: str | os.PathLike[str], other: str | os.PathLike[str], *, what: str
) -> None:
    if paths_overlap(path, other):
        raise Problem("path_overlap", 7, field=what)


def _require_real_directory(path: Path, *, missing_exit: int, field: str) -> os.stat_result:
    reject_link_chain(path)
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        raise Problem("path_not_found", missing_exit, field=field) from None
    except OSError:
        raise Problem("path_unreadable", 7, field=field) from None
    if stat.S_ISLNK(st.st_mode) or _is_reparse_result(st) or not stat.S_ISDIR(st.st_mode):
        raise Problem("unsafe_path", 7, field=field)
    return st


def read_file_bytes(
    path: str | os.PathLike[str],
    *,
    max_bytes: int,
    missing_exit: int = 2,
    limit_exit: int = 3,
    field: str = "",
) -> bytes:
    """Read a regular, non-link file up to ``max_bytes`` (strictly)."""
    p = Path(os.fspath(path))
    reject_link_chain(p)
    try:
        st = os.lstat(p)
    except FileNotFoundError:
        raise Problem("path_not_found", missing_exit, field=field) from None
    except OSError:
        raise Problem("path_unreadable", 7, field=field) from None
    if stat.S_ISLNK(st.st_mode) or _is_reparse_result(st) or not stat.S_ISREG(st.st_mode):
        raise Problem("unsafe_path", 7, field=field)
    if st.st_size > max_bytes:
        raise Problem("input_too_large", limit_exit, field=field)
    try:
        with open(p, "rb") as handle:
            data = handle.read(max_bytes + 1)
    except OSError:
        raise Problem("read_failed", 7, field=field) from None
    if len(data) > max_bytes:
        raise Problem("input_too_large", limit_exit, field=field)
    return data


def list_directory_entries(
    path: str | os.PathLike[str], *, missing_exit: int = 2, field: str = ""
) -> list[Path]:
    """List direct children of a real directory in deterministic name order."""
    p = Path(os.fspath(path))
    _require_real_directory(p, missing_exit=missing_exit, field=field)
    try:
        with os.scandir(p) as iterator:
            entries = [Path(entry.path) for entry in iterator]
    except OSError:
        raise Problem("read_failed", 7, field=field) from None
    entries.sort(key=lambda item: item.name)
    return entries


class ScannedFile:
    __slots__ = ("path", "rel")

    def __init__(self, path: Path, rel: str) -> None:
        self.path = path
        self.rel = rel


def scan_input(input_path: str | os.PathLike[str]) -> list[ScannedFile]:
    """Enumerate the exact user-specified read scope: one file or one directory.

    Nothing is skipped: every regular file below the directory is included.
    Links, junctions and non-regular entries are rejected rather than followed.
    """
    p = Path(os.fspath(input_path))
    reject_link_chain(p)
    try:
        st = os.lstat(p)
    except FileNotFoundError:
        raise Problem("input_not_found", 2) from None
    except OSError:
        raise Problem("path_unreadable", 7) from None
    if stat.S_ISLNK(st.st_mode) or _is_reparse_result(st):
        raise Problem("unsafe_path", 7)
    if stat.S_ISREG(st.st_mode):
        return [ScannedFile(p, _safe_name(p.name))]
    if not stat.S_ISDIR(st.st_mode):
        raise Problem("unsafe_input", 3)

    results: list[ScannedFile] = []

    def walk(directory: Path, prefix: tuple[str, ...]) -> None:
        try:
            with os.scandir(directory) as iterator:
                entries = sorted(iterator, key=lambda entry: entry.name)
        except OSError:
            raise Problem("read_failed", 7) from None
        for entry in entries:
            name = _safe_name(entry.name)
            child = directory / entry.name
            try:
                child_st = os.lstat(child)
            except OSError:
                raise Problem("path_unreadable", 7) from None
            if stat.S_ISLNK(child_st.st_mode) or _is_reparse_result(child_st):
                raise Problem("unsafe_path", 7)
            if stat.S_ISDIR(child_st.st_mode):
                walk(child, prefix + (name,))
            elif stat.S_ISREG(child_st.st_mode):
                results.append(ScannedFile(child, "/".join(prefix + (name,))))
            else:
                raise Problem("unsafe_input", 3)

    walk(p, ())
    results.sort(key=lambda item: item.rel)
    if not results:
        raise Problem("no_input_files", 3)
    return results


def _safe_name(name: str) -> str:
    try:
        name.encode("utf-8")
    except UnicodeEncodeError:
        raise Problem("unsafe_input", 3) from None
    if name in ("", ".", "..") or "/" in name or "\\" in name or "\x00" in name:
        raise Problem("unsafe_input", 3)
    return name


def _matches_directory(target: Path, files: dict[str, bytes]) -> bool:
    try:
        if is_unsafe_link(target):
            return False
        st = os.lstat(target)
    except OSError:
        return False
    if not stat.S_ISDIR(st.st_mode) or _is_reparse_result(st):
        return False
    try:
        with os.scandir(target) as iterator:
            entries = list(iterator)
    except OSError:
        return False
    if sorted(entry.name for entry in entries) != sorted(files):
        return False
    for entry in entries:
        expected = files[entry.name]
        child = Path(entry.path)
        try:
            if is_unsafe_link(child):
                return False
            child_st = os.lstat(child)
            if not stat.S_ISREG(child_st.st_mode) or child_st.st_size != len(expected):
                return False
            with open(child, "rb") as handle:
                actual = handle.read(len(expected) + 1)
        except OSError:
            return False
        if actual != expected:
            return False
    return True


def _cleanup_temp(path: Path) -> None:
    with contextlib.suppress(OSError):
        shutil.rmtree(path)


def publish_directory(target: str | os.PathLike[str], files: dict[str, bytes]) -> bool:
    """Publish ``files`` as a new directory, reusing an identical existing one.

    Returns True when newly created, False when an identical existing directory
    was reused.  Raises ``Problem(..., 7)`` for conflicts or I/O failures.
    """
    if not isinstance(files, dict) or not files:
        raise ValueError("files must be a non-empty mapping")
    for name, payload in files.items():
        if (
            not isinstance(name, str)
            or not name
            or name in (".", "..")
            or "/" in name
            or "\\" in name
            or "\x00" in name
        ):
            raise ValueError("invalid artifact name")
        if not isinstance(payload, (bytes, bytearray)):
            raise ValueError("artifact payload must be bytes")

    target_path = Path(os.path.abspath(os.fspath(target)))
    reject_link_chain(target_path)
    parent = target_path.parent
    try:
        parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        raise Problem("write_failed", 7) from None
    try:
        parent_st = os.lstat(parent)
    except OSError:
        raise Problem("write_failed", 7) from None
    if (
        stat.S_ISLNK(parent_st.st_mode)
        or _is_reparse_result(parent_st)
        or not stat.S_ISDIR(parent_st.st_mode)
    ):
        raise Problem("unsafe_path", 7)

    if os.path.lexists(target_path):
        if _matches_directory(target_path, files):
            return False
        raise Problem("output_conflict", 7)

    tmp: Path | None = None
    try:
        try:
            tmp = Path(tempfile.mkdtemp(prefix=".tmp-", dir=parent))
        except OSError:
            raise Problem("write_failed", 7) from None
        for name in sorted(files):
            file_path = tmp / name
            try:
                with open(file_path, "xb") as handle:
                    handle.write(files[name])
                    handle.flush()
                    os.fsync(handle.fileno())
            except OSError:
                raise Problem("write_failed", 7) from None
        if not _matches_directory(tmp, files):
            raise Problem("write_failed", 7)

        if os.path.lexists(target_path):
            if _matches_directory(target_path, files):
                return False
            raise Problem("output_conflict", 7)
        try:
            os.rename(tmp, target_path)
            tmp = None
            return True
        except OSError:
            if not os.path.lexists(target_path):
                raise Problem("write_failed", 7) from None
            if _matches_directory(target_path, files):
                return False
            raise Problem("output_conflict", 7) from None
    finally:
        if tmp is not None:
            _cleanup_temp(tmp)


def ensure_directory(path: str | os.PathLike[str]) -> Path:
    """Create (if needed) a real directory, rejecting links along the chain."""
    p = Path(os.path.abspath(os.fspath(path)))
    reject_link_chain(p)
    try:
        p.mkdir(parents=True, exist_ok=True)
    except FileExistsError:
        raise Problem("output_conflict", 7) from None
    except OSError:
        raise Problem("write_failed", 7) from None
    st = os.lstat(p)
    if stat.S_ISLNK(st.st_mode) or _is_reparse_result(st) or not stat.S_ISDIR(st.st_mode):
        raise Problem("unsafe_path", 7)
    return p
