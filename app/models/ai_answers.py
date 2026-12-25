"""The two answers an item can hold: a quick one and a detailed one.

They used to share one field, so asking for the detailed one threw the quick
one away. The quick answer stays in the item's own ``ai_*`` fields, which the
bulk pass, the counters and saved sessions already read. The detailed one is a
small dict in ``ai_detailed``, empty for nearly every item.

A detailed request travels through the AI queue as a *stand-in*: a copy of the
item with empty ``ai_*`` fields. Everything the queue does with an item, such
as cancelling, failing or retiring it, then works unchanged, and ``land``
copies the outcome back.
"""
from __future__ import annotations

import copy

QUICK = "quick"
DETAILED = "detailed"

IN_PROGRESS = ("pending", "analyzing", "running", "stopping")
EXPLAINED = ("ready", "done")
# "none" and "disabled" mean nobody asked, which is not work that is waiting.
ASKED = EXPLAINED + IN_PROGRESS + ("failed", "error", "cancelled")


def counts_of(items) -> tuple[int, int, int]:
    """(explained, asked about, still in progress) among *items*, each once.

    Either answer counts, whoever asked for it: the automatic pass or a click on
    Ask AI. *items* are display dicts or the live objects.
    """
    explained = asked = waiting = 0
    for item in items:
        get = item.get if isinstance(item, dict) else (
            lambda name, default=None, item=item: getattr(item, name, default))
        states = (get("ai_status", ""), (get("ai_detailed", None) or {}).get("status", ""))
        explained += any(state in EXPLAINED for state in states)
        asked += any(state in ASKED for state in states)
        waiting += any(state in IN_PROGRESS for state in states)
    return explained, asked, waiting


def stand_in(item):
    """A copy of *item* that carries its detailed answer in the ai_* fields."""
    twin = copy.copy(item)
    saved = getattr(item, "ai_detailed", None) or {}
    twin.ai_status = saved.get("status", "none")
    twin.ai_explanation = saved.get("text", "")
    twin.ai_error = saved.get("error", "")
    for name, key in (("ai_model", "model"), ("ai_language", "language"),
                      ("ai_advice", "advice")):
        if hasattr(twin, name):
            setattr(twin, name, saved.get(key, ""))
    twin._detail_of = item
    return twin


def is_stand_in(item) -> bool:
    return getattr(item, "_detail_of", None) is not None


def land(item):
    """Copy a stand-in's state to its item. Returns the item to announce."""
    owner = getattr(item, "_detail_of", None)
    if owner is None:
        return item
    owner.ai_detailed = {
        "status": item.ai_status, "text": item.ai_explanation,
        "error": item.ai_error, "model": getattr(item, "ai_model", ""),
        "language": getattr(item, "ai_language", "")}
    if getattr(item, "ai_advice", ""):
        owner.ai_detailed["advice"] = item.ai_advice
    return owner


def saved_detail(value) -> dict:
    """A stored detailed answer, or {} when it never finished."""
    value = value if isinstance(value, dict) else {}
    if not value.get("text"):
        return {}
    return dict(value, status="ready")


def answers_of(entity: dict) -> dict:
    """{QUICK: {...}, DETAILED: {...}} from an item's display dict."""
    return {
        QUICK: {"status": entity.get("ai_status", "none"),
                "text": entity.get("ai_explanation", ""),
                "error": entity.get("ai_error", ""),
                "language": entity.get("ai_language", ""),
                "advice": entity.get("ai_advice", "")},
        DETAILED: dict(entity.get("ai_detailed") or {}),
    }


def advice_of(entity: dict) -> str:
    """The more careful of the two answers' advice, or "" when neither gave any.

    Answers saved before the models were asked for one say nothing here.
    """
    from app.services.ai_answer import ADVICE
    given = {answer.get("advice", "") for answer in answers_of(entity).values()
             if answer.get("text")}
    return next((word for word in ADVICE if word in given), "")
