"""Validated zip extraction. Never uses ZipFile.extractall."""

import re
import stat
import zipfile
from dataclasses import dataclass
from pathlib import Path

from pyminion.paths import is_safe_dir_name, is_safe_path_component

MAX_ENTRIES = 20_000
MAX_TOTAL_BYTES = 1024 * 1024 * 1024
MAX_COMPRESSION_RATIO = 250  # checked for files over 1 MiB
_RATIO_CHECK_MIN_BYTES = 1024 * 1024
_CHUNK = 1024 * 1024

_DRIVE = re.compile(r"[A-Za-z]:")
_JUNK_TOP_LEVEL = frozenset({"__MACOSX"})


class UnsafeZipError(Exception):
    """The zip is malformed, too large, or tries to write outside its destination."""


@dataclass(frozen=True)
class Member:
    info: zipfile.ZipInfo
    parts: tuple[str, ...]  # validated path components


@dataclass(frozen=True)
class ZipContents:
    members: tuple[Member, ...]
    top_dirs: tuple[str, ...]  # top-level folders, in first-seen order
    skipped: tuple[str, ...]  # entries ignored: hidden files, __MACOSX, loose top-level files


def _entry_parts(name: str) -> tuple[str, ...] | None:
    """Validated components of an entry name; None to skip it. Raises for unsafe names."""
    if "\x00" in name:
        raise UnsafeZipError(f"NUL byte in entry name {name!r}")
    normalized = name.replace("\\", "/")
    if normalized.startswith("/") or _DRIVE.match(normalized):
        raise UnsafeZipError(f"absolute path in zip: {name!r}")
    parts = tuple(p for p in normalized.split("/") if p not in ("", "."))
    if ".." in parts:
        raise UnsafeZipError(f"parent-directory reference in zip: {name!r}")
    if not parts or parts[0] in _JUNK_TOP_LEVEL or any(p.startswith(".") for p in parts):
        return None
    for part in parts:
        if not is_safe_path_component(part):
            raise UnsafeZipError(f"unsupported file name in zip: {name!r}")
    if not is_safe_dir_name(parts[0]):
        raise UnsafeZipError(f"unsupported top-level folder in zip: {parts[0]!r}")
    return parts


def inspect_zip(zf: zipfile.ZipFile) -> ZipContents:
    infos = zf.infolist()
    if len(infos) > MAX_ENTRIES:
        raise UnsafeZipError(f"zip has {len(infos)} entries (limit {MAX_ENTRIES})")
    members, skipped, top_dirs = [], [], {}
    seen: set[tuple[str, ...]] = set()
    total = 0
    for info in infos:
        mode = info.external_attr >> 16
        if stat.S_ISLNK(mode) or (stat.S_IFMT(mode) not in (0, stat.S_IFREG, stat.S_IFDIR)):
            raise UnsafeZipError(f"zip contains a link or special file: {info.filename!r}")
        if info.flag_bits & 0x1:
            raise UnsafeZipError(f"zip entry is encrypted: {info.filename!r}")
        parts = _entry_parts(info.filename)
        if parts is None or (len(parts) == 1 and not info.is_dir()):
            skipped.append(info.filename)
            continue
        folded = tuple(p.casefold() for p in parts)  # macOS/Windows file systems ignore case
        if folded in seen:
            if info.is_dir():
                continue
            raise UnsafeZipError(f"duplicate entry in zip: {info.filename!r}")
        seen.add(folded)
        total += info.file_size
        if total > MAX_TOTAL_BYTES:
            raise UnsafeZipError("zip expands to more than the size limit")
        if info.file_size > _RATIO_CHECK_MIN_BYTES and info.file_size > MAX_COMPRESSION_RATIO * max(
            info.compress_size, 1
        ):
            raise UnsafeZipError(f"suspicious compression ratio for {info.filename!r}")
        top_dirs.setdefault(parts[0], None)
        members.append(Member(info, parts))
    return ZipContents(tuple(members), tuple(top_dirs), tuple(skipped))


def read_contents(zip_path: Path) -> ZipContents:
    try:
        with zipfile.ZipFile(zip_path) as zf:
            return inspect_zip(zf)
    except zipfile.BadZipFile as exc:
        raise UnsafeZipError(f"not a valid zip file: {exc}") from exc


def extract_zip(zip_path: Path, dest: Path) -> ZipContents:
    """Extract into `dest`, which must be an existing empty directory."""
    if any(dest.iterdir()):
        raise UnsafeZipError(f"extraction directory {dest} is not empty")
    root = dest.resolve()
    try:
        with zipfile.ZipFile(zip_path) as zf:
            contents = inspect_zip(zf)
            written = 0
            for member in contents.members:
                target = root.joinpath(*member.parts)
                if member.info.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                if not target.parent.resolve().is_relative_to(root):
                    raise UnsafeZipError(f"entry escapes destination: {member.info.filename!r}")
                with zf.open(member.info) as src, open(target, "xb") as dst:
                    size = 0
                    while chunk := src.read(_CHUNK):
                        size += len(chunk)
                        written += len(chunk)
                        # Don't trust the header sizes: stop if the data runs past them.
                        if size > member.info.file_size or written > MAX_TOTAL_BYTES:
                            raise UnsafeZipError(f"{member.info.filename!r} is larger than stated")
                        dst.write(chunk)
            return contents
    except zipfile.BadZipFile as exc:
        raise UnsafeZipError(f"not a valid zip file: {exc}") from exc


MAX_FLAT_ENTRIES = 100


def extract_files(zip_path: Path, dest: Path, allowed: re.Pattern[str]) -> list[str]:
    """Extract a zip of loose files (no folders), such as the TTC price table, into the existing
    empty directory `dest`. Only entries whose whole name matches `allowed` are written; others
    are ignored. `allowed` must only match plain file names. Returns the names written."""
    if any(dest.iterdir()):
        raise UnsafeZipError(f"extraction directory {dest} is not empty")
    try:
        with zipfile.ZipFile(zip_path) as zf:
            infos = zf.infolist()
            if len(infos) > MAX_FLAT_ENTRIES:
                raise UnsafeZipError(f"zip has {len(infos)} entries (limit {MAX_FLAT_ENTRIES})")
            chosen: dict[str, zipfile.ZipInfo] = {}
            total = 0
            for info in infos:
                mode = info.external_attr >> 16
                if stat.S_ISLNK(mode) or stat.S_IFMT(mode) not in (0, stat.S_IFREG, stat.S_IFDIR):
                    raise UnsafeZipError(f"zip contains a link or special file: {info.filename!r}")
                name = info.filename
                if info.is_dir() or not allowed.fullmatch(name) or not is_safe_path_component(name):
                    continue
                if info.flag_bits & 0x1:
                    raise UnsafeZipError(f"zip entry is encrypted: {name!r}")
                if name.casefold() in (n.casefold() for n in chosen):
                    raise UnsafeZipError(f"duplicate entry in zip: {name!r}")
                total += info.file_size
                if total > MAX_TOTAL_BYTES:
                    raise UnsafeZipError("zip expands to more than the size limit")
                if info.file_size > _RATIO_CHECK_MIN_BYTES and info.file_size > (
                    MAX_COMPRESSION_RATIO * max(info.compress_size, 1)
                ):
                    raise UnsafeZipError(f"suspicious compression ratio for {name!r}")
                chosen[name] = info
            for name, info in chosen.items():
                with zf.open(info) as src, open(dest / name, "xb") as dst:
                    size = 0
                    while chunk := src.read(_CHUNK):
                        size += len(chunk)
                        if size > info.file_size:
                            raise UnsafeZipError(f"{name!r} is larger than stated")
                        dst.write(chunk)
            return list(chosen)
    except zipfile.BadZipFile as exc:
        raise UnsafeZipError(f"not a valid zip file: {exc}") from exc
