"""Parse ESO add-on manifests (`Name.addon` / `Name.txt`)."""

import re
from dataclasses import dataclass
from pathlib import Path

MANIFEST_EXTENSIONS = (".addon", ".txt")  # .addon takes precedence when both exist
MAX_MANIFEST_BYTES = 256 * 1024

_DIRECTIVE = re.compile(r"##\s*([A-Za-z]+)\s*:(.*)")
_DEPENDENCY = re.compile(r"([^\s<>=]+)(?:>=(\d+))?")
# |cRRGGBB starts a color, |r ends it, |t...|t embeds a texture.
_MARKUP = re.compile(r"\|c[0-9A-Fa-f]{6}|\|r|\|t[^|]*\|t")


@dataclass(frozen=True)
class Dependency:
    name: str
    min_version: int | None = None


@dataclass(frozen=True)
class Manifest:
    name: str  # manifest base name, which ESO uses as the add-on's identity
    title: str = ""
    author: str = ""
    version: str = ""
    addon_version: int | None = None
    is_library: bool = False
    depends_on: tuple[Dependency, ...] = ()
    optional_depends_on: tuple[Dependency, ...] = ()


def strip_markup(text: str) -> str:
    return " ".join(_MARKUP.sub("", text).split())


def find_manifest(folder: Path) -> Path | None:
    """The manifest for `folder`: a file named after the folder with a manifest extension."""
    for ext in MANIFEST_EXTENSIONS:
        candidate = folder / f"{folder.name}{ext}"
        if candidate.is_file() and not candidate.is_symlink():
            return candidate
    return None


def decode(data: bytes) -> str:
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


def parse_dependencies(value: str) -> tuple[Dependency, ...]:
    deps = []
    for token in value.split():
        match = _DEPENDENCY.fullmatch(token)
        if match:
            version = match.group(2)
            deps.append(Dependency(match.group(1), int(version) if version else None))
    return tuple(deps)


def parse_manifest(name: str, text: str) -> Manifest:
    fields: dict[str, str] = {}
    depends: list[Dependency] = []
    optional: list[Dependency] = []
    for line in text.splitlines():
        match = _DIRECTIVE.match(line.strip())
        if not match:
            continue
        key, value = match.group(1).lower(), match.group(2).strip()
        # Since Update 45 dependencies can be per platform: PCDependsOn applies to us (macOS,
        # Windows and Linux all run the PC client); ConsoleDependsOn and friends don't.
        if key in ("dependson", "pcdependson"):
            depends.extend(parse_dependencies(value))
        elif key in ("optionaldependson", "pcoptionaldependson"):
            optional.extend(parse_dependencies(value))
        else:
            fields.setdefault(key, value)
    addon_version = fields.get("addonversion", "")
    return Manifest(
        name=name,
        title=strip_markup(fields.get("title", "")) or name,
        author=strip_markup(fields.get("author", "")),
        version=strip_markup(fields.get("version", "")),
        addon_version=int(addon_version) if addon_version.isdigit() else None,
        is_library=fields.get("islibrary", "").lower() == "true",
        depends_on=tuple(dict.fromkeys(depends)),
        optional_depends_on=tuple(dict.fromkeys(optional)),
    )


def read_manifest(path: Path) -> Manifest:
    with path.open("rb") as f:
        data = f.read(MAX_MANIFEST_BYTES)
    return parse_manifest(path.stem, decode(data))
