"""A cancelled Quick Cleanup scan stops inside the walk, not after it.

Cancellation used to be checked only between scanners, and each scanner walks
a whole tree - all of Temp, every browser cache. A cancel therefore waited for
the current tree to be walked to the end. On a machine with a large Temp that
was longer than the screen's stop budget, so the scan was cut loose and kept
running: closing the app waited for it, and a process ending under it aborted.

Only disposable folders under tmp_path are walked; nothing is deleted.
"""
import app.services.quick_cleanup_detector as qcd


def _tree(root, dirs=40):
    root.mkdir()
    for i in range(dirs):
        d = root / f"d{i:02d}"
        d.mkdir()
        (d / "f.bin").write_bytes(b"x" * 10)
    return root


def _walks_counted(monkeypatch):
    """Count the directories the detector's walks actually visit."""
    visited = []
    real_walk = qcd.os.walk

    def counting_walk(*args, **kwargs):
        for step in real_walk(*args, **kwargs):
            visited.append(step[0])
            yield step

    monkeypatch.setattr(qcd.os, "walk", counting_walk)
    return visited


def _run_with(monkeypatch, scanner):
    seen = {"found": [], "failed": [], "finished": 0}
    detector = qcd.QuickCleanupDetector()
    detector.category_found.connect(seen["found"].append)
    detector.failed.connect(seen["failed"].append)
    detector.finished.connect(lambda: seen.__setitem__("finished", seen["finished"] + 1))
    later = []
    monkeypatch.setattr(qcd, "_SCANNERS", [lambda: scanner(detector), lambda: later.append(1)])
    detector.run()          # on this thread: the walk below runs inside run()
    return seen, later


def test_a_cancel_during_a_size_walk_stops_it(tmp_path, monkeypatch):
    tree = _tree(tmp_path / "tree")
    visited = _walks_counted(monkeypatch)

    def scanner(detector):
        detector.cancel()
        return qcd._measure_dir(str(tree))

    seen, later = _run_with(monkeypatch, scanner)
    assert len(visited) <= 1, f"walked {len(visited)} folders after the cancel"
    assert seen["found"] == [] and seen["failed"] == []
    assert later == [], "a scanner after the cancelled one still ran"
    assert seen["finished"] == 1


def test_a_cancel_during_an_age_walk_stops_it(tmp_path, monkeypatch):
    tree = _tree(tmp_path / "tree")
    visited = _walks_counted(monkeypatch)

    def scanner(detector):
        detector.cancel()
        monkeypatch.setattr(qcd.cleanup_policy, "temp_root", lambda: str(tree))
        qcd._scan_user_temp()
        return None

    seen, later = _run_with(monkeypatch, scanner)
    assert len(visited) <= 1, f"walked {len(visited)} folders after the cancel"
    assert seen["failed"] == [] and later == []
    assert seen["finished"] == 1


def test_without_a_cancel_the_walk_is_unchanged(tmp_path, monkeypatch):
    tree = _tree(tmp_path / "tree", dirs=5)
    visited = _walks_counted(monkeypatch)

    def scanner(detector):
        size, count = qcd._measure_dir(str(tree))
        assert (size, count) == (50, 5)
        return None

    seen, later = _run_with(monkeypatch, scanner)
    assert len(visited) == 6
    assert seen["failed"] == [] and later == [1] and seen["finished"] == 1


def test_the_helpers_called_on_their_own_never_cancel(tmp_path, monkeypatch):
    """Outside a detector run there is nothing to cancel: same answers as before."""
    tree = _tree(tmp_path / "tree", dirs=3)
    assert qcd._measure_dir(str(tree)) == (30, 3)
    monkeypatch.setattr(qcd.cleanup_policy, "temp_root", lambda: str(tree))
    assert qcd._scan_user_temp().excluded_counts == {"temp_unverified": 3}
