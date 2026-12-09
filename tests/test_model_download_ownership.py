"""Isolated lifecycle tests; pull_model never contacts a server."""
import threading
import time

import pytest

from app.services import ollama_client as oc
from app.services.model_download import ModelDownload


def settle(qapp, predicate):
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        qapp.processEvents()
        if predicate():
            return
        time.sleep(.005)
    assert predicate()


def test_download_retains_ownership_until_completion_is_delivered(monkeypatch, qapp):
    entered, release = threading.Event(), threading.Event()
    def pull(endpoint, model, on_progress, should_cancel):
        entered.set()
        assert release.wait(3)
        return oc.PULL_CANCELLED, ""
    monkeypatch.setattr(oc, "pull_model", pull)
    job = ModelDownload()
    done = []
    job.done.connect(lambda *args: done.append(args))
    assert job.start("fixture", "fixture")
    try:
        assert entered.wait(2)
        cancel = job._cancel
        job.cancel()
        assert not job.wait(5)
        assert job.is_running
        assert not job.start("fixture", "new")
        assert job._cancel is cancel and cancel.is_set()
        assert done == []
    finally:
        release.set()
    assert job.wait(2000)
    assert job.is_running  # queued completion has not yet been acknowledged
    settle(qapp, lambda: not job.is_running)
    assert done == [(oc.PULL_CANCELLED, "")]


def test_new_download_cannot_be_changed_by_obsolete_callbacks(monkeypatch, qapp):
    flags = []
    def pull(endpoint, model, on_progress, should_cancel):
        flags.append(should_cancel)
        return oc.PULL_OK, model
    monkeypatch.setattr(oc, "pull_model", pull)
    job = ModelDownload()
    assert job.start("fixture", "old")
    old_token = job._token
    assert job.wait(2000)
    job.cancel()
    settle(qapp, lambda: not job.is_running)
    assert job.start("fixture", "new")
    job._on_progress(old_token, "obsolete", 1, 2)
    job._on_done(old_token, oc.PULL_FAILED, "obsolete")
    assert job.is_running and job.result is None
    assert job.latest_progress is None
    settle(qapp, lambda: not job.is_running)
    assert job.result == (oc.PULL_OK, "new")
    assert flags[0]() and not flags[1]()
    assert not job.thread.is_alive()


@pytest.mark.parametrize("failure", ["exception", "timeout", "thread-start"])
def test_download_failure_releases_ownership(monkeypatch, qapp, failure):
    def pull(*args, **kwargs):
        if failure == "exception":
            raise OSError("fixture failure")
        return oc.PULL_FAILED, "fixture request timeout"
    monkeypatch.setattr(oc, "pull_model", pull)
    if failure == "thread-start":
        def start(self):
            raise RuntimeError("fixture thread start failure")
        monkeypatch.setattr(threading.Thread, "start", start)
    job = ModelDownload()
    done = []
    job.done.connect(lambda *args: done.append(args))
    assert job.start("fixture", "fixture") is (failure != "thread-start")
    settle(qapp, lambda: not job.is_running)
    assert job.wait(100)
    assert len(done) == 1 and done[0][0] == oc.PULL_FAILED
    assert job.thread is None or not job.thread.is_alive()
