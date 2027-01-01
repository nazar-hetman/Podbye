"""What Podbye thinks it is, and how Podbye says to remove it, are two things.

They used to be one "Recommendation: …" sentence, which quietly turned a
classification guess into a confident removal instruction. An application
detected from an executable marker is not the same claim as knowing the safe
way to remove it, and a reader cannot tell the two apart when they arrive in
one line.

Both halves already existed in the data — ``confidence_label`` grades the
detection (Verified / Strong / Likely / Uncertain) and ``actionability`` names
the method — so this splits the presentation rather than inventing a second
confidence system.
"""
import pytest

from PySide6.QtCore import QCoreApplication, QEvent

from app.models import finding_case
from app.screens.findings_dashboard import (
    CategoryDetailView, _detected_as_text, _detection_confidence_text,
    _why_lines,
)
from app.services import own_uninstaller, uninstall_lookup


def _entity(**over):
    base = {"path": "E:/Steam", "name": "Steam", "size": "160.1 GB",
            "size_bytes": 171 * 1024 ** 3, "risk": "Optional",
            "entity_type": "portable_app", "entity_type_label":
            "Portable Application", "category": "Applications",
            "file_count": 40_349, "folder_count": 4_344, "ai_status": "none",
            "confidence_label": "Strong", "actionability": "recycle"}
    base.update(over)
    return base


@pytest.fixture
def view(qapp):
    v = CategoryDetailView()
    v._app_index_cache = {}
    v.resize(1400, 800)
    yield v
    v.stop_background_work()
    v.close()
    v.setParent(None)
    v.deleteLater()
    qapp.processEvents()
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    qapp.processEvents()


# ── the two dimensions ────────────────────────────────────────────

def test_detection_says_what_it_is():
    assert _detected_as_text(_entity()) == "Portable Application"


# ── and the uncertainty survives to the screen ────────────────────

@pytest.mark.parametrize("label", ["Verified", "Strong", "Likely", "Uncertain"])
def test_the_existing_grading_reaches_the_user(label):
    graded = _detection_confidence_text(_entity(confidence_label=label))
    assert graded == label.upper()


def test_an_ungraded_entity_claims_no_confidence():
    assert _detection_confidence_text(_entity(confidence_label="")) == ""


def test_an_uncertain_detection_says_so_before_anything_else():
    """On a real scan a content-classified folder is graded Uncertain — pass 7
    sets confidence 0.4 — and that folder was 90 GB of model weights. The
    button stays; the first line of the reason is that Podbye does not know.
    """
    unsure = _entity(confidence_label="Uncertain", actionability="recycle")
    assert _why_lines(unsure)[0] == "Podbye has little to go by here."
    sure = _entity(confidence_label="Verified", actionability="recycle")
    assert "little to go by" not in " ".join(_why_lines(sure))


# ── a promoted loose file describes itself as a file ──────────────

def test_a_promoted_file_says_what_kind_of_file_it_is():
    """It came out of a "Documents Folder" bucket; it is a document."""
    entity = _entity(path=r"C:\Users\n\Downloads\report.pdf",
                     name="report.pdf", entity_type="document_folder",
                     entity_type_label="Documents Folder",
                     removable_file_paths=[r"C:\Users\n\Downloads\report.pdf"])
    assert _detected_as_text(entity) == "Documents"


# ── both are on screen, apart ─────────────────────────────────────

@pytest.mark.parametrize("uninstaller", ["", "E:/Steam/uninstall.exe"])
def test_the_inspector_shows_them_as_separate_rows(view, monkeypatch, uninstaller):
    # Set here, not read from this PC: it may have a real E:/Steam.
    monkeypatch.setattr(uninstall_lookup, "installed_entries", lambda: [])
    monkeypatch.setattr(finding_case, "own_uninstaller", lambda _path: uninstaller)
    # That one is real on some PCs, and then it is recognised.
    monkeypatch.setattr(own_uninstaller, "recognise", lambda *_: None)
    view.set_category("Applications", [_entity()])
    view._show_detail_sidebar(_entity())
    panel = view._right_sidebar.detail_widget

    assert panel._kind_lbl.text() == "Portable Application"
    assert panel._rec_status_lbl.text().startswith("Identified: strong")
    # The Why block gives the reason; the method is what the button says. A
    # program with an uninstaller of its own is not removed by its folder.
    assert panel._rec_text_lbl.text()
    assert panel._btn_recycle.isHidden() == bool(uninstaller)
    if not uninstaller:
        assert panel._btn_recycle.text() == "Remove program folder… · 171.0 GB"
