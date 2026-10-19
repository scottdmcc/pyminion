from pyminion.core.deps import (
    DepGraph,
    DepState,
    ProviderInfo,
    Requirement,
    broken_by_removal,
    catalog_provider,
    dependency_tree,
    find_missing,
    library_usage,
    orphaned_libraries,
    shadowed_libraries,
    unused_libraries,
)
from pyminion.net.esoui import CatalogEntry


def prov(name: str, top: str | None = None, version: int | None = None, library=True):
    return ProviderInfo(name, version, top or name, top is not None and top != name, library)


def req(top: str, name: str, min_version: int | None = None, optional=False):
    return Requirement(top, top, name, min_version, optional)


def entry(uid: int, name: str, dirs: tuple[str, ...], cat=53, downloads=10) -> CatalogEntry:
    return CatalogEntry(uid, name, "a", "1", 0, cat, "https://x", dirs, downloads, 0)


# The Extended Journal case: CharacterKnowledge bundles LibExtendedJournal; TraitBuddy needs it.
GRAPH = DepGraph(
    [
        prov("CharacterKnowledge", library=False),
        prov("LibExtendedJournal", "CharacterKnowledge", 205031),
        prov("TraitBuddy", library=False),
        prov("LibAddonMenu-2.0", version=40),
        prov("LibChatMessage"),
        prov("LibDebugLogger"),
    ],
    [
        req("CharacterKnowledge", "LibAddonMenu-2.0"),
        req("TraitBuddy", "LibExtendedJournal", 205000),
        req("TraitBuddy", "LibChatMessage"),
        req("LibChatMessage", "LibDebugLogger"),
        req("TraitBuddy", "LibGone", optional=True),
    ],
)


def test_embedded_copy_satisfies() -> None:
    assert GRAPH.unsatisfied() == set()
    too_new = req("TraitBuddy", "LibExtendedJournal", 300000)
    assert not GRAPH.is_satisfied(too_new)
    assert GRAPH.is_satisfied(req("X", "libextendedjournal"))  # case-insensitive


def test_missing_ignores_optional_and_outdated() -> None:
    graph = DepGraph(
        GRAPH.providers,
        [*GRAPH.requirements, req("TraitBuddy", "LibNew"), req("A", "LibAddonMenu-2.0", 99)],
    )
    assert list(graph.missing()) == ["LibNew"]
    assert len(graph.unsatisfied()) == 2


def test_broken_by_removal_embedded() -> None:
    broken = broken_by_removal(GRAPH, ["CharacterKnowledge"])
    assert [(b.requirement.top_dir, b.requirement.name) for b in broken] == [
        ("TraitBuddy", "LibExtendedJournal")
    ]
    assert broken[0].embedded_only
    assert broken[0].removed_providers[0].top_dir == "CharacterKnowledge"


def test_broken_by_removal_standalone() -> None:
    broken = broken_by_removal(GRAPH, ["LibAddonMenu-2.0"])
    assert [b.requirement.top_dir for b in broken] == ["CharacterKnowledge"]
    assert not broken[0].embedded_only
    assert broken_by_removal(GRAPH, ["TraitBuddy"]) == []


def test_orphaned_libraries_transitive() -> None:
    # Only TraitBuddy uses LibChatMessage, which is the only user of LibDebugLogger.
    assert orphaned_libraries(GRAPH, ["TraitBuddy"]) == ["LibChatMessage", "LibDebugLogger"]
    # Embedded copies (LibExtendedJournal) go with their folder and are never offered.
    assert orphaned_libraries(GRAPH, ["CharacterKnowledge"]) == ["LibAddonMenu-2.0"]
    # Removing a library orphans the libraries only it used.
    assert orphaned_libraries(GRAPH, ["LibChatMessage"]) == ["LibDebugLogger"]
    both = orphaned_libraries(GRAPH, ["CharacterKnowledge", "TraitBuddy"])
    assert both == ["LibAddonMenu-2.0", "LibChatMessage", "LibDebugLogger"]


def test_optional_dependencies_dont_keep_libraries() -> None:
    # BeamMeUp requires LibHarvensAddonSettings; LibAddonMenu only lists it as optional (for load
    # order), so removing BeamMeUp orphans it. Optional uses by the removed add-on don't count.
    graph = DepGraph(
        [
            prov("BeamMeUp", library=False),
            prov("LibHarvensAddonSettings"),
            prov("LibAddonMenu-2.0"),
            prov("LibSets"),
            prov("Other", library=False),
        ],
        [
            req("BeamMeUp", "LibHarvensAddonSettings", 20102),
            req("BeamMeUp", "LibAddonMenu-2.0"),
            req("BeamMeUp", "LibSets", optional=True),
            req("LibAddonMenu-2.0", "LibHarvensAddonSettings", optional=True),
            req("Other", "LibAddonMenu-2.0"),
        ],
    )
    assert orphaned_libraries(graph, ["BeamMeUp"]) == ["LibHarvensAddonSettings"]
    after = graph.without(["BeamMeUp"])
    assert unused_libraries(after, ["LibHarvensAddonSettings"]) == ["LibHarvensAddonSettings"]


def test_unused_libraries() -> None:
    graph = GRAPH.without(["TraitBuddy"])
    assert unused_libraries(graph, ["LibChatMessage", "LibAddonMenu-2.0", "Gone"]) == [
        "LibChatMessage"
    ]


def test_catalog_provider_prefers_standalone_library() -> None:
    catalog = [
        entry(1, "Bundle", ("Bundle", "LibX"), cat=1, downloads=1000),
        entry(2, "LibX patch", ("LibX",), cat=1, downloads=500),
        entry(3, "LibX", ("LibX",), downloads=5),
    ]
    assert catalog_provider(catalog, "libx").uid == 3
    assert catalog_provider(catalog, "Nope") is None


def test_find_missing() -> None:
    graph = DepGraph(GRAPH.providers, [req("TraitBuddy", "LibNew"), req("Other", "LibNew")])
    missing = find_missing(graph, [entry(5, "Lib New", ("LibNew",))], {"TraitBuddy": "Trait Buddy"})
    assert len(missing) == 1
    assert missing[0].needed_by == ("Other", "Trait Buddy")
    assert missing[0].entry.uid == 5
    assert find_missing(graph, [], {}, only=["Something"]) == []


# --- dependency tree ----------------------------------------------------------------------------

# Seen on the dev machine: CharacterKnowledge bundles a newer LibCharacterKnowledge than the
# standalone copy, and LibExtendedJournal, which has a dependency of its own.
TREE = DepGraph(
    [
        prov("CharacterKnowledge", library=False),
        prov("LibCharacterKnowledge", "CharacterKnowledge", 301020),
        prov("LibCharacterKnowledge", version=301010),
        prov("LibExtendedJournal", "CharacterKnowledge", 205031),
        prov("TraitBuddy", library=False),
        prov("LibAddonMenu-2.0", version=40),
        prov("LibA", version=1),
        prov("LibB", version=1),
        prov("LibSame", version=5),
        prov("LibSame", "TraitBuddy", 5),
    ],
    [
        req("CharacterKnowledge", "LibAddonMenu-2.0", 41),
        req("TraitBuddy", "LibCharacterKnowledge", 301000),
        req("TraitBuddy", "LibA"),
        req("TraitBuddy", "LibGone"),
        req("TraitBuddy", "LibOptional", optional=True),
        req("LibA", "LibB"),
        req("LibB", "LibA"),  # a cycle
        Requirement("CharacterKnowledge", "LibExtendedJournal", "LibAddonMenu-2.0", None, False),
    ],
)


def find(graph: DepGraph, name: str, top: str | None = None) -> ProviderInfo:
    return next(p for p in graph.providers if p.name == name and p.top_dir == (top or name))


def test_loaded_copy_is_highest_version() -> None:
    loaded = TREE.loaded("libcharacterknowledge")
    assert (loaded.top_dir, loaded.embedded) == ("CharacterKnowledge", True)
    assert TREE.loaded("LibSame").embedded is False  # a tie goes to the standalone copy
    assert TREE.loaded("Nothing") is None


def test_dependency_tree() -> None:
    nodes = dependency_tree(TREE, find(TREE, "TraitBuddy"))
    by_name = {n.requirement.name: n for n in nodes}
    assert [n.requirement.name for n in nodes] == [
        "LibA",
        "LibCharacterKnowledge",
        "LibGone",
        "LibOptional",  # optional ones last
    ]
    lck = by_name["LibCharacterKnowledge"]
    assert lck.state is DepState.OK and lck.provider.top_dir == "CharacterKnowledge"
    assert by_name["LibGone"].state is DepState.MISSING and by_name["LibGone"].problem
    optional = by_name["LibOptional"]
    assert optional.state is DepState.MISSING and not optional.problem
    lib_a = by_name["LibA"]
    (lib_b,) = lib_a.children
    (back_to_a,) = lib_b.children
    assert back_to_a.circular and back_to_a.children == ()
    assert not lib_a.has_problem()

    (lam,) = dependency_tree(TREE, find(TREE, "CharacterKnowledge"))
    assert lam.state is DepState.TOO_OLD and lam.has_problem()
    # A bundled manifest has its own dependencies.
    (ej,) = dependency_tree(TREE, find(TREE, "LibExtendedJournal", "CharacterKnowledge"))
    assert ej.requirement.name == "LibAddonMenu-2.0"


def test_shadowed_libraries() -> None:
    shadowed = {s.standalone.name: s for s in shadowed_libraries(TREE)}
    assert set(shadowed) == {"LibCharacterKnowledge", "LibSame"}
    lck = shadowed["LibCharacterKnowledge"]
    assert lck.bundled.addon_version == 301020 and not lck.same_version
    assert shadowed["LibSame"].same_version


def test_library_usage() -> None:
    usage = {u.name: u for u in library_usage(TREE)}
    assert "LibOptional" not in usage  # optional and not installed: not worth listing
    assert usage["LibGone"].missing
    lck = usage["LibCharacterKnowledge"]
    assert [p.embedded for p in lck.providers] == [False, True]  # standalone first
    assert lck.loaded.embedded
    assert [r.top_dir for r in lck.required_by] == ["TraitBuddy"]
    lam = usage["LibAddonMenu-2.0"]
    assert {r.dependent for r in lam.required_by} == {"CharacterKnowledge", "LibExtendedJournal"}
    assert not usage["LibSame"].required_by
    # A module requiring its own add-on (HarvestMap's modules do) doesn't make it a library.
    inside = DepGraph(
        [prov("HarvestMap", library=False), prov("HarvestMapAD", "HarvestMap", library=False)],
        [Requirement("HarvestMap", "HarvestMapAD", "HarvestMap", None, False)],
    )
    assert library_usage(inside) == []
