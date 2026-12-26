"""What was learned about a scan after it was saved.

A scan is written once, when it completes. Comparing one more drive and asking
the AI come later, often much later, and used to be lost with the window. They
are kept in a small file of their own beside the scan (later_<id>.json), so the
scan itself stays as it was recorded: writing it again would also write down
whatever a cleanup has done to the rows on screen since.

Every answer carries a stamp of the files it is about, and every copy in a
duplicate group its size and date, so ScanState can drop what is out of date
when the scan is opened again (see services/unchanged.py).
"""
from __future__ import annotations

import threading
import time

from app.models.ai_answers import DETAILED, IN_PROGRESS, QUICK, answers_of, counts_of
from app.models.item_key import item_key
from app.services.unchanged import stamp


def about(item) -> tuple:
    """(path, files) an answer about *item* depends on."""
    copies = [row.get("path", "") for row in getattr(item, "duplicate_locations", None) or []
              if isinstance(row, dict)]
    return item.path, tuple(copies or getattr(item, "removable_file_paths", None) or ())


class LaterResults:
    """The later results of one session, and the file they are kept in."""

    def __init__(self, session_id: str, saved: dict | None = None):
        saved = saved or {}
        self.session_id = session_id
        self.dirty = False
        # Once a comparison was made, its groups are the ones that count.
        self.has_groups = "groups" in saved
        #: {(item key, QUICK or DETAILED): the answer, with its stamp}
        self.answers: dict = {(row.get("key", ""), row.get("kind", QUICK)): dict(row)
                              for row in saved.get("answers") or [] if isinstance(row, dict)}
        self._lock = threading.Lock()
        self._asked = self._written = 0

    def take_answers(self, item) -> bool:
        """Remember what the AI said about *item*. True when that is news."""
        key, news = item_key(item), False
        view = {name: getattr(item, name, "") for name in (
            "ai_status", "ai_explanation", "ai_language", "ai_advice")}
        view["ai_detailed"] = getattr(item, "ai_detailed", None)
        for kind, answer in answers_of(view).items():
            if (not key or not answer.get("text")
                    or answer.get("status") in IN_PROGRESS):
                continue
            row = {"key": key, "kind": kind, "text": answer["text"],
                   "language": answer.get("language", ""), "advice": answer.get("advice", ""),
                   "model": (getattr(item, "ai_model", "") if kind == QUICK
                             else answer.get("model", "")),
                   "updated_at": getattr(item, "ai_updated_at", 0.0) if kind == QUICK else 0.0}
            old = self.answers.get((key, kind))
            if old is None or any(old.get(name) != value for name, value in row.items()):
                self.answers[key, kind] = dict(row, about=about(item))
                news = True
        return news

    def drop_answer(self, key: str, kind: str) -> None:
        self.answers.pop((key, kind), None)

    def ai_counts(self, items) -> tuple[int, int, int]:
        """counts_of(*items*), and what was asked about anything else.

        A file inside a folder is explained too, and is no item of its own.
        """
        explained, asked, waiting = counts_of(items)
        keys = {key for (key, _kind), row in list(self.answers.items()) if row.get("text")}
        others = len(keys.difference(map(item_key, items))) if keys else 0
        return explained + others, asked + others, waiting

    def save(self, entities: list, write: bool = True, ai_counts: tuple | None = None):
        """The work of saving, to be run off the UI thread.

        Stamps are taken even without *write*: during a long AI
        run the file waits for the end, but what an answer was about is what
        was there when it came.
        """
        self._asked += 1
        turn, at = self._asked, time.time()
        answers = list(self.answers.values())
        groups = ([e for e in entities if e.entity_type == "duplicate_group"]
                  if self.has_groups else None)

        def _work():
            try:
                for row in answers:
                    what = row.get("about")
                    if what is not None:
                        row["stamp"] = stamp(*what)
                        row.pop("about", None)
                if not write:
                    return
                from app.state.session_store import save_later_results
                with self._lock:
                    if turn < self._written:
                        return              # a newer one was faster
                    self._written = turn
                    save_later_results(
                        self.session_id, [dict(row) for row in answers],
                        None if groups is None else [g.to_dict() for g in groups], at, ai_counts)
            except Exception as exc:
                from app.state.session_store import report_save_failure
                report_save_failure("saving later results", exc)
        return _work


def stale_answers(asked: list, should_stop=lambda: False) -> list:
    """The (key, kind) of those *asked* about whose files changed since."""
    seen: dict = {}
    stale = []
    for key, kind, saved, what in asked:
        if should_stop():
            break
        if what not in seen:
            seen[what] = stamp(*what)
        if saved and seen[what] and seen[what] != saved:
            stale.append((key, kind))
    return stale


def forget_answer(item, kind: str) -> None:
    if kind == DETAILED:
        item.ai_detailed = {}
        return
    item.ai_status, item.ai_explanation, item.ai_error = "none", "", ""
    item.ai_model = item.ai_language = ""
    item.ai_updated_at = 0.0
    if hasattr(item, "ai_advice"):
        item.ai_advice = ""
