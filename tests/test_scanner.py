from pathlib import Path

from conftest import write_addon

from pyminion.core.scanner import MAX_NESTED_DEPTH, scan_addons


def test_scan_finds_top_level_and_embedded(tmp_path: Path) -> None:
    write_addon(tmp_path, "CharacterKnowledge", ".addon", Version="3.1.3")
    write_addon(tmp_path, "CharacterKnowledge/LibExtendedJournal", ".addon", AddOnVersion="205031")
    write_addon(tmp_path, "LibAddonMenu-2.0", Version="2.0 r43")
    (tmp_path / "NoManifest").mkdir()

    folders = {f.name: f for f in scan_addons(tmp_path)}
    assert set(folders) == {"CharacterKnowledge", "LibAddonMenu-2.0", "NoManifest"}
    ck = folders["CharacterKnowledge"]
    assert ck.manifest.version == "3.1.3"
    assert [(p.rel_path, p.embedded) for p in ck.providers] == [
        ("CharacterKnowledge", False),
        ("CharacterKnowledge/LibExtendedJournal", True),
    ]
    assert ck.providers[1].manifest.addon_version == 205031
    assert folders["NoManifest"].manifest is None
    assert folders["NoManifest"].providers == ()


def test_scan_depth_limit(tmp_path: Path) -> None:
    deep = "Top/" + "/".join(f"d{i}" for i in range(1, MAX_NESTED_DEPTH + 2))
    write_addon(tmp_path, "Top/a/b/Ok")
    write_addon(tmp_path, deep)
    paths = [p.rel_path for p in scan_addons(tmp_path)[0].providers]
    assert "Top/a/b/Ok" in paths
    assert deep not in paths


def test_scan_skips_symlinks_hidden_and_unsafe(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    write_addon(outside, "Evil")
    addons = tmp_path / "AddOns"
    write_addon(addons, "Real")
    (addons / "Linked").symlink_to(outside / "Evil", target_is_directory=True)
    write_addon(addons, ".Real.pyminion-old")
    write_addon(addons, "Real/nested_link_parent")
    (addons / "Real" / "escape").symlink_to(outside, target_is_directory=True)

    folders = scan_addons(addons)
    assert [f.name for f in folders] == ["Real"]
    assert all("escape" not in p.rel_path for p in folders[0].providers)


def test_scan_missing_dir(tmp_path: Path) -> None:
    assert scan_addons(tmp_path / "nope") == []
