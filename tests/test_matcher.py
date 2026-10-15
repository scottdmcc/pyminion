from pyminion.core.manifest import Manifest
from pyminion.core.matcher import MatchStatus, match_folders
from pyminion.core.scanner import AddonFolder
from pyminion.net.esoui import CatalogEntry


def entry(uid: int, name: str, dirs: tuple[str, ...], author="a", version="1.0", downloads=10):
    return CatalogEntry(uid, name, author, version, 0, 1, f"https://x/{uid}", dirs, downloads, 0)


def folder(name: str, title="", author="", version="") -> AddonFolder:
    return AddonFolder(name, Manifest(name, title or name, author, version), ())


def test_single_candidate_matches() -> None:
    [result] = match_folders([folder("LibA")], [entry(1, "LibA", ("LibA",))])
    assert result.status is MatchStatus.MATCHED
    assert result.best.uid == 1


def test_unmatched() -> None:
    [result] = match_folders([folder("Mine")], [entry(1, "LibA", ("LibA",))])
    assert result.status is MatchStatus.UNMATCHED
    assert result.best is None


def test_real_addon_beats_patch_by_author() -> None:
    catalog = [
        entry(1, "MiniMap by Fyrakin", ("MiniMap",), author="Masteroshi430", version="2.0"),
        entry(2, "PL Patch for MiniMap by Fyrakin", ("MiniMap",), author="Emiru"),
        entry(3, "MiniMap_jpFix", ("MiniMap",), author="2ch"),
    ]
    local = folder("MiniMap", "MiniMap by Fyrakin", "Fyrakin, @Masteroshi430", "1.9")
    [result] = match_folders([local], catalog)
    assert result.status is MatchStatus.MATCHED
    assert result.best.uid == 1


def test_bundle_loses_to_standalone() -> None:
    catalog = [
        entry(7, "LibAddonMenu-2.0", ("LibAddonMenu-2.0",)),
        entry(9, "TeamFormation", ("TeamFormation", "LibAddonMenu-2.0")),
    ]
    [result] = match_folders([folder("LibAddonMenu-2.0")], catalog)
    assert result.best.uid == 7


def test_indistinguishable_candidates_are_ambiguous() -> None:
    catalog = [entry(1, "Thing", ("Thing",)), entry(2, "Thing", ("Thing",))]
    [result] = match_folders([folder("Thing", author="nobody")], catalog)
    assert result.status is MatchStatus.AMBIGUOUS
    assert {c.entry.uid for c in result.candidates} == {1, 2}
