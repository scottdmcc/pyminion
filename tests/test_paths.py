from pathlib import Path

import pytest

from pyminion import paths


def test_data_dir_override(data_dir: Path) -> None:
    assert paths.data_dir() == data_dir.resolve()
    assert paths.database_path() == data_dir.resolve() / "pyminion.db"
    assert paths.default_archive_dir() == data_dir.resolve() / "archive"


def test_default_addons_dir_ends_with_eso_path() -> None:
    assert paths.default_addons_dir().parts[-3:] == ("Elder Scrolls Online", "live", "AddOns")


@pytest.mark.parametrize(
    "name",
    [
        "LibAddonMenu-2.0",
        "HarvestMap",
        "My Addon",
        "_lib",
        "a.b",
        "StopIt!",
        "Ravalox'QuestTracker",
        "Blood & Treasure",
        "CraftAutoLoot+Key",
        "Сирень",
    ],
)
def test_safe_dir_names(name: str) -> None:
    assert paths.is_safe_dir_name(name)


@pytest.mark.parametrize(
    "name",
    [
        "",
        ".",
        "..",
        ".hidden",
        "a/b",
        "a\\b",
        "../etc",
        "C:",
        "trailing.",
        "trailing ",
        "SavedVariables",
        "savedvariables",
        "CON",
        "con.txt",
        " leading",
        "a:b",
        "a|b",
        "a*b",
        'a"b',
        "a?b",
        "a<b",
        "tab\tname",
        "lpt1",
        "x" * 129,
        "nul\x00",
    ],
)
def test_unsafe_dir_names(name: str) -> None:
    assert not paths.is_safe_dir_name(name)


def test_ensure_within(tmp_path: Path) -> None:
    root = tmp_path / "root"
    (root / "sub").mkdir(parents=True)
    assert paths.ensure_within(root / "sub" / "file", root) == (root / "sub" / "file").resolve()
    with pytest.raises(paths.UnsafePathError):
        paths.ensure_within(root / ".." / "escape", root)


def test_ensure_within_rejects_symlink_escape(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (root / "link").symlink_to(outside, target_is_directory=True)
    assert not paths.is_within(root / "link" / "file", root)
    with pytest.raises(paths.UnsafePathError):
        paths.ensure_within(root / "link" / "file", root)
