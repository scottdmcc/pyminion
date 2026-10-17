"""Dependency analysis over the manifests found on disk.

A dependency is satisfied by any manifest with that name, standalone or embedded inside another
add-on's folder (see "Embedded libraries" in docs/ARCHITECTURE.md). Names compare
case-insensitively.
"""

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from pyminion.net.esoui import CatalogEntry


@dataclass(frozen=True)
class ProviderInfo:
    name: str
    addon_version: int | None
    top_dir: str
    embedded: bool
    is_library: bool

    def satisfies(self, name: str, min_version: int | None) -> bool:
        return self.name.casefold() == name.casefold() and (
            min_version is None or (self.addon_version or 0) >= min_version
        )


@dataclass(frozen=True)
class Requirement:
    top_dir: str  # top-level folder of the add-on that declares the dependency
    dependent: str  # manifest name that declares it
    name: str
    min_version: int | None
    optional: bool


class DepGraph:
    def __init__(
        self, providers: Iterable[ProviderInfo], requirements: Iterable[Requirement]
    ) -> None:
        self.providers = tuple(providers)
        self.requirements = tuple(requirements)
        self._by_name: dict[str, list[ProviderInfo]] = defaultdict(list)
        for provider in self.providers:
            self._by_name[provider.name.casefold()].append(provider)

    def providers_of(self, name: str) -> list[ProviderInfo]:
        return self._by_name.get(name.casefold(), [])

    def is_satisfied(self, req: Requirement) -> bool:
        return any(p.satisfies(req.name, req.min_version) for p in self.providers_of(req.name))

    def without(self, top_dirs: Iterable[str]) -> "DepGraph":
        """The graph after removing these top-level folders (their manifests and dependencies)."""
        gone = set(top_dirs)
        return DepGraph(
            (p for p in self.providers if p.top_dir not in gone),
            (r for r in self.requirements if r.top_dir not in gone),
        )

    def unsatisfied(self) -> set[Requirement]:
        """Required (not optional) dependencies that nothing on disk satisfies."""
        return {r for r in self.requirements if not r.optional and not self.is_satisfied(r)}

    def missing(self) -> dict[str, list[Requirement]]:
        """Required dependencies with no manifest of that name at all (not merely too old),
        keyed by the name as first written."""
        result: dict[str, list[Requirement]] = {}
        keys: dict[str, str] = {}
        for req in sorted(self.unsatisfied(), key=lambda r: (r.name.casefold(), r.top_dir)):
            if self.providers_of(req.name):
                continue
            key = keys.setdefault(req.name.casefold(), req.name)
            result.setdefault(key, []).append(req)
        return result


@dataclass(frozen=True)
class Broken:
    """A dependency that is satisfied now but wouldn't be after a removal."""

    requirement: Requirement
    removed_providers: tuple[ProviderInfo, ...]  # the copies being removed that satisfied it

    @property
    def embedded_only(self) -> bool:
        """Only copies bundled inside the removed add-ons satisfied it."""
        return all(p.embedded for p in self.removed_providers)


def broken_by_removal(graph: DepGraph, top_dirs: Iterable[str]) -> list[Broken]:
    """Required dependencies of the remaining add-ons that removing `top_dirs` would break."""
    gone = set(top_dirs)
    after = graph.without(gone)
    broken = []
    for req in after.requirements:
        if req.optional or not graph.is_satisfied(req) or after.is_satisfied(req):
            continue
        removed = tuple(
            p
            for p in graph.providers_of(req.name)
            if p.top_dir in gone and p.satisfies(req.name, req.min_version)
        )
        broken.append(Broken(req, removed))
    return sorted(broken, key=lambda b: (b.requirement.top_dir.casefold(), b.requirement.name))


def orphaned_libraries(graph: DepGraph, top_dirs: Iterable[str]) -> list[str]:
    """Standalone library folders that only the removed add-ons required (directly, or through
    other libraries that become orphaned too). Embedded copies go with their parent folder.

    Optional dependencies don't count either way: add-ons list libraries they merely integrate
    with under OptionalDependsOn (for load order), and work without them.
    """
    removed = set(top_dirs)
    orphans: list[str] = []
    while True:
        wanted = {
            r.name.casefold() for r in graph.requirements if r.top_dir in removed and not r.optional
        }
        candidates = sorted(
            {
                p.top_dir
                for p in graph.providers
                if not p.embedded
                and p.is_library
                and p.name.casefold() in wanted
                and p.top_dir not in removed
            },
            key=str.casefold,
        )
        found = []
        for top_dir in candidates:
            names = {p.name.casefold() for p in graph.providers if p.top_dir == top_dir}
            still_used = any(
                r.name.casefold() in names
                for r in graph.requirements
                if not r.optional and r.top_dir not in removed and r.top_dir != top_dir
            )
            if not still_used:
                found.append(top_dir)
        if not found:
            return orphans
        orphans.extend(found)
        removed.update(found)


def unused_libraries(graph: DepGraph, top_dirs: Iterable[str]) -> list[str]:
    """Those of `top_dirs` that are standalone libraries nothing else requires (optional
    dependencies don't count, as in `orphaned_libraries`)."""
    result = []
    for top_dir in top_dirs:
        names = {p.name.casefold() for p in graph.providers if p.top_dir == top_dir}
        if not names:
            continue
        used = any(
            r.name.casefold() in names
            for r in graph.requirements
            if not r.optional and r.top_dir != top_dir
        )
        if not used:
            result.append(top_dir)
    return result


def catalog_provider(catalog: Iterable[CatalogEntry], name: str) -> CatalogEntry | None:
    """The ESOUI add-on most likely to provide `name`: one that installs a folder of that name,
    preferring libraries, then single-folder downloads, then the most downloaded."""
    key = name.casefold()
    matches = [e for e in catalog if any(d.casefold() == key for d in e.dirs)]
    return min(
        matches, key=lambda e: (not e.is_library, len(e.dirs) != 1, -e.downloads), default=None
    )


@dataclass(frozen=True)
class MissingLibrary:
    name: str
    needed_by: tuple[str, ...]  # display names of the add-ons that need it
    entry: CatalogEntry | None  # where to get it on ESOUI, if found


def find_missing(
    graph: DepGraph,
    catalog: Iterable[CatalogEntry],
    display_names: Mapping[str, str],
    only: Iterable[str] | None = None,
) -> list[MissingLibrary]:
    """Required dependencies that aren't installed at all, with the ESOUI add-on to install.
    `only` limits the result to those names; `display_names` maps top-level folder -> name."""
    catalog = list(catalog)
    wanted = None if only is None else {n.casefold() for n in only}
    result = []
    for name, reqs in graph.missing().items():
        if wanted is not None and name.casefold() not in wanted:
            continue
        needed_by = tuple(dict.fromkeys(display_names.get(r.top_dir, r.top_dir) for r in reqs))
        result.append(MissingLibrary(name, needed_by, catalog_provider(catalog, name)))
    return result
