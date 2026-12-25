"""T4: the identity rule (R2) enforced by recycle_batch.

A batch confirms an item only when its receipt's identity fully matches the
scan-approved expectation. A differing identity is a mismatch; anything else
short of a full match - a missing expectation, a zero expected file_id, an
unreadable identity, a differing size - is uncertain. Neither counts as
success, and no byte is credited for either.

Everything here is mocked: the fake COM layer queues the real sinks, and the
identity probe is the module-level injectable ``recycle_api._recycled_identity``.
"""
import pytest

from app.services import recycle_api


class Item:
    def __init__(self, path):
        self.path = path

    def GetDisplayName(self, _):
        return self.path


@pytest.fixture
def files(tmp_path):
    paths = []
    for name in ("a", "b"):
        file = tmp_path / name
        file.write_bytes(b"data")
        paths.append(str(file))
    return paths


@pytest.fixture
def fake_shell(monkeypatch):
    """Patch COM so recycle_batch queues the real sinks against a fake
    Operation whose PerformOperations mimics the Shell: an aborted callback
    stops the queue, so no next item starts."""
    import pythoncom
    from win32com.shell import shell

    class Operation:
        def __init__(self):
            self.items = []

        def SetOperationFlags(self, flags):
            pass

        def DeleteItem(self, item, sink):
            self.items.append((item, sink))

        def PerformOperations(self):
            for item, sink in self.items:
                sink.PreDeleteItem(0x80, item)
                try:
                    sink.PostDeleteItem(0x80, item, 0x270008, item)
                except Exception:
                    break  # the Shell stops the queue after an abort

        def GetAnyOperationsAborted(self):
            return False

    monkeypatch.setattr(pythoncom, "CoCreateInstance", lambda *_: Operation())
    monkeypatch.setattr(pythoncom, "WrapObject", lambda sink, *_: sink)
    monkeypatch.setattr(shell, "SHCreateItemFromParsingName",
                        lambda path, *_: Item(path))


@pytest.fixture
def identity_probe(monkeypatch):
    """Controlled identity table keyed by receipt path, plus a probe log so
    a test can prove no later item was started."""
    table = {}
    probed = []

    def probe(item):
        probed.append(item.path)
        return table.get(item.path)

    monkeypatch.setattr(recycle_api, "_recycled_identity", probe)
    return table, probed


def test_matching_identity_confirms_every_item(files, fake_shell, identity_probe):
    table, probed = identity_probe
    expected = {p: (7, 100 + i, 4) for i, p in enumerate(files)}
    for p in files:
        table[p] = expected[p]
    receipt = recycle_api.recycle_batch(tuple(files), lambda _p: True, expected)
    assert receipt.confirmed == tuple(files)
    assert receipt.error == ""
    assert receipt.mismatched == ()
    assert receipt.uncertain == ()
    assert probed == files  # each receipt's identity was examined, in order


def test_differing_identity_is_a_mismatch_and_stops_the_batch(
        files, fake_shell, identity_probe):
    table, probed = identity_probe
    expected = {p: (7, 100 + i, 4) for i, p in enumerate(files)}
    # The first item's receipt belongs to a different file: same volume,
    # different file id. The second item must never start.
    table[files[0]] = (7, 999, 4)
    receipt = recycle_api.recycle_batch(tuple(files), lambda _p: True, expected)
    assert receipt.confirmed == ()
    assert receipt.mismatched == (files[0],)
    assert receipt.stopped_at == files[0]
    assert isinstance(receipt.error, recycle_api.RecycleMismatch)
    # Also an UnverifiedRecycle, so every existing stop and retry check holds.
    assert isinstance(receipt.error, recycle_api.UnverifiedRecycle)
    assert receipt.code is None  # Podbye's own determination, not an HRESULT
    assert probed == [files[0]]  # no next item started


def test_unreadable_identity_is_uncertain_not_confirmed(files, fake_shell, identity_probe):
    table, probed = identity_probe
    expected = {p: (7, 100 + i, 4) for i, p in enumerate(files)}
    # No identity recorded for the first item: unreadable. Missing metadata
    # must not silently count as a verified success.
    receipt = recycle_api.recycle_batch(tuple(files), lambda _p: True, expected)
    assert receipt.confirmed == ()
    assert receipt.mismatched == ()
    assert isinstance(receipt.error, recycle_api.UnverifiedRecycle)
    assert not isinstance(receipt.error, recycle_api.RecycleMismatch)
    assert receipt.code is None
    assert receipt.stopped_at == files[0]
    assert probed == [files[0]]


def test_differing_size_is_uncertain(files, fake_shell, identity_probe):
    table, probed = identity_probe
    expected = {p: (7, 100 + i, 4) for i, p in enumerate(files)}
    table[files[0]] = (7, 100, 5)  # same file id, different size
    receipt = recycle_api.recycle_batch(tuple(files), lambda _p: True, expected)
    assert receipt.confirmed == ()
    assert receipt.mismatched == ()
    assert isinstance(receipt.error, recycle_api.UnverifiedRecycle)
    assert not isinstance(receipt.error, recycle_api.RecycleMismatch)
    assert receipt.stopped_at == files[0]
    assert probed == [files[0]]


def test_zero_expected_file_id_is_never_confirmed(files, fake_shell, identity_probe):
    table, probed = identity_probe
    # Even a perfectly self-consistent identity cannot confirm an expectation
    # whose file_id is zero: a zero id is missing metadata, not evidence.
    expected = {p: (7, 0, 4) for p in files}
    for p in files:
        table[p] = (7, 0, 4)
    receipt = recycle_api.recycle_batch(tuple(files), lambda _p: True, expected)
    assert receipt.confirmed == ()
    assert receipt.mismatched == ()
    assert isinstance(receipt.error, recycle_api.UnverifiedRecycle)
    assert receipt.stopped_at == files[0]
    assert probed == [files[0]]


def test_no_expectation_keeps_the_legacy_behavior(files, fake_shell, identity_probe):
    table, probed = identity_probe
    # With expected=None the identity check does not run: a clean receipt
    # confirms, exactly as before the rule existed. The probe is never
    # consulted for the verdict.
    receipt = recycle_api.recycle_batch(tuple(files), lambda _p: True)
    assert receipt.confirmed == tuple(files)
    assert receipt.error == ""
    assert receipt.mismatched == ()

def test_missing_expectation_for_the_path_is_uncertain(files, fake_shell, identity_probe):
    table, probed = identity_probe
    # An expectation exists, but not for the submitted spelling of the path.
    for p in files:
        table[p] = (7, 100, 4)
    receipt = recycle_api.recycle_batch(tuple(files), lambda _p: True,
                                        {"elsewhere": (7, 100, 4)})
    assert receipt.confirmed == ()
    assert receipt.mismatched == ()
    assert isinstance(receipt.error, recycle_api.UnverifiedRecycle)
    assert receipt.stopped_at == files[0]


# ── The engine treats a mismatch at least as strictly as an uncertain outcome ──
# Each run uses the real engine and batch adapter against a fake Shell, with
# the identity probe reporting a different file ID for one file. Nothing is
# moved or deleted.

from app.services import cleanup_engine as engine  # noqa: E402
from tests.outcome_helpers import assert_outcome_accounting  # noqa: E402
from tests.test_outcome_accounting import _ok, patch_com, run  # noqa: E402


@pytest.fixture
def mismatch_on(monkeypatch):
    """Report a different file ID for the receipt of any path in `wrong`."""
    wrong = set()
    real = recycle_api._recycled_identity

    def probe(item):
        identity = real(item)
        if identity and item.path in wrong:
            return identity[0], identity[1] + 1, identity[2]
        return identity

    monkeypatch.setattr(recycle_api, "_recycled_identity", probe)
    monkeypatch.setattr(engine, "_cloud_roots", lambda: {})
    monkeypatch.setattr(engine, "_refuses_to_recycle", lambda *_: "")
    monkeypatch.setattr(engine, "_recycle_one", recycle_api.recycle_one)
    patch_com(monkeypatch, lambda items: [_ok(item, sink) for item, sink in items] and None)
    return wrong


def test_worker_stops_after_a_single_file_mismatch(files, mismatch_on):
    mismatch_on.add(files[0])
    result = run(engine.CleanupWorker(files,
                                       approved_scope=engine.capture_cleanup_scope(files)))
    assert result.unverified == [files[0]]
    assert result.failed == [files[0]]
    assert not result.succeeded
    assert result.unattempted == [files[1]]
    assert files[0] not in result.error_codes_by_path  # Podbye's finding, no HRESULT
    assert_outcome_accounting(result, files)


def test_legacy_recycle_stops_after_a_mismatch(files, mismatch_on):
    mismatch_on.add(files[0])
    result = engine.move_to_recycle_bin(files)
    assert result.unverified == [files[0]]
    assert result.failed == [files[0]]
    assert not result.succeeded
    assert result.unattempted == [files[1]]


def test_folder_member_mismatch_stops_and_accounts_every_member(tmp_path, mismatch_on):
    root = tmp_path / "fixture"
    root.mkdir()
    members = []
    for name in ("a", "b", "c"):
        (root / name).write_bytes(name.encode())
        members.append(str(root / name))
    mismatch_on.add(members[1])
    result = run(engine.CleanupWorker([str(root)],
                                       approved_scope=engine.capture_cleanup_scope([str(root)])))
    assert result.succeeded == [members[0]]
    assert result.unverified == [members[1]]
    assert result.unattempted == [members[2]]
    assert result.total_bytes_freed == 1
    assert_outcome_accounting(result, members)


def test_mismatch_voids_permanent_offers(tmp_path, mismatch_on, monkeypatch):
    # The folder is refused as too large, which offers permanent deletion;
    # the following single file then comes back as a different file. The
    # offer must not survive.
    root = tmp_path / "disposable"
    root.mkdir()
    (root / "payload").write_bytes(b"data")
    single = tmp_path / "lonely"
    single.write_bytes(b"data")
    refused = {str(root), str(root / "payload")}
    monkeypatch.setattr(engine, "_refuses_to_recycle",
                        lambda path, _size: "too_large" if path in refused else "")
    mismatch_on.add(str(single))
    paths = [str(root), str(single)]
    result = run(engine.CleanupWorker(paths,
                                       approved_scope=engine.capture_cleanup_scope(paths)))
    assert list(result.skipped_not_recyclable) == [str(root)]
    assert result.unverified == [str(single)]
    assert not result.permanent_candidates
    assert_outcome_accounting(result, paths)
