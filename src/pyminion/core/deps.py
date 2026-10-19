"""Dependency analysis over the manifests found on disk.

A dependency is satisfied by any manifest with that name, standalone or embedded inside another
add-on's folder (see "Embedded libraries" in docs/ARCHITECTURE.md). Names compare
case-insensitively.
"""

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum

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
        self._by_dependent: dict[tuple[str, str], list[Requirement]] = defaultdict(list)
        for req in self.requirements:
            self._by_dependent[(req.top_dir, req.dependent.casefold())].append(req)

    def providers_of(self, name: str) -> list[ProviderInfo]:
        return self._by_name.get(name.casefold(), [])

    def requirements_of(self, provider: ProviderInfo) -> list[Requirement]:
        """The dependencies declared by this manifest."""
        return self._by_dependent.get((provider.top_dir, provider.name.casefold()), [])

    def loaded(self, name: str) -> ProviderInfo | None:
        """The copy of `name` ESO loads: the highest AddOnVersion (standalone on a tie)."""
        return max(
            self.providers_of(name),
            key=lambda p: (p.addon_version or 0, not p.embedded),
            default=None,
        )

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


# --- dependency tree (informational) ------------------------------------------------------------


class DepState(StrEnum):
    OK = "ok"
    TOO_OLD = "too old"
    MISSING = "missing"


@dataclass(frozen=True)
class DepNode:
    """One dependency in the tree: what's required, which copy satisfies it, and that copy's own
    dependencies."""

    requirement: Requirement
    state: DepState
    provider: ProviderInfo | None  # the copy ESO loads, if any is installed
    children: tuple["DepNode", ...] = ()
    circular: bool = False  # the provider is already further up this branch

    @property
    def problem(self) -> bool:
        return not self.requirement.optional and self.state is not DepState.OK

    def has_problem(self) -> bool:
        return self.problem or any(child.has_problem() for child in self.children)


def resolve(graph: DepGraph, req: Requirement) -> tuple[DepState, ProviderInfo | None]:
    provider = graph.loaded(req.name)
    if provider is None:
        return DepState.MISSING, None
    if provider.satisfies(req.name, req.min_version):
        return DepState.OK, provider
    return DepState.TOO_OLD, provider


def dependency_tree(graph: DepGraph, provider: ProviderInfo, max_depth: int = 8) -> list[DepNode]:
    """The dependencies of one manifest, each expanded into its own, required ones first."""

    def build(of: ProviderInfo, seen: frozenset[str], depth: int) -> tuple[DepNode, ...]:
        nodes = []
        reqs = sorted(graph.requirements_of(of), key=lambda r: (r.optional, r.name.casefold()))
        for req in reqs:
            state, found = resolve(graph, req)
            circular = found is not None and found.name.casefold() in seen
            children: tuple[DepNode, ...] = ()
            if found is not None and not circular and depth < max_depth:
                children = build(found, seen | {found.name.casefold()}, depth + 1)
            nodes.append(DepNode(req, state, found, children, circular))
        return tuple(nodes)

    return list(build(provider, frozenset({provider.name.casefold()}), 1))


@dataclass(frozen=True)
class Shadowed:
    """A standalone library that a copy bundled in another add-on outranks or duplicates."""

    standalone: ProviderInfo
    bundled: ProviderInfo  # the newest bundled copy
    same_version: bool  # True: a duplicate; False: the bundled copy is newer, so ESO loads it


def shadowed_libraries(graph: DepGraph) -> list[Shadowed]:
    """Standalone libraries with an equal or newer copy bundled elsewhere. Never acted on: the
    standalone copy is still needed if the add-on carrying the bundled copy is removed."""
    result = []
    for p in graph.providers:
        if p.embedded or not p.is_library or p.addon_version is None:
            continue
        bundled = [q for q in graph.providers_of(p.name) if q.embedded and q.addon_version]
        newest = max(bundled, key=lambda q: q.addon_version or 0, default=None)
        if newest is not None and (newest.addon_version or 0) >= p.addon_version:
            result.append(Shadowed(p, newest, newest.addon_version == p.addon_version))
    return sorted(result, key=lambda s: s.standalone.name.casefold())


@dataclass(frozen=True)
class LibraryUsage:
    name: str
    providers: tuple[ProviderInfo, ...]  # every installed copy, standalone first
    loaded: ProviderInfo | None
    required_by: tuple[Requirement, ...]
    optional_for: tuple[Requirement, ...]

    @property
    def missing(self) -> bool:
        return not self.providers and bool(self.required_by)


def library_usage(graph: DepGraph) -> list[LibraryUsage]:
    """Every installed library, plus anything another add-on requires, with what depends on it.
    (An add-on's modules requiring the add-on itself, as HarvestMap's do, don't list it.)"""
    names: dict[str, str] = {}
    for p in graph.providers:
        if p.is_library:
            names.setdefault(p.name.casefold(), p.name)
    for r in graph.requirements:
        inside = any(p.top_dir == r.top_dir for p in graph.providers_of(r.name))
        if not r.optional and not inside:
            names.setdefault(r.name.casefold(), r.name)
    users: dict[str, list[Requirement]] = defaultdict(list)
    for r in graph.requirements:
        users[r.name.casefold()].append(r)
    result = []
    for key, name in names.items():
        reqs = sorted(users.get(key, []), key=lambda r: (r.top_dir.casefold(), r.dependent))
        result.append(
            LibraryUsage(
                name,
                tuple(sorted(graph.providers_of(name), key=lambda p: (p.embedded, p.top_dir))),
                graph.loaded(name),
                tuple(r for r in reqs if not r.optional),
                tuple(r for r in reqs if r.optional),
            )
        )
    return sorted(result, key=lambda u: u.name.casefold())
