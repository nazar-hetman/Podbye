"""One cooperative Ollama pull, owned independently of its Settings view."""
from __future__ import annotations

import threading

from PySide6.QtCore import QObject, Signal, Qt

from app.services import ollama_client as oc


class ModelDownload(QObject):
    progress = Signal(str, object, object)
    done = Signal(str, str)
    changed = Signal()
    _progress_received = Signal(object, str, object, object)
    _done_received = Signal(object, str, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.thread = None
        self._cancel = threading.Event()
        self._token = None
        self._busy = False
        self.endpoint = self.model = ""
        self.latest_progress = self.sized_progress = self.result = None
        self._progress_received.connect(self._on_progress, Qt.QueuedConnection)
        self._done_received.connect(self._on_done, Qt.QueuedConnection)

    @property
    def is_running(self):
        return self._busy

    @property
    def cancelled(self):
        return self._cancel.is_set()

    def start(self, endpoint, model):
        if self._busy:
            return False
        self.endpoint, self.model = endpoint, model
        self.latest_progress = self.sized_progress = self.result = None
        cancel = self._cancel = threading.Event()
        token = self._token = object()
        self._busy = True

        def worker():
            try:
                if cancel.is_set():
                    code, detail = oc.PULL_CANCELLED, ""
                else:
                    code, detail = oc.pull_model(
                        endpoint, model,
                        on_progress=lambda st, c, t: self._progress_received.emit(token, st, c, t),
                        should_cancel=cancel.is_set)
            except Exception as exc:
                code, detail = oc.PULL_FAILED, str(exc)
            if cancel.is_set() and code != oc.PULL_OK:
                code = oc.PULL_CANCELLED
            self._done_received.emit(token, code, detail)

        self.thread = threading.Thread(target=worker, daemon=True)
        try:
            self.thread.start()
        except Exception as exc:
            self.thread = None
            self._busy = False
            self.result = (oc.PULL_FAILED, str(exc))
            self.done.emit(*self.result)
            self.changed.emit()
            return False
        self.changed.emit()
        return True

    def cancel(self):
        self._cancel.set()
        self.changed.emit()

    def wait(self, timeout_ms=3000):
        thread = self.thread
        if thread is None:
            return True
        thread.join(max(0, timeout_ms) / 1000)
        return not thread.is_alive()

    def _on_progress(self, token, status, completed, total):
        if token is not self._token or self.cancelled or not self._busy:
            return
        self.latest_progress = (status, completed, total)
        if total:
            self.sized_progress = self.latest_progress
        self.progress.emit(status, completed, total)

    def _on_done(self, token, code, detail):
        if token is not self._token:
            return
        # The signal is posted just before run() returns; join before releasing
        # ownership so a rebuild/shutdown cannot outrun the worker's exit.
        if self.thread:
            self.thread.join()
        self._busy = False
        self.result = (code, detail)
        self.done.emit(code, detail)
        self.changed.emit()
