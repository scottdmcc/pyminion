import zipfile
from pathlib import Path

import pytest
from conftest import make_zip

from pyminion.core import safezip
from pyminion.core.safezip import UnsafeZipError, extract_zip, read_contents


def test_extracts_folders_and_skips_junk(tmp_path: Path) -> None:
    zip_path = make_zip(
        tmp_path / "a.zip",
        {
            "Addon/": b"",
            "Addon/Addon.txt": "## Title: A",
            "Addon/libs/Lib/Lib.lua": "x",
            "Addon/.DS_Store": "junk",
            "__MACOSX/Addon/._Addon.txt": "junk",
            "README.txt": "loose file",
            "Addon/StopIt!.lua": "ok",
        },
    )
    dest = tmp_path / "out"
    dest.mkdir()
    contents = extract_zip(zip_path, dest)
    assert contents.top_dirs == ("Addon",)
    assert (dest / "Addon" / "libs" / "Lib" / "Lib.lua").read_text() == "x"
    assert (dest / "Addon" / "StopIt!.lua").exists()
    assert not (dest / "Addon" / ".DS_Store").exists()
    assert not (dest / "__MACOSX").exists()
    assert not (dest / "README.txt").exists()
    assert set(contents.skipped) == {
        "Addon/.DS_Store",
        "__MACOSX/Addon/._Addon.txt",
        "README.txt",
    }


def test_backslash_names_are_normalized(tmp_path: Path) -> None:
    zip_path = make_zip(tmp_path / "a.zip", {"Addon\\sub\\file.lua": "x"})
    dest = tmp_path / "out"
    dest.mkdir()
    extract_zip(zip_path, dest)
    assert (dest / "Addon" / "sub" / "file.lua").exists()


@pytest.mark.parametrize(
    "name",
    [
        "../evil.lua",
        "Addon/../../evil.lua",
        "/etc/evil",
        "C:/evil.lua",
        "C:evil.lua",
        "Addon\\..\\..\\evil.lua",
        "Addon/con.lua",
        "Addon/a:b.lua",
        "SavedVariables/x.lua",
    ],
)
def test_rejects_unsafe_names(tmp_path: Path, name: str) -> None:
    zip_path = make_zip(tmp_path / "a.zip", {name: "x"})
    dest = tmp_path / "out"
    dest.mkdir()
    with pytest.raises(UnsafeZipError):
        extract_zip(zip_path, dest)
    assert not any(dest.iterdir())
    assert not (tmp_path / "evil.lua").exists()


def test_rejects_symlinks(tmp_path: Path) -> None:
    zip_path = make_zip(tmp_path / "a.zip", {"Addon/a.lua": "x"}, links={"Addon/link": "/etc"})
    with pytest.raises(UnsafeZipError, match="link"):
        read_contents(zip_path)


def test_rejects_case_insensitive_duplicates(tmp_path: Path) -> None:
    zip_path = tmp_path / "a.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("Addon/File.lua", "1")
        zf.writestr("Addon/file.lua", "2")
    with pytest.raises(UnsafeZipError, match="duplicate"):
        read_contents(zip_path)


def test_rejects_zip_bomb(tmp_path: Path) -> None:
    zip_path = make_zip(tmp_path / "a.zip", {"Addon/zeros.bin": b"\0" * (5 * 1024 * 1024)})
    with pytest.raises(UnsafeZipError, match="ratio"):
        read_contents(zip_path)


def test_rejects_too_large(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(safezip, "MAX_TOTAL_BYTES", 10)
    zip_path = make_zip(tmp_path / "a.zip", {"Addon/a.lua": "x" * 20})
    with pytest.raises(UnsafeZipError, match="size limit"):
        read_contents(zip_path)


def test_rejects_too_many_entries(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(safezip, "MAX_ENTRIES", 2)
    zip_path = make_zip(tmp_path / "a.zip", {f"Addon/{i}.lua": "x" for i in range(3)})
    with pytest.raises(UnsafeZipError, match="entries"):
        read_contents(zip_path)


def test_rejects_data_larger_than_header(tmp_path: Path) -> None:
    zip_path = make_zip(tmp_path / "a.zip", {"Addon/a.lua": "x" * 1000})
    data = bytearray(zip_path.read_bytes())
    # Shrink the declared uncompressed size in the central directory header to 10 bytes.
    central = data.rfind(b"PK\x01\x02")
    data[central + 24 : central + 28] = (10).to_bytes(4, "little")
    zip_path.write_bytes(bytes(data))
    dest = tmp_path / "out"
    dest.mkdir()
    with pytest.raises(UnsafeZipError):
        extract_zip(zip_path, dest)


def test_rejects_non_zip(tmp_path: Path) -> None:
    path = tmp_path / "a.zip"
    path.write_bytes(b"<html>not a zip</html>")
    with pytest.raises(UnsafeZipError, match="not a valid zip"):
        read_contents(path)


def test_requires_empty_destination(tmp_path: Path) -> None:
    zip_path = make_zip(tmp_path / "a.zip", {"Addon/a.lua": "x"})
    dest = tmp_path / "out"
    dest.mkdir()
    (dest / "existing").write_text("x")
    with pytest.raises(UnsafeZipError, match="not empty"):
        extract_zip(zip_path, dest)
