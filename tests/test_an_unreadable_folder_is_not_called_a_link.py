"""A folder Podbye cannot fully read is refused as unreadable, not as a link.

Before Podbye recycles a whole folder it walks it, and any part it cannot read
makes it refuse: what it cannot see, it cannot verify. That refusal is right.
The reason was wrong. path_safety.contains_links() treated a read error in the
walk as "contains a link", and it runs before the check in
_protection_reason() that has its own "unreadable" reason, so that reason was
unreachable. A cache folder with one access-denied subfolder was refused with
"Contains a link or junction", and the user went looking for a link that does
not exist.

The refusal is unchanged: contains_links() still answers True for anything it
cannot read. Only the reason shown changes.
"""
import os

import pytest

from app.services import cleanup_engine as engine
from app.services import path_safety


@pytest.fixture
def folder(tmp_path):
    root = tmp_path / "cache"
    (root / "locked").mkdir(parents=True)
    (root / "open").mkdir()
    (root / "open" / "a.tmp").write_bytes(b"x")
    return root


@pytest.fixture
def access_denied(monkeypatch):
    """Make chosen folders refuse to be listed, the way an ACL does."""
    denied = set()
    real = os.scandir

    def scandir(path="."):
        if os.path.normcase(os.path.abspath(os.fspath(path))) in denied:
            raise PermissionError(13, "Access is denied", os.fspath(path))
        return real(path)

    monkeypatch.setattr(os, "scandir", scandir)
    return lambda path: denied.add(os.path.normcase(os.path.abspath(str(path))))


def test_an_unreadable_subfolder_is_refused_as_unreadable(folder, access_denied):
    access_denied(folder / "locked")
    assert engine._protection_reason(str(folder)) == "unreadable"
    assert engine._is_protected_for_delete(str(folder))
    assert engine.MANUAL_REVIEW_REASONS["unreadable"].startswith("Part of it could not be read")


def test_a_folder_that_cannot_be_listed_at_all_is_unreadable(folder, access_denied):
    access_denied(folder)
    assert engine._protection_reason(str(folder)) == "unreadable"


def test_a_real_link_is_still_called_a_link(folder, monkeypatch):
    real = path_safety.is_link_or_junction
    monkeypatch.setattr(path_safety, "is_link_or_junction",
                        lambda p, entry=None: os.path.basename(p) == "locked" or real(p, entry))
    assert engine._protection_reason(str(folder)) == "link"


def test_contains_links_still_fails_closed(folder, access_denied):
    access_denied(folder / "locked")
    assert path_safety.contains_links(str(folder)) is True


def test_a_readable_folder_without_links_is_still_allowed(folder):
    assert engine._protection_reason(str(folder)) == ""
    assert path_safety.contains_links(str(folder)) is False
