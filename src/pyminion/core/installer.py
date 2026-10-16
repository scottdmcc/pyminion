"""Filesystem side of install / uninstall: clean replace of top-level AddOns folders.

Work happens inside the AddOns folder itself (hidden staging and backup folders) so every swap
is a same-volume rename. If anything fails, the original folders are put back.
"""

import logging
import os
import shutil
import stat
import uuid
from collections.abc import Callable, Iterable
from pathlib import Path

from pyminion.core.safezip import ZipContents, extract_zip
from pyminion.paths import is_safe_dir_name

log = logging.getLogger(__name__)

STAGING_PREFIX = ".pyminion-staging-"
BACKUP_SUFFIX = ".pyminion-old"


class InstallError(Exception):
    """An install or uninstall couldn't be carried out; AddOns was left as it was."""


class AddonsLockedError(InstallError):
    """Files in AddOns are in use (on Windows, usually because ESO is running)."""


def _target(addons_dir: Path, name: str) -> Path:
    if not is_safe_dir_name(name):
        raise InstallError(f"refusing to touch folder {name!r}")
    return addons_dir / name


def _backup(addons_dir: Path, name: str) -> Path:
    return addons_dir / f".{name}{BACKUP_SUFFIX}"


def _rename(src: Path, dst: Path) -> None:
    try:
        src.rename(dst)
    except PermissionError as exc:
        raise AddonsLockedError(
            f"{src.name} is in use or not writable. If ESO is running, exit it and try again."
        ) from exc


def _make_writable_and_retry(func: Callable[[str], object], path: str, _exc: BaseException) -> None:
    os.chmod(path, stat.S_IWRITE | stat.S_IREAD)  # read-only files block deletion on Windows
    func(path)


def _rmtree(addons_dir: Path, path: Path) -> None:
    """Delete a folder that must sit directly inside addons_dir and must not be a symlink."""
    if path.parent != addons_dir or path.is_symlink():
        raise InstallError(f"refusing to delete {path}")
    shutil.rmtree(path, onexc=_make_writable_and_retry)


def _discard(addons_dir: Path, path: Path) -> None:
    try:
        _rmtree(addons_dir, path)
    except OSError as exc:  # e.g. a file still locked; recover_leftovers retries later
        log.warning("Could not delete %s: %s", path, exc)


def recover_leftovers(addons_dir: Path) -> None:
    """Clean up after an interrupted install: delete staging folders, and for each backup either
    delete it (the replacement is in place) or restore it (the replacement never arrived)."""
    try:
        entries = list(os.scandir(addons_dir))
    except FileNotFoundError:
        return
    for entry in entries:
        if entry.is_symlink() or not entry.is_dir():
            continue
        path = Path(entry.path)
        if entry.name.startswith(STAGING_PREFIX):
            _discard(addons_dir, path)
        elif entry.name.startswith(".") and entry.name.endswith(BACKUP_SUFFIX):
            original = entry.name[1 : -len(BACKUP_SUFFIX)]
            if not is_safe_dir_name(original):
                continue
            if (addons_dir / original).exists():
                _discard(addons_dir, path)
            else:
                log.warning("Restoring %s from an interrupted install", original)
                path.rename(addons_dir / original)


def _move_aside(addons_dir: Path, names: Iterable[str]) -> list[str]:
    """Rename existing folders to their backup names. All or nothing."""
    moved: list[str] = []
    try:
        for name in names:
            target = _target(addons_dir, name)
            if target.is_symlink():
                raise InstallError(f"{name} is a symbolic link; PyMinion won't replace it")
            if not target.exists():
                continue
            backup = _backup(addons_dir, name)
            if backup.exists():
                _rmtree(addons_dir, backup)
            _rename(target, backup)
            moved.append(name)
    except BaseException:
        _restore(addons_dir, moved)
        raise
    return moved


def _restore(addons_dir: Path, names: Iterable[str]) -> None:
    for name in names:
        try:
            _backup(addons_dir, name).rename(addons_dir / name)
        except OSError:
            log.exception("Could not restore %s; recover_leftovers will retry", name)


def install_from_zip(zip_path: Path, addons_dir: Path) -> ZipContents:
    """Extract `zip_path` and replace its top-level folders in `addons_dir` (clean replace)."""
    recover_leftovers(addons_dir)
    staging = addons_dir / f"{STAGING_PREFIX}{uuid.uuid4().hex}"
    staging.mkdir()
    try:
        contents = extract_zip(zip_path, staging)
        if not contents.top_dirs:
            raise InstallError("the zip contains no add-on folders")
        moved = _move_aside(addons_dir, contents.top_dirs)
        placed: list[str] = []
        try:
            for name in contents.top_dirs:
                (staging / name).rename(addons_dir / name)
                placed.append(name)
        except BaseException:
            for name in placed:
                _discard(addons_dir, addons_dir / name)
            _restore(addons_dir, moved)
            raise
        for name in moved:
            _discard(addons_dir, _backup(addons_dir, name))
        return contents
    finally:
        if staging.exists():
            _discard(addons_dir, staging)


def remove_dirs(addons_dir: Path, names: Iterable[str]) -> None:
    """Delete top-level folders. Everything is moved aside first, so a locked file leaves
    AddOns untouched instead of half-deleted."""
    names = list(names)
    for name in names:
        _target(addons_dir, name)  # validate all names before touching anything
    for name in _move_aside(addons_dir, names):
        _discard(addons_dir, _backup(addons_dir, name))
