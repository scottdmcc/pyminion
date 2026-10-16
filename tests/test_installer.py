from pathlib import Path

import pytest
from conftest import addon_zip, make_zip, write_addon

from pyminion.core import installer
from pyminion.core.installer import (
    AddonsLockedError,
    InstallError,
    install_from_zip,
    recover_leftovers,
    remove_dirs,
)
from pyminion.core.safezip import UnsafeZipError


@pytest.fixture
def addons(tmp_path: Path) -> Path:
    path = tmp_path / "AddOns"
    path.mkdir()
    return path


def hidden(addons: Path) -> list[str]:
    return sorted(p.name for p in addons.iterdir() if p.name.startswith("."))


def test_clean_replace(tmp_path: Path, addons: Path) -> None:
    write_addon(addons, "Foo", Version="1.0")
    (addons / "Foo" / "old_only.lua").write_text("stale")
    write_addon(addons, "Other")
    contents = install_from_zip(addon_zip(tmp_path / "foo.zip", "Foo", "2.0"), addons)
    assert contents.top_dirs == ("Foo",)
    assert "## Version: 2.0" in (addons / "Foo" / "Foo.txt").read_text()
    assert not (addons / "Foo" / "old_only.lua").exists()  # clean replace, not overlay
    assert (addons / "Other").exists()
    assert hidden(addons) == []


def test_fresh_install(tmp_path: Path, addons: Path) -> None:
    install_from_zip(addon_zip(tmp_path / "foo.zip", "Foo", "1.0"), addons)
    assert (addons / "Foo" / "Foo.lua").exists()


def test_bad_zip_leaves_addons_untouched(tmp_path: Path, addons: Path) -> None:
    write_addon(addons, "Foo", Version="1.0")
    bad = make_zip(tmp_path / "bad.zip", {"Foo/a.lua": "x", "../evil.lua": "x"})
    with pytest.raises(UnsafeZipError):
        install_from_zip(bad, addons)
    assert "## Version: 1.0" in (addons / "Foo" / "Foo.txt").read_text()
    assert hidden(addons) == []


def test_locked_folder_rolls_back(
    tmp_path: Path, addons: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_addon(addons, "A", Version="1.0")
    write_addon(addons, "B", Version="1.0")
    zip_path = make_zip(
        tmp_path / "ab.zip",
        {"A/A.txt": "## Version: 2.0", "B/B.txt": "## Version: 2.0"},
    )
    real_rename = Path.rename

    def rename(self: Path, target: Path) -> Path:
        if self.name == "B" and self.parent == addons:
            raise PermissionError("in use")
        return real_rename(self, target)

    monkeypatch.setattr(Path, "rename", rename)
    with pytest.raises(AddonsLockedError):
        install_from_zip(zip_path, addons)
    monkeypatch.undo()
    assert "1.0" in (addons / "A" / "A.txt").read_text()  # A was moved aside, then restored
    assert "1.0" in (addons / "B" / "B.txt").read_text()
    assert hidden(addons) == []


def test_refuses_to_replace_symlink(tmp_path: Path, addons: Path) -> None:
    real = tmp_path / "dev" / "Foo"
    real.mkdir(parents=True)
    (addons / "Foo").symlink_to(real, target_is_directory=True)
    with pytest.raises(InstallError, match="symbolic link"):
        install_from_zip(addon_zip(tmp_path / "foo.zip", "Foo", "2.0"), addons)
    assert (addons / "Foo").is_symlink()


def test_remove_dirs(addons: Path) -> None:
    write_addon(addons, "A")
    write_addon(addons, "B")
    remove_dirs(addons, ["A", "Missing"])
    assert not (addons / "A").exists()
    assert (addons / "B").exists()
    assert hidden(addons) == []


@pytest.mark.parametrize("name", ["..", "../x", "SavedVariables", "", ".hidden"])
def test_remove_dirs_rejects_unsafe_names(addons: Path, name: str) -> None:
    with pytest.raises(InstallError):
        remove_dirs(addons, [name])


def test_remove_dirs_is_all_or_nothing(addons: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write_addon(addons, "A")
    write_addon(addons, "B")
    real_rename = Path.rename

    def rename(self: Path, target: Path) -> Path:
        if self.name == "B":
            raise PermissionError("in use")
        return real_rename(self, target)

    monkeypatch.setattr(Path, "rename", rename)
    with pytest.raises(AddonsLockedError):
        remove_dirs(addons, ["A", "B"])
    monkeypatch.undo()
    assert (addons / "A").exists()
    assert (addons / "B").exists()


def test_remove_does_not_follow_symlink(tmp_path: Path, addons: Path) -> None:
    precious = tmp_path / "precious"
    precious.mkdir()
    (precious / "keep.txt").write_text("x")
    (addons / "Link").symlink_to(precious, target_is_directory=True)
    with pytest.raises(InstallError):
        remove_dirs(addons, ["Link"])
    assert (precious / "keep.txt").exists()


def test_recover_leftovers(addons: Path) -> None:
    write_addon(addons, "Done")
    write_addon(addons, f".Done{installer.BACKUP_SUFFIX}")  # replacement in place: delete backup
    write_addon(addons, f".Lost{installer.BACKUP_SUFFIX}")  # replacement missing: restore
    (addons / f"{installer.STAGING_PREFIX}abc" / "X").mkdir(parents=True)
    recover_leftovers(addons)
    assert sorted(p.name for p in addons.iterdir()) == ["Done", "Lost"]
