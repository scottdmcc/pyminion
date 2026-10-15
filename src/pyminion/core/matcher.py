"""Match top-level AddOns folders to ESOUI catalog entries."""

import math
import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from enum import StrEnum

from pyminion.core.scanner import AddonFolder
from pyminion.core.versions import versions_agree
from pyminion.net.esoui import CatalogEntry

# The best candidate is accepted automatically when it beats the runner-up by at least this much.
AUTO_ACCEPT_MARGIN = 1.0

_NON_ALNUM = re.compile(r"[\W_]+")


class MatchStatus(StrEnum):
    MATCHED = "matched"
    AMBIGUOUS = "ambiguous"
    UNMATCHED = "unmatched"


@dataclass(frozen=True)
class Candidate:
    entry: CatalogEntry
    score: float


@dataclass(frozen=True)
class MatchResult:
    folder: AddonFolder
    status: MatchStatus
    candidates: tuple[Candidate, ...] = field(default=())  # best first

    @property
    def best(self) -> CatalogEntry | None:
        return self.candidates[0].entry if self.status is MatchStatus.MATCHED else None


def normalize(text: str) -> str:
    return _NON_ALNUM.sub("", text).casefold()


def build_dir_index(catalog: Iterable[CatalogEntry]) -> dict[str, list[CatalogEntry]]:
    index: dict[str, list[CatalogEntry]] = defaultdict(list)
    for entry in catalog:
        for dir_name in entry.dirs:
            index[dir_name].append(entry)
    return index


def score(folder: AddonFolder, entry: CatalogEntry, local_dirs: set[str]) -> float:
    """Higher is better. Only meaningful relative to other candidates for the same folder."""
    total = 2.0 * sum(d in local_dirs for d in entry.dirs) / len(entry.dirs)
    if entry.dirs == (folder.name,):
        total += 1.0  # the entry installs exactly this folder, not a bundle or patch on top of it
    manifest = folder.manifest
    if manifest is not None:
        title = normalize(manifest.title)
        if title:
            total += 2.0 * SequenceMatcher(None, title, normalize(entry.name)).ratio()
        author = normalize(manifest.author)
        entry_author = normalize(entry.author)
        if author and entry_author and entry_author in author:
            total += 2.0  # strong signal: patches and forks are usually by someone else
        if versions_agree(manifest.version, entry.version):
            total += 1.5
    return total + math.log10(entry.downloads + 1) / 100  # tie-breaker only


def match_folder(
    folder: AddonFolder, index: dict[str, list[CatalogEntry]], local_dirs: set[str]
) -> MatchResult:
    entries = index.get(folder.name, [])
    if not entries:
        return MatchResult(folder, MatchStatus.UNMATCHED)
    candidates = sorted(
        (Candidate(e, score(folder, e, local_dirs)) for e in entries),
        key=lambda c: c.score,
        reverse=True,
    )
    if len(candidates) == 1 or candidates[0].score - candidates[1].score >= AUTO_ACCEPT_MARGIN:
        return MatchResult(folder, MatchStatus.MATCHED, tuple(candidates))
    return MatchResult(folder, MatchStatus.AMBIGUOUS, tuple(candidates))


def match_folders(
    folders: Iterable[AddonFolder], catalog: Iterable[CatalogEntry]
) -> list[MatchResult]:
    folders = list(folders)
    index = build_dir_index(catalog)
    local_dirs = {f.name for f in folders}
    return [match_folder(f, index, local_dirs) for f in folders]
