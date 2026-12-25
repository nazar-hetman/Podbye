"""No test, and nothing a test leaves behind, may write to the user's profile.

Late cleanup signals once saved fixture records into the real History because
the profile was redirected only while each test ran. The whole test process
now uses a throwaway profile.
"""
import os
import tempfile


def test_profile_points_at_a_throwaway_directory():
    temp = os.path.normcase(os.path.realpath(tempfile.gettempdir()))
    for name in ("APPDATA", "LOCALAPPDATA"):
        value = os.path.normcase(os.path.realpath(os.environ[name]))
        assert value.startswith(temp), f"{name} is not a temporary directory: {value}"


def test_the_session_fallback_is_also_temporary(monkeypatch):
    # What remains once a test's own redirect is undone.
    monkeypatch.undo()
    root = os.path.normcase(os.path.realpath(os.environ["APPDATA"]))
    assert "podbye-test-profile-" in root


def test_no_test_leaves_a_temporary_folder_behind():
    """tmp_path is cleaned up by pytest; tempfile.mkdtemp() by nobody.

    Two modules used it without removing anything, and 28 folders a run piled
    up in the developer's Temp until a scan listed them as findings.
    """
    here = os.path.dirname(__file__)
    left = []
    for name in sorted(os.listdir(here)):
        if name.startswith("test_") and name.endswith(".py"):
            with open(os.path.join(here, name), encoding="utf-8") as handle:
                source = handle.read()
            if "mkdtemp" + "(" in source and "rmtree(" not in source:
                left.append(name)
    assert left == []
