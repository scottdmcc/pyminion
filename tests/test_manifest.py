from pathlib import Path

from conftest import write_addon

from pyminion.core.manifest import (
    Dependency,
    decode,
    find_manifest,
    parse_manifest,
    read_manifest,
    strip_markup,
)

SAMPLE = """﻿## Title: |cFF0000Harvest|rMap |t32:32:icon.dds|t
## Author: ziggr, |cff9b15Sharlikran|r
## Version: 7.5.9
## AddOnVersion: 070509
## IsLibrary: true
## DependsOn: LibAddonMenu-2.0>=43 LibPrice>=70530
## DependsOn: LibSets
## OptionalDependsOn: LibCustomMenu LibAddonMenu-2.0>=43
# a comment
main.lua
"""


def test_parse_manifest() -> None:
    m = parse_manifest("WritWorthy", SAMPLE.lstrip("﻿"))
    assert m.name == "WritWorthy"
    assert m.title == "HarvestMap"
    assert m.author == "ziggr, Sharlikran"
    assert m.version == "7.5.9"
    assert m.addon_version == 70509
    assert m.is_library
    assert m.depends_on == (
        Dependency("LibAddonMenu-2.0", 43),
        Dependency("LibPrice", 70530),
        Dependency("LibSets"),
    )
    assert m.optional_depends_on == (
        Dependency("LibCustomMenu"),
        Dependency("LibAddonMenu-2.0", 43),
    )


def test_missing_fields_default() -> None:
    m = parse_manifest("Bare", "main.lua\n")
    assert (m.title, m.author, m.version, m.addon_version, m.is_library) == (
        "Bare",
        "",
        "",
        None,
        False,
    )


def test_strip_markup() -> None:
    assert strip_markup("|c4B8BFEBandits|r  User Interface ") == "Bandits User Interface"


def test_decode_handles_bom_and_legacy_encodings() -> None:
    assert decode("﻿## Title: Café".encode()) == "## Title: Café"
    assert decode("## Title: Café".encode("cp1252")) == "## Title: Café"


def test_find_manifest_prefers_addon(tmp_path: Path) -> None:
    write_addon(tmp_path, "Foo", ".txt", Title="txt")
    write_addon(tmp_path, "Foo", ".addon", Title="addon")
    assert find_manifest(tmp_path / "Foo").suffix == ".addon"
    assert read_manifest(find_manifest(tmp_path / "Foo")).title == "addon"


def test_find_manifest_requires_matching_name(tmp_path: Path) -> None:
    (tmp_path / "Foo").mkdir()
    (tmp_path / "Foo" / "Other.txt").write_text("## Title: x")
    assert find_manifest(tmp_path / "Foo") is None


def test_platform_dependencies() -> None:
    text = (
        "## DependsOn: LibA\n"
        "## PCDependsOn: LibAddonMenu-2.0>=41\n"
        "## ConsoleDependsOn: LibHarvensAddonSettings>=20108\n"
        "## PCOptionalDependsOn: LibB\n"
        "## ConsoleOptionalDependsOn: LibC\n"
    )
    manifest = parse_manifest("X", text)
    assert [d.name for d in manifest.depends_on] == ["LibA", "LibAddonMenu-2.0"]
    assert manifest.depends_on[1].min_version == 41
    assert [d.name for d in manifest.optional_depends_on] == ["LibB"]
