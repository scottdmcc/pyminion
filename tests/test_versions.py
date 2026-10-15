import pytest

from pyminion.core.versions import version_is_older, versions_agree


@pytest.mark.parametrize(
    ("local", "catalog", "agree"),
    [
        ("2.0 r43", "2.0 r43", True),
        ("v1.2", "1.2", True),
        ("9.01", "9.1", True),
        ("1.5.1", "1.5.2", False),
        ("", "1.0", False),
        ("2026.09.28", "2026.10.14", False),
    ],
)
def test_versions_agree(local: str, catalog: str, agree: bool) -> None:
    assert versions_agree(local, catalog) is agree


@pytest.mark.parametrize(
    ("local", "catalog", "older"),
    [
        ("4.6.17", "4.7", True),
        ("42.0", "42.1", True),
        ("2026.09.28", "2026.10.14", True),
        ("1.1 r39", "1.1 r40", True),
        ("4.7", "4.6.17", False),
        ("1.0", "1.0", False),
        ("", "3.16.12", False),
        ("beta", "1.0", False),
    ],
)
def test_version_is_older(local: str, catalog: str, older: bool) -> None:
    assert version_is_older(local, catalog) is older
