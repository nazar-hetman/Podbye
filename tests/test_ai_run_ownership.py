"""Controlled requests exercise ownership without Ollama or model changes."""
import threading
import time

import pytest

from app.config.settings_store import SettingsStore
from app.models.finding import Finding
from app.services import ai_explainer as ax


def item(name="fixture"):
    return Finding(path=f"T:/fixture/{name}", name=name, is_dir=False,
                   size_bytes=1, extension="", modified=0, accessed=0,
                   parent="T:/fixture")


def settle(qapp, predicate, seconds=4):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        qapp.processEvents()
        if predicate():
            return
        time.sleep(.005)
    assert predicate(), "controlled AI operation did not settle"


def joined(ai):
    """Wait for a run that ends by itself, however busy the machine is.

    These runs are bounded by what they do, not by the clock, so a time limit
    only measured the load: 1,800 refused attempts took over two seconds while
    two suites ran side by side. A run can hand over to a next one as it ends.
    """
    while True:
        thread = ai._dispatcher_thread
        thread.join()
        if thread is ai._dispatcher_thread:
            return ai.wait(0)


@pytest.fixture
def ai(monkeypatch, tmp_path, qapp):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    store = SettingsStore()
    store.set("ai_model", "fixture")
    store.set("ai_max_concurrent", 2)
    store.set("ai_timeout", 180)
    monkeypatch.setattr(ax, "_load_cached", lambda *a: None)
    service = ax.AIExplainer(store)
    yield service
    service.stop()
    settle(qapp, lambda: service._active_count == 0, 5)
    qapp.processEvents()


def test_a_request_beyond_thirty_seconds_keeps_ownership(ai, monkeypatch, qapp):
    entered, release = threading.Event(), threading.Event()
    finished = []
    ai.queue_finished.connect(lambda: finished.append(True))

    def generate(**kwargs):
        # One answer's limit: nothing else is in flight ahead of this lone
        # request (test_ai_contract_beta covers the queued case).
        assert kwargs["timeout"] == 180
        entered.set()
        assert release.wait(40)
        return True, "fixture answer"

    monkeypatch.setattr(ax, "generate", generate)
    finding = item()
    ai.explain_item(finding)
    try:
        assert entered.wait(2)
        until = time.monotonic() + 31
        while time.monotonic() < until:
            qapp.processEvents()
            time.sleep(.02)
        assert ai.is_running
        assert ai._active_count == 1
        assert ax._AI_GLOBAL_LOCK.locked()
        assert finished == []
    finally:
        release.set()
    settle(qapp, lambda: not ai.is_running)
    assert finding.ai_status == "ready"
    assert finished == [True]
    assert not ax._AI_GLOBAL_LOCK.locked()


def test_stop_does_not_finish_or_revive_an_owned_request(ai, monkeypatch, qapp):
    entered, release = threading.Event(), threading.Event()
    flags, cached = [], []

    def generate(**kwargs):
        flags.append(kwargs["cancel_flag"])
        if len(flags) == 1:
            entered.set()
            assert release.wait(4)
        return True, "fixture answer"

    monkeypatch.setattr(ax, "generate", generate)
    monkeypatch.setattr(ax, "_save_cached", lambda *a: cached.append(a[0].name))
    old, new = item("old"), item("new")
    ai.explain_item(old)
    try:
        assert entered.wait(2)
        ai.stop()
        assert ai.is_running, "cancellation is a request, not completed HTTP work"
        ai.explain_item(new)
        assert flags[0].is_set()
    finally:
        release.set()
    settle(qapp, lambda: new.ai_status == "ready" and not ai.is_running)
    assert flags[0] is not flags[1]
    assert flags[0].is_set()
    assert old.ai_status == "cancelled"
    assert cached == ["new"]


def test_superseded_answer_cannot_replace_new_answer_or_cache(ai, monkeypatch, qapp):
    entered, release = threading.Event(), threading.Event()
    count = 0
    cached = []

    def generate(**kwargs):
        nonlocal count
        count += 1
        if count == 1:
            entered.set()
            assert release.wait(4)
            return True, "old answer"
        return True, "new answer"

    monkeypatch.setattr(ax, "generate", generate)
    monkeypatch.setattr(ax, "_save_cached", lambda *a: cached.append(a[-1]))
    finding = item()
    ai.explain_item(finding)
    try:
        assert entered.wait(2)
        ai.explain_item(finding, force_refresh=True)
        settle(qapp, lambda: finding.ai_explanation == "new answer")
    finally:
        release.set()
    settle(qapp, lambda: not ai.is_running)
    assert finding.ai_explanation == "new answer"
    assert cached == ["new answer"]


def test_cancelled_pending_work_does_not_join_the_next_run(ai, monkeypatch, qapp):
    ai._store.set("ai_max_concurrent", 1)
    entered, release = threading.Event(), threading.Event()
    calls = []

    def generate(**kwargs):
        calls.append(kwargs["prompt"])
        if len(calls) == 1:
            entered.set()
            assert release.wait(4)
        return True, "answer"

    monkeypatch.setattr(ax, "generate", generate)
    first, cancelled, new = item("first"), item("must-not-run"), item("new")
    ai.explain_item(first)
    try:
        assert entered.wait(2)
        ai.explain_item(cancelled)
        ai.stop()
        ai.explain_item(new)
    finally:
        release.set()
    settle(qapp, lambda: new.ai_status == "ready" and not ai.is_running)
    assert len(calls) == 2
    assert cancelled.ai_status == "cancelled"


def test_cancelled_run_keeps_the_global_slot_until_http_returns(ai, monkeypatch, qapp):
    entered, release, other_entered = (threading.Event() for _ in range(3))
    other = ax.AIExplainer(ai._store)

    def generate(**kwargs):
        if "second" in kwargs["prompt"]:
            other_entered.set()
        else:
            entered.set()
            assert release.wait(4)
        return True, "answer"

    monkeypatch.setattr(ax, "generate", generate)
    ai.explain_item(item("first"))
    try:
        assert entered.wait(2)
        ai.stop()
        other.explain_item(item("second"))
        assert not other_entered.wait(.1)
        assert ax._AI_GLOBAL_LOCK.locked()
    finally:
        release.set()
    settle(qapp, lambda: not ai.is_running and not other.is_running)
    assert other_entered.is_set()


@pytest.mark.parametrize("raises", [False, True])
def test_failure_or_timeout_finishes_and_releases_resources(ai, monkeypatch, qapp, raises):
    def generate(**kwargs):
        if raises:
            raise OSError("controlled failure")
        return False, "emergency timeout after 180s (fixture)"

    monkeypatch.setattr(ax, "generate", generate)
    finding = item()
    ai.explain_item(finding)
    settle(qapp, lambda: not ai.is_running)
    assert finding.ai_status == "failed"
    assert ai._active_count == 0
    assert ai.total_failed == 1
    assert not ax._AI_GLOBAL_LOCK.locked()


def test_queued_callbacks_from_a_cancelled_run_cannot_repaint_the_next_run(ai, monkeypatch, qapp):
    answers = iter(["old answer", "new answer"])
    monkeypatch.setattr(ax, "generate", lambda **kwargs: (True, next(answers)))
    updates, finished = [], []
    ai.finding_updated.connect(lambda finding: updates.append(finding.ai_explanation))
    ai.queue_finished.connect(lambda: finished.append(True))
    finding = item()
    ai.explain_item(finding)
    # Join without pumping Qt: analyzing, ready and finished callbacks remain queued.
    assert joined(ai)
    ai.stop()
    ai.explain_item(finding, force_refresh=True)
    assert joined(ai)
    qapp.processEvents()
    assert updates and set(updates) == {"new answer"}
    assert finished == [True]


def test_session_change_rejects_active_answers_and_cache(ai, monkeypatch, qapp):
    entered, release = threading.Event(), threading.Event()
    cached, updates = [], []
    def generate(**kwargs):
        entered.set()
        assert release.wait(4)
        return True, "old session answer"
    monkeypatch.setattr(ax, "generate", generate)
    monkeypatch.setattr(ax, "_save_cached", lambda *args: cached.append(args))
    ai.finding_updated.connect(lambda finding: updates.append(finding.ai_explanation))
    finding = item()
    ai._session_id = "previous"
    ai.explain_item(finding)
    try:
        assert entered.wait(2)
        ai._session_id = "restored"
    finally:
        release.set()
    assert joined(ai)
    qapp.processEvents()
    assert cached == []
    assert updates == []
    assert finding.ai_explanation == ""


def test_concurrency_limit_and_wait_timeout_preserve_ownership(ai, monkeypatch, qapp):
    entered, release = threading.Event(), threading.Event()
    lock = threading.Lock()
    active = peak = calls = 0
    def generate(**kwargs):
        nonlocal active, peak, calls
        with lock:
            active += 1
            calls += 1
            peak = max(peak, active)
            if active == 2:
                entered.set()
        try:
            assert release.wait(4)
            return True, "answer"
        finally:
            with lock:
                active -= 1
    monkeypatch.setattr(ax, "generate", generate)
    for index in range(5):
        ai.explain_item(item(str(index)))
    try:
        assert entered.wait(2)
        assert not ai.wait(5)
        assert ai.is_running and ai._active_count == 2
        assert calls == peak == 2
    finally:
        release.set()
    settle(qapp, lambda: not ai.is_running)
    assert peak == 2 and calls == 5
    assert ai.wait(100)


def test_cancelling_a_run_waiting_for_the_global_slot_starts_no_request(ai, monkeypatch, qapp):
    calls = []
    monkeypatch.setattr(ax, "generate", lambda **kwargs: calls.append(kwargs))
    ax._AI_GLOBAL_LOCK.acquire()
    try:
        ai.explain_item(item())
        ai.stop()
        assert ai.wait(1500)
        assert calls == []
        assert ax._AI_GLOBAL_LOCK.locked()  # still owned by this fixture
    finally:
        ax._AI_GLOBAL_LOCK.release()


def test_global_slot_timeout_retains_retryable_queue_without_false_completion(ai, monkeypatch, qapp):
    class BusySlot:
        attempts = 0
        def acquire(self, timeout):
            self.attempts += 1
            return False
        def release(self):
            pytest.fail("a run must not release another owner's slot")
    slot, finished, calls = BusySlot(), [], []
    real_slot = ax._AI_GLOBAL_LOCK
    monkeypatch.setattr(ax, "_AI_GLOBAL_LOCK", slot)
    monkeypatch.setattr(ax, "generate", lambda **kwargs: calls.append(kwargs) or (True, "retry answer"))
    ai.queue_finished.connect(lambda: finished.append(True))
    finding = item()
    ai.explain_item(finding)
    assert joined(ai)
    qapp.processEvents()
    assert slot.attempts == 1800
    assert calls == finished == []
    assert finding.ai_status == "pending" and ai._queue == [finding]
    monkeypatch.setattr(ax, "_AI_GLOBAL_LOCK", real_slot)
    ai.start("restore", force=True)
    assert joined(ai)
    qapp.processEvents()
    assert finding.ai_explanation == "retry answer"
    assert finished == [True]


def test_request_thread_start_failure_finishes_and_releases_slot(ai, monkeypatch, qapp):
    start = threading.Thread.start
    def controlled_start(thread):
        if getattr(thread._target, "__name__", "") == "_process_one":
            raise RuntimeError("fixture cannot start request thread")
        return start(thread)
    monkeypatch.setattr(threading.Thread, "start", controlled_start)
    finding = item()
    ai.explain_item(finding)
    assert joined(ai)
    qapp.processEvents()
    assert finding.ai_status == "failed"
    assert "fixture cannot start" in finding.ai_error
    assert not ax._AI_GLOBAL_LOCK.locked()
    assert ai._active_count == 0 and ai.total_failed == 1
