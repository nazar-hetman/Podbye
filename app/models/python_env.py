"""What lies inside a Python environment is a part of it, not an item.

Deleting site-packages, or a folder in it, leaves an environment that is still
there and no longer works. The environment can go as a whole; its parts are
never offered. Goes by the path alone, so it holds for a scan saved before
environments were recognised as well.
"""
from __future__ import annotations

import re

PART_REASON = ("Part of a Python environment. Without it the environment is "
               "still there, but does not work.")

_PACKAGES = ("/site-packages/", "/dist-packages/")
# The other folders of an environment, under the names environments are given.
_IN_ENV = re.compile(r"/(\.?conda-env|\.?venv|(mini|ana)conda3?/envs/[^/]+|\.conda/envs/[^/]+)/"
                     r"(lib|lib64|dlls|library|scripts|include|share|conda-meta|tcl|etc)/")


def is_part(path: str) -> bool:
    """True for site-packages, for Lib and its like in an environment that can be
    told by its name, and for anything in them."""
    norm = (path or "").replace("\\", "/").rstrip("/").lower() + "/"
    return any(name in norm for name in _PACKAGES) or bool(_IN_ENV.search(norm))


def is_part_row(entity: dict) -> bool:
    """True for a finding that is such a part. Copies of a file are judged
    copy by copy elsewhere (see duplicate_copies)."""
    return (entity.get("entity_type") != "duplicate_group" and not entity.get("is_group")
            and is_part(entity.get("path", "")))
