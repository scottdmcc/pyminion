"""Filesystem locations and path-safety helpers."""

import os
import re
import sys
from pathlib import Path

import platformdirs

APP_NAME = "PyMinion"

# Overrides the app data directory (used by tests and for running against a scratch database).
DATA_DIR_ENV = "PYMINION_DATA_DIR"

ESO_ADDONS_SUBPATH = Path("Elder Scrolls Online", "live", "AddOns")
ESO_STEAM_APP_ID = "306130"

# Real add-on folders use characters like ' ! & + and spaces, so instead of allowlisting characters,
# reject path separators, control characters, characters Windows forbids, and leading '.'/' '.
_SAFE_DIR_NAME = re.compile(r'[^\x00-\x1f\x7f<>:"/\\|?*. ][^\x00-\x1f\x7f<>:"/\\|?*]{0,127}')
_WINDOWS_DEVICE_NAMES = frozenset(
    {"con", "prn", "aux", "nul"}
    | {f"com{i}" for i in range(1, 10)}
    | {f"lpt{i}" for i in range(1, 10)}
)


class UnsafePathError(ValueError):
    """A path resolved outside the directories PyMinion is allowed to touch."""


def data_dir() -> Path:
    override = os.environ.get(DATA_DIR_ENV)
    if override:
        return Path(override).expanduser().resolve()
    return Path(platformdirs.user_data_dir(APP_NAME, appauthor=False))


def database_path() -> Path:
    return data_dir() / "pyminion.db"


def default_archive_dir() -> Path:
    return data_dir() / "archive"


def addons_dir_candidates() -> list[Path]:
    """Likely AddOns locations for this OS, most likely first."""
    candidates = [Path(platformdirs.user_documents_dir()) / ESO_ADDONS_SUBPATH]
    if sys.platform.startswith("linux"):
        # On Linux ESO runs under Steam Proton; its Documents folder is inside the Wine prefix.
        home = Path.home()
        for steam_root in (
            home / ".steam" / "steam",
            home / ".local" / "share" / "Steam",
            home / ".var" / "app" / "com.valvesoftware.Steam" / ".local" / "share" / "Steam",
        ):
            prefix_docs = (
                steam_root
                / "steamapps"
                / "compatdata"
                / ESO_STEAM_APP_ID
                / "pfx"
                / "drive_c"
                / "users"
                / "steamuser"
                / "Documents"
            )
            candidates.append(prefix_docs / ESO_ADDONS_SUBPATH)
    return candidates


def default_addons_dir() -> Path:
    candidates = addons_dir_candidates()
    return next((p for p in candidates if p.is_dir()), candidates[0])


def is_safe_path_component(name: str) -> bool:
    """True if `name` is a safe single file or folder name on every OS (no separators, no `..`,
    no hidden names, nothing Windows forbids)."""
    return (
        _SAFE_DIR_NAME.fullmatch(name) is not None
        and not name.endswith((" ", "."))
        and name.split(".")[0].casefold() not in _WINDOWS_DEVICE_NAMES
    )


def is_safe_dir_name(name: str) -> bool:
    """True if `name` is acceptable as a top-level folder in AddOns."""
    return is_safe_path_component(name) and name.casefold() != "savedvariables"


def is_within(path: Path, root: Path) -> bool:
    """True if `path` resolves (following symlinks) to `root` or somewhere beneath it."""
    return path.resolve().is_relative_to(root.resolve())


def ensure_within(path: Path, *roots: Path) -> Path:
    """Resolve `path` and raise UnsafePathError unless it lies inside one of `roots`."""
    resolved = path.resolve()
    if not any(resolved.is_relative_to(root.resolve()) for root in roots):
        raise UnsafePathError(f"{path} is outside the allowed directories")
    return resolved


def catalog_cache_path() -> Path:
    return data_dir() / "cache" / "filelist.json"
