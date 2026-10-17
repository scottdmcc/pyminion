from pyminion.core.deps import (
    DepGraph,
    ProviderInfo,
    Requirement,
    broken_by_removal,
    catalog_provider,
    find_missing,
    orphaned_libraries,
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
