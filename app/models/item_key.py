"""Which item is which.

A path is not enough. The loose files of one folder are split by kind, so
C:/Users/<u>/AppData/Local/Temp is listed as logs, documents, media and a
mixed rest: four findings, one path. On a real scan 18 paths held 42 findings.
Everything that must reach one of them, such as an AI answer, a tick or a
click, goes by this key.

No finding shares both path and type with another on any scan seen so far. If
two ever do, the lookups built on this return nothing instead of a guess.
"""
from __future__ import annotations

#: Two items answer to one key, so the key identifies neither.
AMBIGUOUS = object()


def _read(item, name: str) -> str:
    value = item.get(name) if isinstance(item, dict) else getattr(item, name, "")
    return value or ""


def item_key(item) -> str:
    """The key of a finding, as a live object or as its display dict.

    ``stored_type`` is the type the scan saved, kept on a display dict whose
    shown type was corrected: the live object still has the old one.
    """
    path = _read(item, "path").replace("\\", "/").rstrip("/").lower()
    kind = ("group" if isinstance(item, dict) and item.get("is_group")
            else _read(item, "stored_type") or _read(item, "entity_type"))
    return f"{path}|{kind}" if path else ""


def answer_key(item) -> str:
    """The key of the finding *item*'s AI answer is kept with.

    A group is only a way of listing things. When its folder is itself a
    finding, the group shows that finding's answer.
    """
    return (item.get("answer_key", "") if isinstance(item, dict) else "") or item_key(item)


def index_by_key(items) -> dict:
    """``{key: item}``, with AMBIGUOUS where two items share a key."""
    found: dict = {}
    for item in items:
        if key := item_key(item):
            found[key] = AMBIGUOUS if key in found else item
    return found
