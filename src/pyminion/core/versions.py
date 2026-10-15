"""Comparing add-on version strings, which follow no common scheme."""

import re

_NON_ALNUM = re.compile(r"[\W_]+")
_DIGITS = re.compile(r"\d+")


def _normalize(version: str) -> str:
    return _NON_ALNUM.sub("", version).casefold().removeprefix("v")


def _numbers(version: str) -> list[int]:
    return [int(n) for n in _DIGITS.findall(version)]


def versions_agree(local: str, catalog: str) -> bool:
    """True if two version strings name the same release, e.g. '9.01' and '9.1', or '2.0 r43'."""
    if not local or not catalog:
        return False
    if _normalize(local) == _normalize(catalog):
        return True
    local_numbers = _numbers(local)
    return bool(local_numbers) and local_numbers == _numbers(catalog)


def version_is_older(local: str, catalog: str) -> bool:
    """True if `local` is clearly older than `catalog`, comparing their numbers in order
    ('4.6.17' < '4.7', '2026.09.28' < '2026.10.14'). False when either has no numbers."""
    local_numbers, catalog_numbers = _numbers(local), _numbers(catalog)
    return bool(local_numbers and catalog_numbers) and local_numbers < catalog_numbers
