"""Download add-on zips into the archive folder, verifying their MD5."""

import hashlib
import hmac
import os
import tempfile
from pathlib import Path

import httpx

from pyminion.net import http
from pyminion.net.esoui import FileDetails
from pyminion.paths import ensure_within

MAX_ZIP_BYTES = 200 * 1024 * 1024


class ChecksumError(Exception):
    """The downloaded file doesn't match the MD5 ESOUI published for it."""


def archive_rel_path(details: FileDetails) -> str:
    """Archive location relative to the archive folder: <uid>/<release date>/<file name>.
    The release timestamp is used instead of the version string, which may contain anything."""
    return f"{details.uid}/{details.date_ms}/{details.file_name}"


def file_md5(path: Path) -> str:
    digest = hashlib.md5(usedforsecurity=False)
    with path.open("rb") as f:
        while chunk := f.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def download_zip(client: httpx.Client, details: FileDetails, archive_dir: Path) -> Path:
    dest = ensure_within(archive_dir / archive_rel_path(details), archive_dir)
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=dest.parent, prefix=".download-", suffix=".zip")
    tmp = Path(tmp_name)
    try:
        digest = hashlib.md5(usedforsecurity=False)
        with os.fdopen(fd, "wb") as f:

            def sink(chunk: bytes) -> None:
                digest.update(chunk)
                f.write(chunk)

            http.download(client, details.download_url, sink, max_bytes=MAX_ZIP_BYTES)
        if not hmac.compare_digest(digest.hexdigest(), details.md5):
            raise ChecksumError(f"download of {details.file_name} failed its checksum")
        os.replace(tmp, dest)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return dest


def delete_archived(archive_dir: Path, rel_path: str) -> None:
    """Delete an archived zip and any folders left empty above it (inside archive_dir only)."""
    path = ensure_within(archive_dir / rel_path, archive_dir)
    path.unlink(missing_ok=True)
    root = archive_dir.resolve()
    parent = path.parent
    while parent != root and parent.is_relative_to(root):
        try:
            parent.rmdir()
        except OSError:
            break
        parent = parent.parent
