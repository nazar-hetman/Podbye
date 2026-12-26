"""Saved scans from classifier 3 are brought up to date without a rescan.

Version 4 added one rule (entity_detector.install_location_risk): nothing in
Windows, ProgramData, an install root or the global npm folder is Safe or
Optional. It is decided by a row's path and the verdict it already had, both of
which a session saves, so a restored version-3 session is re-judged in place.
The proof here is equivalence: the same tree classified by the version-3 rules,
saved and restored, must come out exactly as a live version-4 scan does.
Older versions differ by rules that read folder contents and still need a scan.
"""
import copy
import json
import time

import pytest

from app.models import finding
from app.models.reasons import translate_reason
from app.services import cloud_detector, entity_detector
from app.services.entity_detector import CLASSIFIER_VERSION, detect_entities
from app.state.result_freshness import (
    OUTDATED, USABLE, cleanup_gate, saved_results_need_rescan)
from app.state.scan_state import ScanState
from tests.treebuild import mkdir, mkfile

MB = 1024 * 1024
OLD = time.time() - 6 * 365 * 86400
CLOUD_ROOT = "c:/program files/labelapp"


def _tree():
    f = [mkdir("C:/Program Files"), mkdir("C:/ProgramData"), mkdir("C:/Windows"),
         mkdir("C:/Users"), mkdir("C:/Users/n"), mkdir("C:/Users/n/AppData"),
         mkdir("C:/Users/n/AppData/Local"), mkdir("C:/Users/n/AppData/Roaming")]

    def folder(path, names, size=2 * MB, mtime=None):
        parts = path.split("/")
        for i in range(2, len(parts) + 1):
            p = "/".join(parts[:i])
            if not any(x.path == p for x in f):
                f.append(mkdir(p, mtime))
        f.extend(mkfile(f"{path}/{n}", size, mtime) for n in names)

    nm = ["package.json", "index.js", "lib.js", "util.js"]
    folder("C:/Program Files/LabelApp/resources/node_modules/left-pad", nm)
    folder("C:/Program Files/LabelApp/resources/node_modules/react", nm)
    folder("C:/ProgramData/Vendor/Logs", [f"app{i}.log" for i in range(8)])
    folder("C:/ProgramData/Old/Cache", [f"c{i}.bin" for i in range(8)], mtime=OLD)
    folder("C:/Windows/Logs/CBS", [f"cbs{i}.log" for i in range(8)], mtime=OLD)
    folder("C:/Users/n/AppData/Roaming/npm/node_modules/typescript", nm, mtime=OLD)
    folder("C:/Users/n/AppData/Roaming/npm/node_modules/eslint", nm, mtime=OLD)
    folder("C:/Users/n/AppData/Local/Temp", [f"t{i}.tmp" for i in range(8)])
    folder("C:/Users/n/AppData/Local/Vendor/Cache", [f"c{i}.bin" for i in range(8)])
    return f


def _classify(monkeypatch, *, version):
    """Findings and entities as the classifier of *version* (3 or 4) made them."""
    monkeypatch.setattr(cloud_detector, "detect_cloud_roots",
                        lambda *a, **k: {CLOUD_ROOT: "OneDrive"})
    with monkeypatch.context() as m:
        if version == 3:
            # Rule 4 has two halves: the grouped rows, and each file's own
            # rating. The second keeps the function it first looked up, so it
            # has to be replaced there too. Replacing only the first left the
            # files rated by version 4, or, when nothing had been rated yet,
            # made this stand-in the rule for the rest of the process.
            m.setattr(entity_detector, "install_location_risk", lambda _p: None)
            m.setattr(finding, "_LOCATION_RULE", lambda _p: None)
        findings = _tree()
        entities = detect_entities(findings, "C:/", log_fn=lambda _m: None)
    return findings, entities


def _saved(findings, entities, version) -> dict:
    """What a session file holds, through the real snapshot path."""
    state = ScanState()
    state._session_id = "sess0001"
    state._target = "C:/"
    state._scan_mode = "smart"
    state._start_time = time.time()
    state._findings = list(findings)
    state._entities = list(entities)
    state._classifier_version = version
    return json.loads(json.dumps(state._build_snapshot("completed")))


def _restored(data) -> ScanState:
    state = ScanState()
    state.restore_from_session(data)
    return state


def _rows(entities):
    return [(e.path, e.entity_type, e.risk, str(e.risk_reason), e.actionability,
             e.cloud_sync_provider) for e in entities]


def _finding_rows(findings):
    return [(f.path, f.risk, str(f.risk_reason)) for f in findings]


def test_restored_version_3_results_equal_a_current_scan(monkeypatch):
    f3, e3 = _classify(monkeypatch, version=3)
    f4, e4 = _classify(monkeypatch, version=4)
    assert _rows(e3) != _rows(e4), "the fixture must exercise rule 4"
    assert _finding_rows(f3) != _finding_rows(f4), "and for single files too"

    migrated = _restored(_saved(f3, e3, 3))
    current = _restored(_saved(f4, e4, CLASSIFIER_VERSION))

    assert _rows(migrated._entities) == _rows(current._entities)
    assert _finding_rows(migrated._findings) == _finding_rows(current._findings)
    assert migrated.risk_summary() == current.risk_summary()
    assert migrated._risk_counts == current._risk_counts
    assert migrated.classifier_is_current()
    assert cleanup_gate(migrated) == USABLE

    by_path = {e.path.lower(): e for e in migrated._entities}
    # Version 3 saved this Review because it is cloud-synced; it was Safe
    # when rule 4 ran in a live scan, so the location's reason wins.
    synced = by_path[CLOUD_ROOT + "/resources/node_modules"]
    assert synced.risk == "Review" and synced.cloud_sync_provider == "OneDrive"
    assert "installed program" in str(synced.risk_reason)
    # The age is no part of the reason, here or in a live scan: it is added
    # when the reason is shown, in the reader's language.
    assert by_path["c:/windows/logs"].risk == "Protected"
    npm = by_path["c:/users/n/appdata/roaming/npm/node_modules"]
    assert npm.age_boost and not str(npm.risk_reason).endswith(" old")
    assert translate_reason(npm.to_dict()).endswith(f" · {npm.age} old")
    # Rows outside those locations keep what they were saved with.
    assert by_path["c:/users/n/appdata/local/temp"].risk == "Safe"


def test_imitating_version_3_leaves_the_current_rule_in_place(monkeypatch):
    """Also when no file has been rated yet, as when this file runs alone."""
    monkeypatch.setattr(finding, "_LOCATION_RULE", None)
    _classify(monkeypatch, version=3)
    risk, reason = finding.assign_risk("Applications", "C:/Program Files", 0)
    assert risk == "Review" and "installed program" in reason


def test_migration_keeps_identity_and_does_not_touch_the_saved_data(monkeypatch):
    f3, e3 = _classify(monkeypatch, version=3)
    data = _saved(f3, e3, 3)
    before = copy.deepcopy(data)
    state = _restored(data)
    assert data == before
    assert state.session_id == "sess0001"
    assert [e.path for e in state._entities] == [d["path"] for d in data["entities"]]
    # Only verdicts move, and only towards caution.
    order = ["Safe", "Optional", "Review", "Protected"]
    for saved, e in zip(data["entities"], state._entities):
        assert order.index(e.risk) >= order.index(saved["risk"])
        assert (e.size_bytes, e.file_count, e.entity_type) == (
            saved.get("size_bytes", 0), saved.get("file_count", 0), saved["entity_type"])


def test_duplicate_groups_are_left_as_a_live_scan_leaves_them():
    from app.models.smart_entity import SmartEntity
    dup = SmartEntity(path="C:/Program Files/App/a.dll", name="a.dll · 2 copies",
                      entity_type="duplicate_group", risk="Optional",
                      duplicate_locations=[{"path": "C:/Program Files/App/a.dll"},
                                           {"path": "C:/Program Files/App/b/a.dll"}],
                      removable_duplicate_paths=["C:/Program Files/App/b/a.dll"])
    before = dup.to_dict()
    assert entity_detector.migrate_saved_verdicts(3, [dup], []) == 0
    assert dup.to_dict() == before


@pytest.mark.parametrize("version", [1, 2])
def test_older_results_are_not_migrated_and_still_refuse_cleanup(monkeypatch, version):
    f3, e3 = _classify(monkeypatch, version=3)
    data = _saved(f3, e3, version)
    state = _restored(data)
    assert not state.classifier_is_current()
    assert cleanup_gate(state) == OUTDATED
    assert [e.risk for e in state._entities] == [d["risk"] for d in data["entities"]]
    assert saved_results_need_rescan(version)


def test_which_saved_versions_need_a_rescan():
    assert not saved_results_need_rescan(CLASSIFIER_VERSION)
    assert not saved_results_need_rescan(3)
    assert not saved_results_need_rescan(None)
    assert saved_results_need_rescan(2) and saved_results_need_rescan(1)
