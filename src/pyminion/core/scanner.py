"""Scan the AddOns folder for top-level add-on folders and every manifest inside them."""

import logging
import os
from dataclasses import dataclass
from pathlib import Path

from pyminion.core.manifest import Manifest, find_manifest, read_manifest
from pyminion.paths import is_safe_dir_name

log = logging.getLogger(__name__)

MAX_NESTED_DEPTH = 3  # levels below a top-level folder searched for embedded add-ons
MAX_DIRS_PER_FOLDER = 2000


@dataclass(frozen=True)
class Provider:
    """A manifest found on disk; nested ones are add-ons/libraries embedded in another add-on."""

    rel_path: str  # folder relative to AddOns, '/'-separated
    top_dir: str
    manifest: Manifest

    @property
    def embedded(self) -> bool:
        return "/" in self.rel_path


@dataclass(frozen=True)
class AddonFolder:
    name: str
    manifest: Manifest | None  # None: ESO won't load this folder as an add-on
    providers: tuple[Provider, ...]


def scan_addons(addons_dir: Path) -> list[AddonFolder]:
    """Top-level folders in `addons_dir`, sorted by name. Symlinks and unsafe names are skipped."""
    folders = []
    try:
        entries = sorted(os.scandir(addons_dir), key=lambda e: e.name.casefold())
    except FileNotFoundError:
        return []
    for entry in entries:
        if entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
            continue
        if not is_safe_dir_name(entry.name):
            log.info("Skipping folder with unsupported name: %r", entry.name)
            continue
        providers = _scan_folder(Path(entry.path), entry.name)
        top = next((p.manifest for p in providers if p.rel_path == entry.name), None)
        folders.append(AddonFolder(entry.name, top, tuple(providers)))
    return folders


def _scan_folder(top: Path, top_name: str) -> list[Provider]:
    providers = []
    queue: list[tuple[Path, str, int]] = [(top, top_name, 0)]
    visited = 0
    while queue and visited < MAX_DIRS_PER_FOLDER:
        folder, rel_path, depth = queue.pop(0)
        visited += 1
        manifest_path = find_manifest(folder)
        if manifest_path is not None:
            try:
                manifest = read_manifest(manifest_path)
            except OSError as exc:
                log.warning("Could not read %s: %s", manifest_path, exc)
            else:
                providers.append(Provider(rel_path, top_name, manifest))
        if depth >= MAX_NESTED_DEPTH:
            continue
        try:
            children = sorted(os.scandir(folder), key=lambda e: e.name)
        except OSError:
            continue
        for child in children:
            if child.is_dir(follow_symlinks=False) and not child.name.startswith("."):
                queue.append((Path(child.path), f"{rel_path}/{child.name}", depth + 1))
    if queue:
        log.warning("Stopped scanning %s after %d folders", top_name, MAX_DIRS_PER_FOLDER)
    return providers
