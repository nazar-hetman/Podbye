"""AI explanation queue — background workers for local Ollama explanations.

Runs alongside/after scanning. Prioritises Review > Optional > Unknown large > Safe.
Respects all settings: enabled, risky-only, concurrency, timeout, caching.
Emits Qt signals so the UI can update live without blocking.
"""
from __future__ import annotations

import hashlib
import copy
import json
import os
import threading
import time
from pathlib import Path
from typing import Optional
from dataclasses import dataclass, field

# ── Global AI serialization lock ────────────────────────────────────
# Ensures only one AI analysis job (Findings or Startups) runs at a time.
# Both AIExplainer._dispatcher() and StartupAIWorker.run() acquire this lock
# before sending requests to Ollama, preventing concurrent overload.
_AI_GLOBAL_LOCK = threading.Lock()

from PySide6.QtCore import QObject, Signal, Qt

from app.models.item_key import item_key
from app.models.ai_answers import is_stand_in, land, stand_in
from app.models.finding import Finding, _format_size
from app.models.smart_entity import SmartEntity
from app.services.ai_answer import WRONG_ALPHABET, checked, split_advice
from app.services.ollama_client import AI_ERROR_OFFLINE, abort_requests, ai_error_kind, generate
from app.services.prompt_builder import build_prompt, build_entity_prompt


# Low temperature keeps factual explanations consistent — the default 0.8 makes
# small models ramble and invent product details.
#
# We deliberately do NOT cap num_predict. A thinking model (e.g. gemma4:e2b)
# spends output tokens on internal reasoning before the answer — capping to a
# few hundred tokens made it hit the limit mid-thought and return an EMPTY
# response (done_reason="length"), which surfaces as a failed explanation. The
# prompt controls answer length; the emergency request timeout bounds runaways.
def _gen_options(length: str) -> dict:
    return {"temperature": 0.2}


# ── Priority helpers ────────────────────────────────────────────

_RISK_PRIORITY = {
    "Review": 0,
    "Optional": 1,
    "Unknown": 2,
    "Safe": 3,
    "Protected": 99,  # never explain protected items
}


def _sort_key(item) -> tuple:
    """(risk_priority, -size) — higher-attention statuses first, larger items first."""
    risk = getattr(item, 'risk', 'Review')
    size = getattr(item, 'size_bytes', 0)
    return (_RISK_PRIORITY.get(risk, 2), -size)


# ── Disk cache ──────────────────────────────────────────────────

def _cache_dir() -> Path:
    appdata = os.environ.get("LOCALAPPDATA", "")
    if appdata:
        return Path(appdata) / "Podbye" / "cache" / "ai"
    return Path.home() / ".cache" / "podbye" / "ai"


def cache_dir() -> Path:
    """Public accessor for the AI explanation cache location.

    Settings/About reports and clears this directory, and must read the real
    path rather than restate a literal.
    """
    return _cache_dir()


def clear_cache() -> int:
    """Delete every cached explanation. Returns the number of files removed.

    Cached answers are keyed by finding + model + tone + length + language, so
    they are pure derived data: clearing costs a re-run, never a loss.
    """
    removed = 0
    directory = _cache_dir()
    if not directory.is_dir():
        return 0
    for entry in directory.glob("*.json"):
        try:
            entry.unlink()
            removed += 1
        except OSError:
            pass
    return removed


def _depth(context: dict, length: str) -> tuple[str, str]:
    """``(prompt length, cache length)`` for a quick or a detailed request.

    A detailed answer has its own cache slot, so asking for one never
    overwrites the quick answer and a later quick pass never returns it.
    """
    if context.get("detailed"):
        return length, f"{length}+contents-3"
    return length, length


def _contents_sample(context: dict, path: str, request) -> str:
    """What a detailed request adds to the prompt. Reads the disk."""
    if not context.get("detailed"):
        return ""
    from app.services.folder_sample import sample_folder
    return sample_folder(path, should_stop=request.run.cancel.is_set)


def _cache_key_hash(finding: Finding, model: str, tone: str, length: str, language: str = "English") -> str:
    raw = f"{finding.cache_key}|{model}|{tone}|{length}|{language}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def _load_cached(finding: Finding, model: str, tone: str, length: str, language: str = "English") -> Optional[str]:
    h = _cache_key_hash(finding, model, tone, length, language)
    p = _cache_dir() / f"{h}.json"
    if p.exists():
        try:
            with open(p, "r", encoding="utf-8") as f:
                data = json.load(f)
            return data.get("explanation", None)
        except Exception:
            pass
    return None


def _save_cached(finding: Finding, model: str, tone: str, length: str, language: str, explanation: str):
    h = _cache_key_hash(finding, model, tone, length, language)
    d = _cache_dir()
    try:
        d.mkdir(parents=True, exist_ok=True)
        p = d / f"{h}.json"
        with open(p, "w", encoding="utf-8") as f:
            json.dump({
                "path": finding.path,
                "model": model,
                "tone": tone,
                "length": length,
                "language": language,
                "explanation": explanation,
                "ts": time.time(),
            }, f)
    except OSError:
        pass


# ── AI Explainer (QObject with signals) ────────────────────────

def _request_timeout(settings: dict, in_flight: int = 1,
                     detailed: bool = False) -> int:
    """Seconds one request may wait for its answer.

    ai_timeout bounds one answer. A server that answers one request at a time
    queues the others, so a request sent while *in_flight* - 1 others are
    still waiting legitimately waits for their answers too, and its budget
    covers them. It is the count when the request is sent, not the concurrency
    limit: budgeting every request for a full queue gave a lone Ask AI
    request nine minutes (180 s x 3) before it could report a dead server.

    A detailed answer gets twice the time: on a local model it took several
    times as long as a quick one, and one ran past a single limit.
    """
    limit = max(1, int(settings.get("ai_max_concurrent", 1) or 1))
    ahead = min(limit, max(1, int(in_flight or 1)))
    return int(settings.get("ai_timeout", 180) or 180) * ahead * (2 if detailed else 1)


def explain_ai_error(error: str) -> str:
    """A sentence about a failed AI request the user can act on, then the detail."""
    from app.i18n import tr
    from app.services import ollama_client as oc

    if error == WRONG_ALPHABET:
        return tr("The model answered twice in a mix of languages, so Podbye "
                  "did not keep the answer. A larger model does this less often.")
    kind = oc.ai_error_kind(error)
    sentence = {
        oc.AI_ERROR_OFFLINE: tr("The AI server is not answering. Start it, or check the "
                                "address in Settings, then try again."),
        oc.AI_ERROR_MODEL_MISSING: tr("The selected model is not on the AI server. Choose "
                                      "another model in Settings."),
        oc.AI_ERROR_INCOMPATIBLE: tr("The selected model cannot write text answers (it may "
                                     "be an embedding model). Choose another model in Settings."),
        oc.AI_ERROR_TIMEOUT: tr("The AI server did not answer in time."),
        oc.AI_ERROR_CANCELLED: tr("Analysis was cancelled."),
    }.get(kind, tr("The AI server returned an error."))
    return f"{sentence} ({error})" if error and kind != oc.AI_ERROR_CANCELLED else sentence


@dataclass
class _Run:
    cancel: threading.Event
    mode: str
    settings: dict
    session_id: str
    workers: list = field(default_factory=list)
    requests: list = field(default_factory=list)
    active: int = 0
    failed: int = 0
    completed: bool = False


@dataclass
class _Request:
    run: _Run
    item: object
    version: object
    context: dict
    counted: bool = False
    # Requests of this run in flight when it was sent, itself included.
    in_flight: int = 1

class AIExplainer(QObject):
    """Background AI explanation queue.

    Signals:
        finding_updated(Finding) — emitted on the *main thread* when a Finding
            has its AI fields set (done, error, or disabled).
        queue_started() — queue processing has begun.
        queue_finished() — all eligible items processed.
        log_line(str) — operator-feed-style log messages.
    """

    finding_updated = Signal(object)   # Finding or SmartEntity
    queue_started = Signal()
    queue_finished = Signal()
    queue_progress = Signal(int, int, int, int)  # done, total, active, failed
    log_line = Signal(str)
    activity_changed = Signal()
    run_started = Signal(object)
    run_finished = Signal(object)  # joined run, including cooperative cancellation
    _updated_internal = Signal(object)
    _finished_internal = Signal(object)
    _progress_internal = Signal(object)
    _stopped_internal = Signal(object)

    def __init__(self, settings_store, parent=None):
        super().__init__(parent)
        self._store = settings_store
        self._queue: list = []  # Finding or SmartEntity
        self._lock = threading.RLock()
        self._work_changed = threading.Condition(self._lock)
        self._cancel = threading.Event()
        self._active_count = 0
        self._running = False
        self._total_queued = 0
        self._total_done = 0
        self._total_failed = 0
        self._session_id: str = ""  # set by ScanState for stale-result protection
        self._run_mode: str = "new"  # "new" | "resume" | "restore"
        # What a single on-demand request knows about its item beyond the item
        # itself: the measured contents of a folder, and whether the user asked
        # for a regeneration. Keyed by path rather than carried on the object
        # because a Finding is a slots dataclass and a full C:/ scan holds ~1.8M
        # of them — a field there costs ~29 MB to serve one click at a time.
        self._request_context: dict = {}
        self._versions: dict = {}
        # Answers an "Ask again" set out to replace, until the new one is in.
        self._replaced: dict = {}
        # Context keys whose cached answer is about files that changed since.
        self.outdated: set = set()
        self._run = None
        self._restart = None
        self._dispatcher_thread = None
        self._updated_internal.connect(self._deliver_update, Qt.QueuedConnection)
        self._finished_internal.connect(self._deliver_finished, Qt.QueuedConnection)
        self._progress_internal.connect(self._deliver_progress, Qt.QueuedConnection)
        self._stopped_internal.connect(self._announce, Qt.QueuedConnection)

    # ── Public API ──────────────────────────────────────────

    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def total_failed(self) -> int:
        return self._total_failed

    def enqueue(self, findings: list):
        """Add findings to the explanation queue (called from main thread)."""
        if not self._store.get("ai_findings_enabled", True):
            return

        risky_only = self._store.get("ai_explain_risky_only")
        eligible = []
        for f in findings:
            if f.ai_status in ("ready", "done", "analyzing", "running", "pending"):
                continue
            # Never explain protected items
            if f.risk == "Protected":
                f.ai_status = "disabled"
                continue
            if risky_only and f.risk == "Safe":
                f.ai_status = "disabled"
                continue
            f.ai_status = "pending"
            eligible.append(f)

        if not eligible:
            return

        eligible.sort(key=_sort_key)
        with self._lock:
            self._queue.extend(eligible)
            self._total_queued += len(eligible)

    def enqueue_entities(self, entities: list):
        """Add SmartEntities to the explanation queue (Smart mode)."""
        if not self._store.get("ai_findings_enabled", True):
            return

        risky_only = self._store.get("ai_explain_risky_only")
        eligible = []
        for e in entities:
            if e.ai_status in ("ready", "done", "analyzing", "running", "pending"):
                continue
            # Never explain protected entities
            if e.risk == "Protected":
                e.ai_status = "disabled"
                continue
            if risky_only and e.risk == "Safe":
                e.ai_status = "disabled"
                continue
            e.ai_status = "pending"
            eligible.append(e)

        if not eligible:
            return

        # Sort entities: Risk first, then by size descending
        eligible.sort(key=_sort_key)
        with self._lock:
            self._queue.extend(eligible)
            self._total_queued += len(eligible)

    def _settings_snapshot(self):
        defaults = dict(ai_endpoint="http://127.0.0.1:11434", ai_model="",
                        ai_tone="Neutral", ai_length="Standard",
                        ai_explanation_language="English", ai_timeout=180,
                        ai_max_concurrent=3)
        return {key: self._store.get(key, value) for key, value in defaults.items()}

    def start(self, run_mode: str = "new", force: bool = False):
        """Start a run, or queue its start until cancelled requests have exited."""
        with self._work_changed:
            if self._running:
                if self._cancel.is_set() and self._queue:
                    self._restart = (run_mode, force)
                self._work_changed.notify_all()
                return
            if not force and not self._store.get("ai_findings_enabled", True):
                self.log_line.emit("[ai] disabled · findings explanations off")
                return
            settings = self._settings_snapshot()
            if not settings["ai_model"] or not self._queue:
                return
            self._run_mode = run_mode
            # Never clear an event a previous request still holds.
            self._cancel = threading.Event()
            run = _Run(self._cancel, run_mode, settings, self._session_id)
            self._run = run
            self._running = True
            self._total_done = self._total_failed = 0
            self._total_queued = len(self._queue)
            self._versions = {self._context_key(item): object() for item in self._queue}
            if run_mode == "new":
                self._clear_inherited_state()
            self.queue_started.emit()
            self.run_started.emit(run)
            self.activity_changed.emit()
            self.log_line.emit(f"[ai] queue started · {self._total_queued} items · model: {settings['ai_model']}")
            self._dispatcher_thread = threading.Thread(target=self._dispatcher,
                                                       args=(run,), daemon=True)
            try:
                self._dispatcher_thread.start()
            except Exception:
                self._running = False
                run.cancel.set()
                self._work_changed.notify_all()
                self.activity_changed.emit()
                raise

    def stop(self):
        """Request cancellation; ownership lasts until every request returns."""
        with self._work_changed:
            self._cancel.set()
            items = list(self._queue)
            if self._run:
                items.extend(request.item for request in self._run.requests
                             if self._versions.get(self._context_key(request.item)) is request.version)
            self._queue.clear()
            self._request_context.clear()
            self._versions.clear()
            self._restart = None
            for item in items:
                if item.ai_status in ("analyzing", "running"):
                    # The HTTP request cannot be withdrawn from the server.
                    # It stays "stopping" until it returns; see _process_one.
                    item.ai_status = "stopping"
                    self._announce(item)
                elif item.ai_status == "pending":
                    item.ai_status = "cancelled"
                    self._keep_saved_answer(item)
                    self._announce(item)
            self._work_changed.notify_all()
            cancel = self._cancel
        # Close the connections of requests already sent, so they end now
        # rather than when the server finishes answers nobody will read.
        abort_requests(cancel)
        self.log_line.emit("[ai] cancellation requested")

    def wait(self, timeout_ms: int = 3000) -> bool:
        """Join owned work without claiming a timed-out request has stopped."""
        deadline = time.monotonic() + timeout_ms / 1000
        with self._work_changed:
            while self._running:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._work_changed.wait(remaining)
            thread = self._dispatcher_thread
        if thread and thread is not threading.current_thread():
            thread.join(max(0, deadline - time.monotonic()))
            return not thread.is_alive()
        return True

    def _clear_inherited_state(self):
        """Clear any inherited AI state from previous runs.
        
        Called at the start of a fresh analysis to ensure counters
        and queue state represent only the current run.
        """
        with self._lock:
            # Reset all queued items to pending state
            for item in self._queue:
                if hasattr(item, 'ai_status'):
                    # Preserve 'disabled' (Protected items), reset others
                    if item.ai_status != "disabled":
                        item.ai_status = "pending"
                        item.ai_explanation = ""
                        item.ai_error = ""
                        item.ai_model = ""
            self._total_done = 0
            self._total_failed = 0

    @staticmethod
    def _context_key(item) -> str:
        # Not the path alone: two items listed for one folder are two
        # questions, and the later one must not cancel or answer the first.
        key = item_key(item)
        # A detailed request is a question of its own: it must not supersede,
        # or be superseded by, the quick one about the same path.
        return key + "|detailed" if is_stand_in(item) else key

    def _announce(self, item):
        """Tell the UI about *item*, after a stand-in has reported back."""
        self.finding_updated.emit(land(item))

    def _keep_saved_answer(self, item):
        """Undo a replacement that did not happen. Lock held.

        "Ask again" may overwrite the saved answer; a server that is offline
        or a click on Stop may not. The error stays, so the panel can say why
        the text did not change.
        """
        saved = self._replaced.pop(self._context_key(item), None)
        if saved and item.ai_status in ("failed", "cancelled"):
            if item.ai_status == "cancelled":
                item.ai_error = "cancelled"
            item.ai_status = "ready"
            for name, value in saved.items():
                setattr(item, name, value)

    def _take_request_context(self, item) -> dict:
        """Read and clear what the caller sent with this one request.

        Cleared on read: a folder measured once must not silently answer for
        the next pass over the same path, and a forced re-ask must not make
        every later pass bypass the cache too.
        """
        with self._lock:
            return self._request_context.pop(self._context_key(item), {})

    def explain_item(self, item, force_refresh: bool = False,
                     facts: dict | None = None) -> str:
        """Explain one Finding/SmartEntity on demand (user clicked "Ask AI").

        *force_refresh* is "Ask again": skip the stored answer and generate a
        new one, then write it over the old cache entry. Without it a re-ask
        returns the same text instantly, which is right for reopening a result
        and useless for regenerating one.

        Works for both scan modes and deliberately bypasses the global
        'ai_findings_enabled' toggle and the risky-only filter — the user
        explicitly asked about this specific item. The on-disk cache is reused
        (run_mode="restore") so a previously-seen item answers instantly.

        ``facts["detailed"]`` asks for the detailed answer: the folder is
        sampled on the worker thread, and the answer is kept and cached apart
        from the quick one.

        Returns "" when the request was queued, or a short reason code the
        caller can surface to the user:
            "no-model"  — no AI model configured in Settings
        """
        model = self._store.get("ai_model", "")
        if not model:
            self.log_line.emit("[ai] cannot explain · no model selected")
            return "no-model"

        # Read by the worker and cleared there, so a forced re-ask does not
        # make every later pass over the same item bypass the cache too.
        context = dict(facts or {})
        if context.get("detailed") and hasattr(item, "ai_detailed"):
            item = stand_in(item)
        with self._lock:
            key = self._context_key(item)
            # The cache knows the item as the scan recorded it, so it would
            # give back the very answer that was dropped as out of date.
            context["force_refresh"] = bool(force_refresh or key in self.outdated)
            if item.ai_explanation and item.ai_status in ("ready", "done"):
                self._replaced[key] = {
                    name: getattr(item, name) for name in
                    ("ai_explanation", "ai_model", "ai_language", "ai_advice")
                    if hasattr(item, name)}
            item.ai_status = "pending"
            item.ai_explanation = ""
            item.ai_error = ""
            if force_refresh:
                try:
                    item.ai_force_refresh = True
                except AttributeError:
                    pass  # Finding is a slots dataclass; context carries this flag.
            # An entry is cleared when its request runs, so anything still here
            # in bulk belongs to asks that were cancelled before they did. The
            # cost of dropping one is an answer that says "not measured".
            if len(self._request_context) > 64:
                self._request_context.clear()
            self._request_context[self._context_key(item)] = context
            self._versions[self._context_key(item)] = object()
            self._queue = [queued for queued in self._queue
                           if self._context_key(queued) != self._context_key(item)]
            self._queue.insert(0, item)  # front of queue — the user is waiting
            self._total_queued += 1
            self._work_changed.notify_all()
        land(item)
        name = getattr(item, "name", "item")
        self.log_line.emit(f"[ai] ask · {name}")
        if not self._running or self._cancel.is_set():
            # force=True so this runs even when bulk explanations are disabled.
            self.start(run_mode="restore", force=True)
        return ""

    # ── Internals ───────────────────────────────────────────

    def _make_request(self, item, run=None):
        with self._lock:
            run = run or self._run or _Run(self._cancel, self._run_mode,
                                           self._settings_snapshot(), self._session_id)
            key = self._context_key(item)
            version = self._versions.setdefault(key, object())
            context = self._take_request_context(item)
            if getattr(item, "ai_force_refresh", False):
                context["force_refresh"] = True
                item.ai_force_refresh = False
            return _Request(run, item, version, context)

    def _current_request(self, request):
        return (not request.run.cancel.is_set()
                and self._versions.get(self._context_key(request.item)) is request.version
                and request.run.session_id == self._session_id
                and (self._run is None or request.run is self._run))

    def _publish(self, request, result):
        with self._lock:
            if not self._current_request(request):
                return
            for name in ("ai_status", "ai_explanation", "ai_error", "ai_model",
                         "ai_language", "ai_updated_at", "ai_advice"):
                if hasattr(result, name):     # a Finding has no ai_advice
                    setattr(request.item, name, getattr(result, name))
            if result.ai_status in ("ready", "failed", "cancelled"):
                if result.ai_status == "ready":
                    self._replaced.pop(self._context_key(request.item), None)
                    self.outdated.discard(self._context_key(request.item))
                self._keep_saved_answer(request.item)
            if not request.counted and result.ai_status in ("ready", "failed"):
                request.counted = True
                if result.ai_status == "ready":
                    self._total_done += 1
                else:
                    self._total_failed += 1
                    request.run.failed += 1
            self._updated_internal.emit(request)

    def _write_cache(self, request, writer, *args):
        # Serialize the last ownership check with cancellation/supersession.
        with self._lock:
            if self._current_request(request):
                writer(*args)

    def _deliver_update(self, request):
        with self._lock:
            if self._current_request(request):
                self._announce(request.item)

    def _deliver_finished(self, run):
        self.run_finished.emit(run)
        if (run.completed and self._run is run and not run.cancel.is_set() and not self.is_running
                and run.session_id == self._session_id):
            self.queue_finished.emit()

    def _deliver_progress(self, run):
        if self._run is run and not run.cancel.is_set() and run.session_id == self._session_id:
            self.queue_progress.emit(self._total_done, self._total_queued,
                                     self._active_count, self._total_failed)

    def _dispatcher(self, run):
        """Keep the global slot until every thread owned by this run is joined."""
        acquired = False
        completed = False
        try:
            waited = 0
            while not run.cancel.is_set() and waited < 1800:
                if _AI_GLOBAL_LOCK.acquire(timeout=1):
                    acquired = True
                    break
                waited += 1
                if waited == 5:
                    self.log_line.emit("[ai] waiting for another AI job to finish…")
            if not acquired:
                if waited >= 1800:
                    self.log_line.emit("[ai] gave up waiting for the AI slot — run AI again to retry")
                return
            limit = max(1, int(run.settings["ai_max_concurrent"]))
            with self._work_changed:
                while not run.cancel.is_set():
                    if self._queue and self._retire_if_stale(run):
                        break
                    if self._queue and run.active < limit:
                        item = self._queue.pop(0)
                        if item.ai_status == "disabled":
                            continue
                        request = self._make_request(item, run)
                        run.requests.append(request)
                        run.active += 1
                        request.in_flight = run.active
                        self._active_count = run.active
                        thread = threading.Thread(target=self._process_one,
                                                  args=(request,), daemon=True)
                        try:
                            thread.start()
                        except Exception as exc:
                            run.active -= 1
                            self._active_count = run.active
                            result = copy.copy(item)
                            result.ai_status, result.ai_error = "failed", str(exc)
                            self._publish(request, result)
                        else:
                            run.workers.append(thread)
                        continue
                    if not self._queue and run.active == 0:
                        completed = True
                        break
                    self._work_changed.wait()
        finally:
            # HTTP cancellation is cooperative. A timeout belongs to the HTTP
            # request, not to a second, shorter dispatcher deadline.
            for thread in run.workers:
                thread.join()
            if acquired:
                _AI_GLOBAL_LOCK.release()
            with self._work_changed:
                self._running = False
                self._active_count = 0
                restart = self._restart
                self._restart = None
                run.workers.clear()
                run.requests.clear()
                if self._queue and (restart or completed):
                    self.start(*(restart or (run.mode, True)))
                self._work_changed.notify_all()
            run.completed = completed
            self._finished_internal.emit(run)
            if completed:
                self.log_line.emit(
                    f"[ai] queue finished — {self._total_done} explained, "
                    f"{self._total_failed} failed")
            self.activity_changed.emit()

    def _process_one(self, request):
        try:
            if isinstance(request.item, SmartEntity):
                self._explain_entity(request.item, request)
            else:
                self._explain(request.item, request)
        except Exception as exc:
            result = copy.copy(request.item)
            result.ai_status, result.ai_error = "failed", str(exc)
            self._publish(request, result)
        finally:
            with self._work_changed:
                request.run.active -= 1
                self._active_count = request.run.active
                stopped = (request.item.ai_status == "stopping"
                           and self._versions.get(self._context_key(request.item)) is None)
                if stopped:
                    request.item.ai_status = "cancelled"
                    self._keep_saved_answer(request.item)
                self._work_changed.notify_all()
            if stopped:
                self._stopped_internal.emit(request.item)
            self._progress_internal.emit(request.run)

    def _retire_if_stale(self, run) -> bool:
        """End *run* if the AI settings changed since it began. Lock held.

        Every request takes its endpoint and model from its run. A run that
        outlived a change in Settings kept sending new requests, an Ask AI
        among them, to the old server and model. Requests already sent finish
        there and are discarded; their items rejoin the queue, which a new run
        reading the current settings takes over.
        """
        if self._settings_snapshot() == run.settings:
            return False
        queued = {self._context_key(item) for item in self._queue}
        for request in run.requests:
            item = request.item
            if (item.ai_status in ("analyzing", "running")
                    and self._versions.get(self._context_key(item)) is request.version
                    and self._context_key(item) not in queued):
                item.ai_status = "pending"
                self._queue.append(item)
                queued.add(self._context_key(item))
        self._restart = ("restore", True)
        run.cancel.set()
        abort_requests(run.cancel)
        self.log_line.emit("[ai] settings changed · continuing with the current model")
        return True

    def _halt_offline(self, run, error: str):
        """End *run*'s batch: the server is not answering, so every queued
        request would fail the same way, one connection attempt at a time."""
        with self._work_changed:
            if run is not self._run or run.cancel.is_set() or not self._queue:
                return
            skipped = [item for item in self._queue if item.ai_status == "pending"]
            self._queue.clear()
            for item in skipped:
                self._versions.pop(self._context_key(item), None)
                item.ai_status = "failed"
                item.ai_error = error
                self._keep_saved_answer(item)
            self._total_failed += len(skipped)
            run.failed += len(skipped)
            self._work_changed.notify_all()
        for item in skipped:
            self._stopped_internal.emit(item)
        self.log_line.emit(f"[ai] stopped · AI server offline · {len(skipped)} item(s) not attempted")

    def _explain(self, finding: Finding, request=None):
        """Run the actual explanation for one finding."""
        request = request or self._make_request(finding)
        finding = copy.copy(finding)
        if not self._current_request(request):
            return

        endpoint = request.run.settings.get("ai_endpoint")
        model = request.run.settings.get("ai_model", "")
        tone = request.run.settings.get("ai_tone", "neutral")
        length = request.run.settings.get("ai_length", "standard")
        language = request.run.settings.get("ai_explanation_language", "English")
        timeout = _request_timeout(request.run.settings, request.in_flight,
                                   detailed=bool(request.context.get("detailed")))
        use_cache = True

        if not model:
            finding.ai_status = "failed"
            finding.ai_error = "no model selected"
            self.log_line.emit(f"[ai] skip {finding.name} — no model selected")
            self._publish(request, finding)
            return

        # Check cache first (language-aware) - behavior depends on run_mode
        # NEW runs: completely bypass cache (fresh analysis)
        # RESUME/RESTORE: allow cache reuse
        # "Ask again" clears the stored answer for this one item. The write
        # below still happens, so the regenerated text replaces the entry
        # rather than leaving the old one behind it.
        context = request.context
        length, cache_length = _depth(context, length)
        force_refresh = bool(context.get("force_refresh")
                             or getattr(finding, "ai_force_refresh", False))
        if force_refresh and hasattr(finding, "ai_force_refresh"):
            finding.ai_force_refresh = False
        if use_cache and not force_refresh and request.run.mode != "new":
            cached = _load_cached(finding, model, tone, cache_length, language)
            if cached:
                finding.ai_status = "ready"
                finding.ai_explanation = cached
                finding.ai_model = model
                finding.ai_language = language
                finding.ai_updated_at = time.time()
                self.log_line.emit(f"[ai] cached · {finding.name}")
                self._publish(request, finding)
                return

        # Build prompt
        # A folder's own size is not the size of what is in it: the scanner
        # records directories as 0 bytes on purpose, so "Size: 0 B" reached the
        # model as the one hard number in the prompt and it duly reported empty
        # folders. Whatever the caller measured wins; nothing at all is sent as
        # unknown rather than as zero.
        measured_bytes = int(context.get("size_bytes", -1))
        if measured_bytes < 0:
            measured_bytes = -1 if finding.is_dir else finding.size_bytes
        size_text = (_format_size(measured_bytes) if measured_bytes > 0
                     else finding.size)
        prompt = build_prompt(
            path=finding.path,
            name=finding.name,
            is_dir=finding.is_dir,
            size=size_text,
            size_bytes=measured_bytes,
            file_count=int(context.get("file_count", 0) or 0),
            folder_count=int(context.get("folder_count", 0) or 0),
            category=finding.category,
            risk=finding.risk,
            risk_reason=str(finding.risk_reason or ""),
            source_rule=finding.source_rule,
            tone=tone,
            length=length,
            language=language,
            contents_sample=_contents_sample(context, finding.path, request),
        )

        finding.ai_status = "analyzing"
        finding.ai_model = model
        finding.ai_language = language
        self._publish(request, finding)
        self.log_line.emit(f"[ai] analyzing {finding.name}")

        t0 = time.time()
        ok, result = checked(lambda text: generate(
            endpoint=endpoint,
            model=model,
            prompt=text,
            timeout=timeout,
            cancel_flag=request.run.cancel,
            options=_gen_options(length),
        ), prompt, language)
        duration = time.time() - t0

        if not self._current_request(request):
            finding.ai_status = "cancelled"
            self._publish(request, finding)
            return

        if ok:
            finding.ai_status = "ready"
            finding.ai_explanation = result
            finding.ai_language = language
            finding.ai_updated_at = time.time()
            self.log_line.emit(
                f"[ai] completed {finding.name} in {duration:.1f}s"
            )

            if use_cache:
                self._write_cache(request, _save_cached, finding, model, tone, cache_length, language, result)
        else:
            finding.ai_status = "failed"
            finding.ai_error = result
            if ai_error_kind(result) == AI_ERROR_OFFLINE:
                self._halt_offline(request.run, result)
            if "emergency timeout" in result:
                self.log_line.emit(
                    f"[ai] emergency timeout {finding.name} after {duration:.1f}s"
                )
            else:
                self.log_line.emit(
                    f"[ai] error · {finding.name} · {result} · {duration:.1f}s"
                )

        self._publish(request, finding)

    def _explain_entity(self, entity: SmartEntity, request=None):
        """Run AI explanation for one SmartEntity."""
        request = request or self._make_request(entity)
        entity = copy.copy(entity)
        if not self._current_request(request):
            return

        endpoint = request.run.settings.get("ai_endpoint")
        model = request.run.settings.get("ai_model", "")
        tone = request.run.settings.get("ai_tone", "neutral")
        length = request.run.settings.get("ai_length", "standard")
        language = request.run.settings.get("ai_explanation_language", "English")
        timeout = _request_timeout(request.run.settings, request.in_flight,
                                   detailed=bool(request.context.get("detailed")))
        use_cache = True

        if not model:
            entity.ai_status = "failed"
            entity.ai_error = "no model selected"
            self.log_line.emit(f"[ai] skip {entity.name} — no model selected")
            self._publish(request, entity)
            return

        # Check cache (language-aware) - behavior depends on run_mode
        # NEW runs: completely bypass cache (fresh analysis)
        # RESUME/RESTORE: allow cache reuse
        # "Ask again" clears the stored answer for this one item. The write
        # below still happens, so the regenerated text replaces the entry
        # rather than leaving the old one behind it.
        context = request.context
        length, cache_length = _depth(context, length)
        force_refresh = bool(context.get("force_refresh")
                             or getattr(entity, "ai_force_refresh", False))
        if force_refresh and hasattr(entity, "ai_force_refresh"):
            entity.ai_force_refresh = False
        if use_cache and not force_refresh and request.run.mode != "new":
            cached = _load_entity_cached(entity, model, tone, cache_length, language)
            if cached:
                entity.ai_status = "ready"
                entity.ai_explanation, entity.ai_advice = split_advice(cached)
                entity.ai_model = model
                entity.ai_language = language
                entity.ai_updated_at = time.time()
                self.log_line.emit(f"[ai] cached · {entity.name}")
                self._publish(request, entity)
                return

        from app.models.deletion_scope import as_whole
        from app.models.smart_entity import ENTITY_TYPES
        # The figures the panel shows beside the answer.
        shown = as_whole({key: getattr(entity, key, None) for key in (
            "entity_type", "size", "size_bytes", "contained_bytes",
            "file_count", "contained_files", "folder_count")})
        prompt = build_entity_prompt(
            path=entity.path,
            name=entity.name,
            entity_type=entity.entity_type,
            entity_type_label=ENTITY_TYPES.get(entity.entity_type, entity.entity_type),
            size=shown["size"],
            size_bytes=int(shown["size_bytes"] or 0),
            file_count=shown["file_count"],
            folder_count=shown["folder_count"],
            category=entity.category,
            risk=entity.risk,
            risk_reason=str(entity.risk_reason or ""),
            children_sample=entity.children_sample,
            parent_app=entity.parent_app,
            is_internal=entity.is_internal,
            app_version=entity.app_version,
            app_publisher=entity.app_publisher,
            tone=tone,
            length=length,
            language=language,
            contents_sample=_contents_sample(context, entity.path, request),
        )

        entity.ai_status = "analyzing"
        entity.ai_model = model
        entity.ai_language = language
        self._publish(request, entity)
        self.log_line.emit(f"[ai] analyzing {entity.name}")

        t0 = time.time()
        ok, result = checked(lambda text: generate(
            endpoint=endpoint,
            model=model,
            prompt=text,
            timeout=timeout,
            cancel_flag=request.run.cancel,
            options=_gen_options(length),
        ), prompt, language)
        duration = time.time() - t0

        if not self._current_request(request):
            entity.ai_status = "cancelled"
            self._publish(request, entity)
            return

        if ok:
            entity.ai_status = "ready"
            entity.ai_explanation, entity.ai_advice = split_advice(result)
            entity.ai_language = language
            entity.ai_updated_at = time.time()
            self.log_line.emit(
                f"[ai] completed {entity.name} in {duration:.1f}s"
            )
            if use_cache:
                self._write_cache(request, _save_entity_cached, entity, model, tone, cache_length, language, result)
        else:
            entity.ai_status = "failed"
            entity.ai_error = result
            if ai_error_kind(result) == AI_ERROR_OFFLINE:
                self._halt_offline(request.run, result)
            if "emergency timeout" in result:
                self.log_line.emit(
                    f"[ai] emergency timeout {entity.name} after {duration:.1f}s"
                )
            else:
                self.log_line.emit(
                    f"[ai] error · {entity.name} · {result} · {duration:.1f}s"
                )

        self._publish(request, entity)


# ── Entity cache helpers ──────────────────────────────────────────

def _entity_cache_hash(entity, model: str, tone: str, length: str, language: str = "English") -> str:
    raw = f"{entity.cache_key}|{model}|{tone}|{length}|{language}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def _load_entity_cached(entity, model: str, tone: str, length: str, language: str = "English") -> Optional[str]:
    h = _entity_cache_hash(entity, model, tone, length, language)
    p = _cache_dir() / f"ent_{h}.json"
    if p.exists():
        try:
            with open(p, "r", encoding="utf-8") as f:
                data = json.load(f)
            return data.get("explanation", None)
        except Exception:
            pass
    return None


def _save_entity_cached(entity, model: str, tone: str, length: str, language: str, explanation: str):
    h = _entity_cache_hash(entity, model, tone, length, language)
    d = _cache_dir()
    try:
        d.mkdir(parents=True, exist_ok=True)
        p = d / f"ent_{h}.json"
        with open(p, "w", encoding="utf-8") as f:
            json.dump({
                "path": entity.path,
                "entity_type": entity.entity_type,
                "model": model,
                "tone": tone,
                "length": length,
                "language": language,
                "explanation": explanation,
                "ts": time.time(),
            }, f)
    except OSError:
        pass
