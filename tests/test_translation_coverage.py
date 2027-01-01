"""Every user-facing string must be translatable, and stay translated.

Two failures look identical to a user but have different causes:
  1. the string never reaches tr()          -> untranslatable in EVERY language
  2. it reaches tr() but the locale lacks it -> falls back to English

A third is invisible to tooling: tr(variable) cannot be discovered by any
static scan, so those tables are checked explicitly below.
"""
import ast
import io
import json
import pathlib

import pytest

APP = pathlib.Path(__file__).resolve().parents[1] / "app"
LOCALES = APP / "locales"


def _runtime_tr_keys() -> set[str]:
    """Strings that reach tr() from a table rather than as a literal.

    The sidebar renders its sections and nav items with ``tr(section)`` and
    ``tr(name)``, so the AST scan below — which only sees ``tr("...")`` —
    never knew those keys existed. Three of them shipped untranslated behind
    a coverage report that read 100%: WORKSTATION and SYSTEM in Spanish,
    German and Polish.

    Any other table fed straight to tr() belongs here too.
    """
    from app.widgets.sidebar import Sidebar

    keys: set[str] = set()
    for section, items in Sidebar.NAV_ITEMS.items():
        keys.add(section)
        keys.update(name for name, _icon, _shortcut in items)

    # startup_control.describe_unsupported() returns the sentence and the
    # inspector wraps it in tr(). The AST scan sees tr(<call>) and learns
    # nothing, so without this these ship in English on every locale and the
    # coverage report still reads 100% - the exact failure this function was
    # written for.
    from app.services import startup_control
    for source in ("run_hklm", "run_hklm_wow", "startup_folder_common",
                   "scheduled_task", "packaged_app", "service"):
        keys.add(startup_control.describe_unsupported(source))
    keys.add("App package (Store or MSIX)")     # shown through _startup_source_text
    return keys


def _tr_keys() -> set[str]:
    """Every string the app asks tr() for — literals plus the table-driven
    ones that an AST scan cannot see."""
    keys: set[str] = _runtime_tr_keys()
    for path in APP.rglob("*.py"):
        if "__pycache__" in str(path):
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            # tr_count() takes its key the same way: its strings were
            # invisible here, so a missing count template passed.
            if (isinstance(node, ast.Call)
                    and getattr(node.func, "id", "") in ("tr", "tr_count")
                    and node.args
                    and isinstance(node.args[0], ast.Constant)
                    and isinstance(node.args[0].value, str)):
                keys.add(node.args[0].value)
    return keys


def _table(code: str) -> dict:
    with io.open(LOCALES / f"{code}.json", encoding="utf-8") as fh:
        return {k: v for k, v in json.load(fh).items() if not k.startswith("__")}


def _rule_strings() -> set[str]:
    """Cleanup rule text, reached as tr(rule["intro"]) — invisible to a scan."""
    from app.services import cleanup_result_classifier as c
    out: set[str] = set()
    for rule in list(c._EXPECTED_RULES.values()) + [c._fallback_expected_rule()]:
        out.add(rule["intro"])
        out.add(rule["context"])
        out.update(rule["actions"])
    return out


def test_ukrainian_is_complete():
    """Ukrainian is the reference locale — it must not regress."""
    missing = sorted(k for k in _tr_keys() if not _table("uk").get(k))
    assert not missing, (
        f"{len(missing)} untranslated Ukrainian strings, e.g. {missing[:5]}")


@pytest.mark.parametrize("code", ["de", "es", "fr", "pl"])
def test_language_in_the_picker_is_complete(code):
    """German, Spanish and Polish are offered beside Ukrainian, so they are
    held to the same line: every string tr() is asked for, literal or not."""
    table = _table(code)
    wanted = _tr_keys() | _rule_strings()
    for keys in _dynamic_tables().values():
        wanted |= keys
    missing = sorted(k for k in wanted if not table.get(k))
    assert not missing, (
        f"{len(missing)} untranslated {code} strings, e.g. {missing[:5]}")


@pytest.mark.parametrize("code", ["uk", "fr", "de", "es", "pl"])
def test_cleanup_rule_text_is_translated(code):
    """These are the explanations shown after a cleanup. They reach tr() via a
    variable, so no static check would ever notice them going missing."""
    table = _table(code)
    missing = sorted(k for k in _rule_strings() if not table.get(k))
    assert not missing, f"{code}: untranslated cleanup rule text: {missing[:3]}"


@pytest.mark.parametrize("code", ["uk", "fr", "de", "es", "pl"])
def test_destructive_action_strings_are_translated(code):
    """A user must never be asked to confirm deleting files in a language they
    did not choose. These are the strings attached to irreversible actions."""
    critical = [
        "Move to Recycle Bin", "Confirm Cleanup",
        "Confirm permanent deletion", "Permanently delete listed items",
        "These items could not be recycled. Permanent deletion bypasses the Recycle Bin "
        "and cannot be undone. Listed folders include all their verified contents.",
        "Run uninstaller", "Safe", "Optional", "Review", "Protected",
        "Cancel", "Recycle Bin",
    ]
    table = _table(code)
    missing = [k for k in critical if not table.get(k)]
    assert not missing, f"{code}: untranslated destructive-action text: {missing}"


@pytest.mark.parametrize("code", ["uk", "fr", "de", "es", "pl"])
def test_placeholders_survive_translation(code):
    """A translation that drops or renames {a placeholder} raises at format
    time — or worse, silently prints the wrong number."""
    import re
    table = _table(code)
    bad = []
    for key, value in table.items():
        want = set(re.findall(r"\{(\w+)", key))
        got = set(re.findall(r"\{(\w+)", value))
        # "the smallest item" needs no number.
        if want != got and not (key.endswith(".__one") and want - got <= {"n", "count"}):
            bad.append(f"{key[:40]!r}: expected {sorted(want)}, got {sorted(got)}")
    assert not bad, f"{code}: placeholder mismatch —\n  " + "\n  ".join(bad[:5])


def test_no_new_untranslatable_ui_strings():
    """A literal passed straight to a UI sink can never be translated, in any
    language. Only the product wordmark is allowed to stay hardcoded."""
    import re

    SINKS = ("setText", "setToolTip", "setPlaceholderText", "setWindowTitle",
             "QLabel", "QPushButton", "QCheckBox", "QRadioButton")
    SKIP = re.compile(
        r"^[\s\W\d_]*$|^[a-z_]+$|^\{[^}]*\}$"
        r"|font|color|border|background|padding|margin|px|rgba|#[0-9a-fA-F]{3,8}"
        r"|^https?:|\|/|\.json$|\.log$|\.db$|^%|^C:", re.IGNORECASE)
    ALLOWED = {"PODBYE", "PODBYE · LOCAL SYSTEM ANALYSIS"}

    offenders = []
    for path in APP.rglob("*.py"):
        if "__pycache__" in str(path):
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            fn = getattr(node.func, "attr", "") or getattr(node.func, "id", "")
            if fn not in SINKS:
                continue
            for arg in node.args:
                text = None
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                    text = arg.value.strip()
                elif isinstance(arg, ast.JoinedStr):
                    lit = "".join(v.value for v in arg.values
                                  if isinstance(v, ast.Constant)
                                  and isinstance(v.value, str)).strip()
                    text = lit if len(lit) >= 8 else None
                if not text or len(text) < 3 or SKIP.search(text) or text in ALLOWED:
                    continue
                offenders.append(f"{path.name}:{node.lineno} {text[:50]!r}")
    assert not offenders, (
        "user-facing text not wrapped in tr() —\n  " + "\n  ".join(offenders))


# ── strings reached through tr(variable) ─────────────────────────
# These live in lookup tables, so no static scan finds them — and they are the
# most visible text in Findings. They were entirely untranslated (entity type
# labels 0/40 in BOTH languages) while the audit still reported "100%".


def _file_labels() -> set[str]:
    """The third value of every answer categorize() can give."""
    tree = ast.parse((APP / "models" / "finding.py").read_text(encoding="utf-8"))
    return {node.value.elts[2].value for node in ast.walk(tree)
            if isinstance(node, ast.Return) and isinstance(node.value, ast.Tuple)
            and len(node.value.elts) == 4 and isinstance(node.value.elts[2], ast.Constant)
            and node.value.elts[2].value}


def _dynamic_tables() -> dict[str, set[str]]:
    import app.screens.quick_cleanup as qc
    import app.screens.settings as st
    from app.models.findings_table_model import _HEADER_KEYS
    from app.models.smart_entity import ENTITY_TYPES, _CATEGORY_BY_TYPE
    from app.services.cleanup_result_classifier import CALLER_LABELS
    from app.screens.history import CLEANUP_TARGET_LABELS
    from app.screens.findings_dashboard import INSPECTOR_FIELD_LABELS
    from app.services.entity_detector import detector_reason_templates
    from app.models.file_grouping import OTHER_KIND, _KIND_BY_EXT
    import app.services.quick_cleanup_detector as qc_detector
    from app.models.entity_grouping import _CONTAINER_LABELS
    from app.services import cleanup_result_classifier as results
    from app.models import stored_text
    from app.models.findings_table_model import FindingsFilterProxy
    from app.screens.analyze import _GROUPING_STAGES

    tables = {
        # Why the Recycle Bin did not take something, and the texts used when
        # there is no single reason.
        "refusal reasons": {
            *results._NOT_RECYCLABLE_HEADLINE.values(),
            *results._NOT_RECYCLABLE_DETAIL.values(),
            *results._NOT_RECYCLABLE_BREAKDOWN.values(),
            "Nothing was deleted — the Recycle Bin would not take it.",
            "The item was left on disk rather than removed permanently.",
            "not recyclable"},
        "quick cleanup explanations":
            set(qc._EXPLANATIONS.values()) | {qc._EXPLANATION_FALLBACK},
        "categories": set(_CATEGORY_BY_TYPE.values()),
        "entity type labels": set(ENTITY_TYPES.values()),
        "table headers": {k for k in _HEADER_KEYS if k},
        # Reached as tr(variable): the flow name inside a cleanup explanation,
        # and the "what lives here" name for a cleaned path in History.
        "cleanup caller labels": set(CALLER_LABELS),
        "history cleanup targets": {label for _token, label in CLEANUP_TARGET_LABELS},
        "inspector field labels": set(INSPECTOR_FIELD_LABELS),
        # The evidence line under every finding.
        "detector reasons": detector_reason_templates(),
        "quick cleanup categories": set(qc_detector.CATEGORY_LABELS),
        # The bucket names on the inspector's per-file list, reached as
        # tr(group.kind).
        "file kinds": set(_KIND_BY_EXT.values()) | {OTHER_KIND},
        # Where an app keeps its data, on a group header and on any row
        # under AppData. Reached as tr(location_label(path)).
        "sort options": {label for _key, label in FindingsFilterProxy.SORT_KEYS},
        "grouping stages": {*_GROUPING_STAGES.values(), "Grouping storage…"},
        "drive kinds": {"Fixed", "Removable", "Network", "CD-ROM", "RAM disk", "Unknown"},
        "display units": {"items", "entities", "files"},
        # The type of one file in Findings, All files.
        "file labels": _file_labels(),
        # What a scan stored as finished English text.
        "names podbye gives": {
            *stored_text.NAMES, *stored_text.KINDS,
            *(name for names in stored_text.NAMES_BY_TYPE.values() for name in names)},
        "stored reasons": set(stored_text.REASONS),
        "cleanup errors": {*stored_text.ERRORS, *stored_text.SKIP_REASONS},
        "scan log": set(stored_text.LOG),
        "app data locations": {label for _marker, label in _CONTAINER_LABELS},
    }
    subs = getattr(st, "_SECTION_SUBS", None)
    if isinstance(subs, dict):
        tables["settings sections"] = set(subs.values())
    return tables


@pytest.mark.parametrize("code", ["uk", "fr", "de", "es", "pl"])
def test_dynamic_lookup_tables_are_fully_translated(code):
    table = _table(code)
    missing = {}
    for name, keys in _dynamic_tables().items():
        gap = sorted(k for k in keys if not table.get(k))
        if gap:
            missing[name] = gap
    assert not missing, (
        f"{code}: lookup-table text with no translation — "
        + "; ".join(f"{n} ({len(v)}): {v[0][:40]!r}" for n, v in missing.items()))


def test_every_entity_type_label_is_translatable():
    """The TYPE field in the inspector renders one of these for every entity."""
    from app.models.smart_entity import ENTITY_TYPES
    for code in ("uk", "fr"):
        table = _table(code)
        missing = [v for v in ENTITY_TYPES.values() if not table.get(v)]
        assert not missing, f"{code}: untranslated entity types: {missing[:4]}"
