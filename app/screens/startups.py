"""Startups screen — real Windows startup analysis with AI explanations."""
from __future__ import annotations

import logging
import os
import subprocess
import threading
import time

from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QFrame, QScrollArea, QLineEdit, QSizePolicy, QTextEdit, QFormLayout, QGridLayout,
)
from PySide6.QtCore import Qt, Signal, QThread, QTimer
from PySide6.QtGui import QColor

from app.models.risk import RISK_ORDER

# Startups does not offer Protected. In Findings that tier is enforceable —
# the item cannot be selected and the button is disabled — and Podbye has no
# registry-write capability at all, so it changes no startup entry and can
# never refuse to. Everything Windows or a vendor owns is Review with a reason
# that says so. RISK_ORDER stays as Findings' vocabulary.
STARTUP_RISK_ORDER = tuple(r for r in RISK_ORDER if r != "Protected")
from app.models.startup_entry import StartupEntry
from app.widgets.controls import (ask_ai_button_qss, ElidedLabel,
                                  has_saved_explanation, restyle_needed, style_container)
from app.widgets.panels import Panel, apply_tactical_label, meta_caption
from app.widgets.pills import Badge
from app.themes.theme_manager import get_palette, theme_signaller
from app.i18n import tr

_log = logging.getLogger("podbye.startups")


_RISK_VARIANT = {
    "Safe": "safe",
    "Optional": "optional",
    "Review": "review",
    "Protected": "protected",
}

_IMPACT_COLOR = {
    "Security component": "#d68a78",
    "Hardware utility": "#d68a78",
    "Background sync": "#7ab8d4",
    "Remote access service": "#7ab8d4",
    "Communication app": "#d8b46a",
    "Game launcher": "#d8b46a",
    "Creative helper": "#8eb4d9",
    "Update helper": "#8a9b8f",
    "Light utility": "#7cc596",
    "Startup item": "#8a9b8f",
}


def _startup_risk_label(risk: str) -> str:
    """A startup-specific label for a risk value.

    ``Optional`` is meaningful for a cleanup candidate, but on this screen it
    describes whether Windows needs to launch the program automatically. The
    presentation label makes that scope explicit without changing the
    canonical backend state.
    """
    return tr("Optional at startup") if risk == "Optional" else tr(risk)


def _startup_source_text(label: str) -> str:
    """Translate Podbye's source descriptors without touching task identifiers."""
    text = str(label or "")
    translated = tr(text)
    if translated != text:
        return translated
    # Test and imported entries may carry extra descriptive qualifiers after a
    # scheduled-task trigger. They are Podbye metadata, unlike the task path,
    # so translate those words while preserving any unknown identifier verbatim.
    replacements = {
        "Scheduled task": tr("Scheduled task"),
        "logon": tr("logon"),
        "startup": tr("startup"),
        "per-user": tr("per-user"),
        "elevated": tr("elevated"),
    }
    for source, target in replacements.items():
        text = text.replace(source, target)
    return text


def _separator() -> QFrame:
    line = QFrame()
    line.setFixedHeight(1)
    border = QColor(get_palette().get("border", "#213028"))
    border.setAlpha(58)
    line.setStyleSheet(
        f"background: rgba({border.red()}, {border.green()}, {border.blue()}, {border.alpha()}); border: none;"
    )
    return line


def _state_pill_style(enabled: bool) -> str:
    p = get_palette()
    fg = p.get("safe", "#7cc596") if enabled else p.get("text_dim", "#8a9b8f")
    bg = p.get("tint_bg", "#0f1914") if enabled else "transparent"
    border = p.get("border_alt", "#2b3d33") if enabled else p.get("border", "#213028")
    return (
        "font-family: 'JetBrains Mono'; font-size: 9px; letter-spacing: 1px; "
        f"padding: 2px 7px; border-radius: 2px; border: 1px solid {border}; "
        f"color: {fg}; background: {bg};"
    )


_HIGH_BOOT_IMPACT_ROLES = {
    "Background sync",
    "Remote access service",
    "Communication app",
    "Game launcher",
    "Creative helper",
    "Update helper",
}


def _startup_unknown_publisher(entry: StartupEntry) -> bool:
    publisher = (entry.publisher or "").strip().lower()
    return not publisher or publisher in {"unknown", "unknown publisher"}


def _startup_high_boot_impact(entry: StartupEntry) -> bool:
    impact = (entry.impact or "").strip()
    impact_l = impact.lower()
    return (
        "high" in impact_l
        or "heavy" in impact_l
        or impact in _HIGH_BOOT_IMPACT_ROLES
    )


def _rgba(hex_color: str, alpha: int) -> str:
    color = QColor(hex_color)
    return f"rgba({color.red()}, {color.green()}, {color.blue()}, {alpha})"


# Gap between the badge and action columns, and the same gap the date spans.
_RAIL_GAP = 8


# A startup target older than this reads as a leftover rather than something
# in use. Three years clears anything still receiving updates, including the
# slow-moving utilities that ship a build a year.
_STALE_TARGET_YEARS = 3


def _target_is_stale(entry: StartupEntry) -> bool:
    if not entry.target_modified:
        return False
    return (time.time() - entry.target_modified) > _STALE_TARGET_YEARS * 365 * 86400


def _rail_text(entry: StartupEntry) -> str:
    """What the row has to say under its action, which is usually nothing.

    It was the date the startup target was last touched, on every row: a dim
    number sitting under what was then a Disable button, aligned to nothing
    else on the screen and reading as though it belonged to it. The date is a
    fact about the executable, and it now has a proper place — the inspector's
    meta line, beside where the entry is registered.

    Staleness — a program not updated in years, which is how something left
    over from software you no longer use announces itself — was kept here for
    one round and still read as a stray number under a button. It is a fact
    about the executable, so it says so in words, on the meta line with the
    publisher and the source, where the rest of the row's prose lives.

    The rail is not dead: a running AI pass takes it over to say so, which is
    transient and belongs beside the controls rather than in the prose.
    """
    return ""


def _rail_style(entry: StartupEntry) -> str:
    p = get_palette()
    color = p.get("review", "#d8b46a") if _target_is_stale(entry) \
        else p.get("text_dim", "#8a9b8f")
    return f"font-family: 'JetBrains Mono'; font-size: 10px; color: {color};"


def _rail_tooltip(entry: StartupEntry) -> str:
    if _target_is_stale(entry):
        return tr("This program has not been updated since {date} — it may be "
                  "left over from software you no longer use.").format(
                      date=entry.target_modified_display)
    return tr(entry.impact) if entry.impact else ""


def _startup_recommendation(entry: StartupEntry) -> tuple[str, str, str, str]:
    """Return (status, recommendation, evidence, accent_color)."""
    p = get_palette()
    unknown = _startup_unknown_publisher(entry)
    high_impact = _startup_high_boot_impact(entry)
    accent_safe = p.get("safe", "#7cc596")
    accent_review = p.get("review", "#d8b46a")
    accent_risk = p.get("risk", "#d68a78")
    accent_info = p.get("accent", "#7ab8d4")

    if not entry.enabled:
        return (
            tr("Disabled"),
            tr("This entry is already disabled. No startup change is needed."),
            tr(entry.risk_reason),
            accent_info,
        )
    if getattr(entry, "system_managed", False):
        return (
            tr("SYSTEM-MANAGED"),
            tr("Recommendation: keep this enabled unless you are deliberately changing a security, driver, or hardware workflow."),
            tr(entry.risk_reason) or tr("This startup entry is tied to protected system or device behavior."),
            accent_risk,
        )
    if unknown and high_impact:
        return (
            tr("NEEDS REVIEW"),
            tr("Recommendation: check who made this program, and consider disabling it to reduce startup load."),
            tr("Unknown publisher plus persistent startup behavior is worth checking before you leave it enabled."),
            accent_review,
        )
    if unknown:
        return (
            tr("NEEDS REVIEW"),
            tr("Recommendation: review the executable path and publisher before keeping this enabled at startup."),
            tr("The program file does not name a publisher, so Podbye cannot say who made it."),
            accent_review,
        )
    if high_impact:
        return (
            tr("BOOT IMPACT"),
            tr("Recommendation: consider disabling this if you do not need it immediately after sign-in."),
            tr("This role can add background work during login: {impact}.").format(
                impact=tr(entry.impact)),
            accent_review,
        )
    if entry.risk == "Safe":
        return (
            tr("LOW CONCERN"),
            tr("Recommendation: safe to disable if automatic launch is just a convenience."),
            tr(entry.risk_reason) or tr("This appears to be a non-critical convenience startup entry."),
            accent_safe,
        )
    if entry.risk == "Optional":
        return (
            tr("OPTIONAL AT STARTUP"),
            tr("Recommendation: keep enabled only if you use this immediately after Windows starts."),
            tr(entry.recommendation) or tr(entry.risk_reason)
            or tr("Manual launch is usually enough for this item."),
            accent_info,
        )
    return (
        tr("NEEDS REVIEW"),
        tr("Recommendation: inspect the path and purpose before changing this startup entry."),
        tr(entry.risk_reason) or tr("Podbye does not have enough confidence to mark this as safe."),
        accent_review,
    )


def _clear_layout(layout):
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        child = item.layout()
        if widget is not None:
            # hide(), not setParent(None). deleteLater() only queues the
            # delete, and until it runs the widget still paints at its old
            # geometry over whatever replaced it — but unparenting to fix that
            # turns the widget into a top-level *window*, and these rows duly
            # appeared as blank 200x64 windows over the app when Analyze
            # rebuilt the list. Hiding stops the painting and keeps it a child.
            widget.hide()
            widget.deleteLater()
        elif child is not None:
            _clear_layout(child)


_STARTUP_PROMPT = """\
You are analyzing a Windows startup entry for Podbye, a system analysis tool.

Entry:
  Name: {name}
  Publisher: {publisher}
  Executable: {path}
  Startup source: {source}
  Current state: {status}
  Recommendation state: {risk} — {risk_reason}

Write 3–4 sentences of plain prose in {language}. Follow this structure:

Sentence 1 — Identity: Name the specific product and who makes it. \
Be concrete ("NVIDIA Container is a background service that coordinates GeForce utilities"), \
not vague ("This is a startup program by NVIDIA").

Sentence 2 — Function: Describe exactly what it does when running at Windows startup. \
Name the specific features it powers — overlays, sync, driver updates, hardware monitoring, \
auto-launch, etc. Never write "runs in the background" or "provides services" alone.

Sentence 3 — Disable impact: Explain what actually stops working if startup is disabled. \
Be explicit about which category applies: \
(a) Windows itself breaks — do not disable; \
(b) driver or hardware features stop (overlays, RGB, auto-updates); \
(c) cloud sync pauses until the app is opened manually; \
(d) a game launcher or vendor utility no longer auto-starts; \
(e) nothing notable changes for typical use.

Sentence 4 — Recommendation: Give a plain practical verdict. \
Do not repeat the recommendation label. State whether a typical user would notice it disabled \
and whether it is worth disabling. Example ending: \
"Safe to disable — the GPU keeps working normally, but the NVIDIA overlay and \
automatic driver update checks will stop."

Rules:
- Plain prose only. No lists, no bullets, no markdown.
- If purpose is unknown, begin sentence 1 with: \
"Purpose unknown — limited public information available."
- Never say "can disable" or "may affect system performance" without naming the specific feature.
- Do not be alarmist for vendor utilities that are purely optional. \
Clearly separate Windows-critical from vendor-convenient.
- If this is a security component (antivirus, VPN, firewall), state that disabling \
reduces active protection.
- Tone: practical and direct, written for a knowledgeable home user.\
"""


class StartupAIWorker(QThread):
    """Processes startup entries through local AI one by one."""

    entry_updated = Signal(object)
    queue_status = Signal(str)
    log_line = Signal(str)

    def __init__(self, entries: list, settings_store, parent=None):
        super().__init__(parent)
        self._entries = entries
        self._settings = settings_store
        self._cancel = threading.Event()
        self._publish_lock = threading.RLock()

    def cancel(self):
        with self._publish_lock:
            self._cancel.set()
            for entry in self._entries:
                if entry.ai_status == "analyzing":
                    # Already sent; the server finishes it whatever we do.
                    # Reported as stopped when it comes back, not before.
                    entry.ai_status = "stopping"
                    self.entry_updated.emit(entry)
                elif entry.ai_status == "pending":
                    entry.ai_status = "cancelled"
                    self.entry_updated.emit(entry)
        from app.services.ollama_client import abort_requests
        abort_requests(self._cancel)

    def _fail_remaining(self, entries, error: str):
        """Mark entries not yet analysed as failed for *error*, so each keeps
        its fallback text and Retry offers them again."""
        with self._publish_lock:
            for entry in entries:
                if self._cancel.is_set():
                    return
                if getattr(entry, "system_managed", False) or entry.ai_status in ("ready", "done"):
                    continue
                entry.ai_status = "failed"
                entry.ai_error = error
                self.entry_updated.emit(entry)

    def run(self):
        from app.services.ollama_client import (
            AI_ERROR_OFFLINE, _port_is_open, ai_error_kind, detect_backend, generate)
        from app.services.ai_explainer import _AI_GLOBAL_LOCK

        endpoint = self._settings.get("ai_endpoint", "http://127.0.0.1:11434")
        model = self._settings.get("ai_model", "")
        language = self._settings.get("ai_explanation_language", "English")
        timeout = int(self._settings.get("ai_timeout", 120))

        if not model:
            self.log_line.emit("[startups] no AI model configured — skip AI analysis")
            for entry in self._entries:
                entry.ai_status = "failed"
                entry.ai_error = "No model configured"
                self.entry_updated.emit(entry)
            return

        got_lock = _AI_GLOBAL_LOCK.acquire(blocking=False)
        if not got_lock:
            self.queue_status.emit("waiting")
            self.log_line.emit("[startups] AI queue: waiting for another AI job to finish…")
            while not self._cancel.is_set():
                got_lock = _AI_GLOBAL_LOCK.acquire(blocking=True, timeout=1.0)
                if got_lock:
                    break

        if not got_lock or self._cancel.is_set():
            if got_lock:
                _AI_GLOBAL_LOCK.release()
            self.queue_status.emit("")
            return

        self.queue_status.emit("running")
        self.log_line.emit(f"[startups] AI analysis: {len(self._entries)} entries · model: {model}")

        try:
            # Opening Startups starts this on its own. With no server running
            # it used to send one request per entry, each waiting out its
            # connection attempts: minutes of a busy app and a blocked AI slot
            # before every row said "failed". Ask once, up front.
            if (detect_backend(endpoint, timeout=4, force_refresh=True) is None
                    and not _port_is_open(endpoint, timeout=1.0)):
                error = f"server offline · nothing is answering at {endpoint.rstrip('/')}"
                self.log_line.emit("[startups] AI server offline — analysis not started")
                self._fail_remaining(self._entries, error)
                return
            for index, entry in enumerate(self._entries):
                with self._publish_lock:
                    if self._cancel.is_set():
                        break
                    if getattr(entry, "system_managed", False):
                        # Nothing is stored: a sentence stored here stays in
                        # the language of this moment. _resolve_explanation
                        # renders the built-in one when the panel shows it.
                        entry.ai_status = "disabled"
                        entry.ai_explanation = ""
                        self.entry_updated.emit(entry)
                        continue

                    entry.ai_status = "analyzing"
                    self.entry_updated.emit(entry)

                prompt = _STARTUP_PROMPT.format(
                    name=entry.name,
                    publisher=entry.publisher_display,
                    path=entry.path or "Unknown",
                    source=entry.source_label,
                    status=entry.status_label,
                    risk=entry.risk,
                    risk_reason=entry.risk_reason,
                    language=language,
                )

                try:
                    ok, text = generate(endpoint, model, prompt, timeout, self._cancel)
                except Exception as exc:
                    ok, text = False, str(exc)

                with self._publish_lock:
                    if self._cancel.is_set():
                        if entry.ai_status == "stopping":
                            entry.ai_status = "cancelled"
                            self.entry_updated.emit(entry)
                        break
                    entry.ai_status = "ready" if ok else "failed"
                    if ok:
                        entry.ai_explanation = text.strip()
                    else:
                        entry.ai_error = text
                    self.log_line.emit(f"[startups] AI {'done' if ok else 'failed'}: {entry.name}")
                    self.entry_updated.emit(entry)
                if not ok and ai_error_kind(text) == AI_ERROR_OFFLINE:
                    # Every later request would fail the same way.
                    self.log_line.emit("[startups] AI server offline — stopping analysis")
                    self._fail_remaining(self._entries[index + 1:], text)
                    break

        finally:
            _AI_GLOBAL_LOCK.release()
            self.queue_status.emit("")

        self.log_line.emit("[startups] AI analysis cancelled" if self._cancel.is_set()
                           else "[startups] AI analysis complete")


class StartupListRow(QFrame):
    clicked = Signal(str)

    # “Optional at startup” describes the assessment, rather than a startup
    # mechanism.  Its localized forms are deliberately longer than the old
    # one-word label (Ukrainian needs 223px including badge chrome). Keep a
    # single, locale-safe badge column instead of truncating a product state.
    _BADGE_W = 230
    # The column now holds the ON/OFF state badge, which needs far less. The
    # width is kept because it is what aligns the badge column down the list,
    # and because of what it was sized for: a Disable button needed 62px in
    # English, 74 in Ukrainian and 80 in French once border and padding were
    # counted. At 54 the styled button could not shrink to fit, so it
    # overflowed its column and squeezed the name and meta labels beside it
    # into ellipses - the button clipped, and took the row's text with it.
    # German "Deaktivieren" requires more room than the English action label.
    _ACTION_W = 100

    def __init__(self, entry: StartupEntry, parent=None):
        super().__init__(parent)
        self._entry = entry
        self._selected = False
        self._hovered = False
        self.setObjectName("StartupListRow")
        self.setCursor(Qt.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)
        # Wide enough for the longest label each column can hold, so the
        # columns never resize with the content. "PROTECTED" is Findings'
        # word; Startups tops out at "REVIEW" but shares the Badge.
        # Two stacked lines on each side. The height was set when this column
        # held a styled button whose padding made it taller than its
        # unpolished sizeHint suggested — at 52 the rail text was drawn through
        # it. The badge that replaced it is shorter, but the two-line rail
        # still needs the room.
        self.setMinimumHeight(64)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 8, 14, 8)
        layout.setSpacing(12)

        center = QVBoxLayout()
        center.setSpacing(3)

        # Same reasoning as the meta line below. Real entry names run to
        # "OneDrive Startup Task-S-1-5-21-1111111111-..." - one unbreakable
        # token far wider than any row - and an Ignored policy on a plain
        # QLabel let the layout cut it off mid-word with nothing to show for
        # it. The head of the name is the identifying part.
        self._name_lbl = ElidedLabel("")
        self._name_lbl.setStyleSheet("font-size: 14px; font-weight: 760;")
        self._name_lbl.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        center.addWidget(self._name_lbl)

        self._risk_badge = Badge("", "info")
        # A statement, not a control. This was a Disable/Enable button whose
        # handler set entry.enabled in memory and repainted: the row flipped
        # to "Enable" and Windows was untouched. Podbye contains no registry
        # write of any kind, so it cannot change a startup entry — and a
        # button that reports a change it did not make is the worst thing a
        # tool like this can do.
        #
        # "status" is the borderless Badge variant, added for exactly this:
        # every other variant draws a border and reads as something you can
        # press. Changing the entry is offered where the user is deciding —
        # the inspector's "Open Task Manager" — not on every row.
        self._state_badge = Badge("", "status")

        # Elides rather than clips. "Microsoft Corporation - System startup
        # registry (64-bit)" is longer than any row is wide, and an Ignored
        # size policy on a plain QLabel lets the layout squeeze it without the
        # label doing anything about it: the text simply ran off the end. The
        # publisher matters more than the tail of the source label, so it
        # keeps the head and the full string stays on the tooltip.
        self._meta_lbl = ElidedLabel("")
        self._meta_lbl.setObjectName("Dim")
        self._meta_lbl.setStyleSheet(
            f"font-family: 'JetBrains Mono'; font-size: 10px; color: {get_palette().get('text_dim', '#8a9b8f')};"
        )
        self._meta_lbl.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        center.addWidget(self._meta_lbl)
        layout.addLayout(center, stretch=1)

        # Fixed, stacked columns. This used to put the assessment and state
        # side by side. That made the wide localized assessment compete with
        # the state at the minimum window width. Stacking them retains the
        # aligned rail while leaving every locale enough room for its full
        # user-facing assessment.
        right = QVBoxLayout()
        right.setSpacing(2)
        right.setAlignment(Qt.AlignVCenter | Qt.AlignRight)
        self._risk_badge.setFixedWidth(self._BADGE_W)
        self._state_badge.setFixedWidth(self._ACTION_W)
        right.addWidget(self._risk_badge, alignment=Qt.AlignRight)
        right.addWidget(self._state_badge, alignment=Qt.AlignRight)
        # Second line of the rail, mirroring the Findings rows' size/last-active
        # column. A startup entry has no size, so it carries what it does have:
        # the role it plays at login, and how old the binary behind it is.
        #
        # Nothing else goes in this column. It held the target date, then only
        # a stale date, then AI status — three attempts at putting prose under
        # a button, each of which read as a caption for the button. The row now
        # has two places and one rule: prose on the left, controls on the
        # right, and a status is prose.
        layout.addLayout(right)

        self.update_entry(entry)
        self._apply_style()

    @property
    def key(self) -> str:
        return self._entry.key

    def update_entry(self, entry: StartupEntry):
        self._entry = entry
        self._name_lbl.setText(entry.name)
        # Its own keys. "Enabled"/"Disabled" are the state *filter* chips and
        # read as plurals in several languages ("Увімкнені" = the enabled
        # ones); this states one entry's state and has a 66px column.
        self._state_badge.set_badge(
            tr("On") if entry.enabled else tr("Off"), "status")
        self._risk_badge.set_badge(_startup_risk_label(entry.risk),
                                   _RISK_VARIANT.get(entry.risk, "info"))
        parts = [_publisher_text(entry), _startup_source_text(entry.source_label), tr(entry.impact)]
        # Only while it is actually doing something. "AI disabled" on every row
        # is noise; the inspector states per-entry AI state and offers the
        # action. It goes on the prose line with everything else the row says,
        # not under the button: a status appearing in the column reserved for
        # controls reads as a caption for the control above it, which is what
        # the date under Disable did before it moved here too.
        working = {
            "pending": tr("Queued"),
            "analyzing": tr("Analyzing"),
            "stopping": tr("Stopping"),
            "failed": tr("Fallback explanation"),
        }.get(entry.ai_status, "")
        if working:
            parts.append(working)
        # The staleness signal, in words, on the line that already carries the
        # row's prose — rather than as a bare date under the action button.
        if _target_is_stale(entry):
            parts.append(tr("not updated since {date}",
                            date=entry.target_modified_display))
        self._meta_lbl.setText("  ·  ".join(p for p in parts if p))
        self._meta_lbl.setToolTip(_rail_tooltip(entry))
        self._apply_style()

    def set_selected(self, selected: bool):
        self._selected = selected
        self._apply_style()

    def enterEvent(self, event):
        self._hovered = True
        self._apply_style()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self._apply_style()
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.clicked.emit(self._entry.key)
        super().mousePressEvent(event)

    def _apply_style(self):
        p = get_palette()
        # Restyle only when something visible actually changed.
        #
        # setStyleSheet is the most expensive call on this screen: Qt reparses
        # the sheet and repolishes the widget subtree each time. Profiled while
        # typing in the search box with 25 entries — 2,255 calls in five
        # keystrokes, 92% of the 355 ms spent. Each row was styled three times
        # per keystroke (rebind, select in the loop, then the selection sync)
        # and each pass set six sheets.
        #
        # The palette object is part of the signature because a theme switch
        # changes it, and every colour below comes from it.
        if not restyle_needed(self, (self._selected, self._hovered,
                                     self._entry.enabled, self._entry.risk,
                                     id(p))):
            return
        primary = p.get("text", "#d6e2da") if self._entry.enabled else p.get("text_dim", "#8a9b8f")
        secondary = p.get("text_dim", "#8a9b8f") if self._entry.enabled else p.get("text_faint", "#57685e")
        # A disabled entry is a different state, not a slightly quieter row —
        # but not a black rectangle either. This has been three values now: a
        # tint at alpha 9 of 255 (invisible on every theme), then bg_deep, the
        # darkest surface the palette has, which against the PanelAlt list
        # reads as a hole punched through it. The same mistake is already
        # recorded for the donut hole: "bg_deep is far darker than the panel on
        # every dark theme, so the hole read as a black puck".
        #
        # bg is the step between. Measured against the list's own surface:
        # forest 1.148, amber 1.145, mono 1.188, paper 1.076 — visible on all
        # four, a hole on none. The dimmed name, the dimmed meta and the button
        # reading "Enable" rather than "Disable" carry the rest of the signal.
        idle_bg = "transparent" if self._entry.enabled else p.get("bg", "#0c1511")
        if self._selected:
            accent = p.get("accent", "#7cc596")
            bg = p.get("accent_soft", "#1b2e22")
            # The selected row is marked by its accent, not by a hairline in
            # the same border colour every other state uses. The left bar goes
            # to 4px and the surrounding border takes the accent at half
            # strength, so selection reads the same in all four themes rather
            # than depending on how far accent_soft happens to sit from the
            # list background in each one.
            border = _rgba(accent, 120)
            self.setStyleSheet(
                f"QFrame#StartupListRow {{ background: {bg}; "
                f"border-left: 4px solid {accent}; "
                f"border-top: 1px solid {border}; "
                f"border-bottom: 1px solid {border}; "
                f"border-right: 1px solid {border}; }}"
            )
            self._name_lbl.setStyleSheet(
                f"font-size: 14px; font-weight: 800; color: {primary};"
            )
        elif self._hovered:
            bg = p.get("panel_hover", "#1d2c25")
            self.setStyleSheet(
                f"QFrame#StartupListRow {{ background: {bg}; "
                f"border: 1px solid {p.get('border', '#213028')}; }}"
            )
            self._name_lbl.setStyleSheet(
                f"font-size: 14px; font-weight: 760; color: {primary};"
            )
        else:
            bg = idle_bg
            # A hairline under each row. The Findings list can do without one —
            # its rows are a name, a note and a size, and the eye groups them
            # by their own spacing. Here every row carries its own buttons, so
            # the question "which row does this Disable belong to?" is asked on
            # every glance, and an unbroken column of text and controls answers
            # it badly. Bottom only, at the alpha the panel's other rules use.
            rule = _rgba(p.get("border", "#213028"), 90)
            self.setStyleSheet(
                f"QFrame#StartupListRow {{ background: {bg}; border: none; "
                f"border-bottom: 1px solid {rule}; }}")
            self._name_lbl.setStyleSheet(
                f"font-size: 14px; font-weight: 760; color: {primary};"
            )
        self._meta_lbl.setStyleSheet(
            f"font-family: 'JetBrains Mono'; font-size: 10px; color: {secondary};"
        )
        self._state_badge.refresh_style()

class StartupInspectorPanel(QFrame):
    # Emitted when the user asks for the place the change is actually made.
    task_manager_requested = Signal()
    # (entry, should_be_enabled). The panel asks; the screen performs the
    # write and re-reads Windows, so the button never decides the state.
    toggle_requested = Signal(object, bool)
    # Task Manager lists Run keys and Startup-folder items, not scheduled
    # tasks; those are changed in Task Scheduler, and the button says so.
    task_scheduler_requested = Signal()

    def __init__(self, parent=None, compact: bool = False, ask_ai_cb=None):
        super().__init__(parent)
        self._compact = compact
        self._ask_ai_cb = ask_ai_cb
        self._current_entry = None
        self.setObjectName("Panel")
        style_container(self, "background: transparent; border: none;")

        layout = QVBoxLayout(self)
        # The embedded inspector already has a padded sidebar around it.
        side_padding = 8 if compact else 12
        layout.setContentsMargins(side_padding, 8, side_padding, 10)
        layout.setSpacing(6)

        self._header_row = QWidget()
        hdr = QHBoxLayout(self._header_row)
        hdr.setContentsMargins(0, 0, 0, 0)
        hdr.setSpacing(8)

        self._title_lbl = QLabel(tr("STARTUP INSPECTION"))
        apply_tactical_label(self._title_lbl, font_size=8, letter_spacing=1)
        hdr.addWidget(self._title_lbl)

        self._selection_lbl = meta_caption(tr("// inspection"))
        hdr.addWidget(self._selection_lbl)
        hdr.addStretch()
        layout.addWidget(self._header_row)

        # Elided, not wrapped. Wrapping was the previous attempt at the same
        # problem and could not work: a wrapping QLabel reports its longest
        # unbreakable word as its *minimum* width, and these names are one
        # token — "OneDrive Startup Task-S-1-5-21-1111111111-…" asks for 405px,
        # which pushed the panel to 576px inside a 533px viewport and cut every
        # line in it at the right edge.
        self._name_lbl = ElidedLabel(tr("Select a startup entry"),
                                     mode=Qt.ElideMiddle)
        self._name_lbl.setStyleSheet("font-size: 13px; font-weight: 700;")
        # Keep the name on its own line. The assessment wording is localized
        # product copy and can be much wider than a startup name at the
        # minimum inspector width.
        self._name_row = QHBoxLayout()
        self._name_row.setSpacing(8)
        self._name_row.addWidget(self._name_lbl, stretch=1)
        layout.addLayout(self._name_row)

        # A single horizontal badge row would require the longest localized
        # assessment plus the state label to fit beside the name. Put the two
        # read-only states on an aligned vertical rail instead, so no locale
        # loses meaningful status text at the supported minimum width.
        badge_column = QVBoxLayout()
        badge_column.setSpacing(3)
        badge_column.setAlignment(Qt.AlignRight)
        self._state_lbl = QLabel()
        self._state_lbl.setAlignment(Qt.AlignCenter)
        badge_column.addWidget(self._state_lbl, alignment=Qt.AlignRight)
        self._risk_badge = Badge("", "info")
        badge_column.addWidget(self._risk_badge, alignment=Qt.AlignRight)
        layout.addLayout(badge_column)

        self._publisher_lbl = QLabel(tr("Choose an entry on the left to inspect impact and recommendation."))
        self._publisher_lbl.setObjectName("Dim")
        self._publisher_lbl.setWordWrap(True)
        self._publisher_lbl.setStyleSheet(
            f"font-family: 'JetBrains Mono'; font-size: 10px; color: {get_palette().get('text_dim', '#8a9b8f')};"
        )
        layout.addWidget(self._publisher_lbl)

        # ── Identity: name, who ships it, where it launches from ──
        #
        # Four quiet lines, the way the Findings inspector opens. This was a
        # two-column property table — SOURCE / IMPACT / LAUNCH PATH against a
        # fixed 88px key column — which drew a phantom rule down the panel and
        # never filled it, so it read as an unfinished table. The keys said
        # nothing the values do not: "User startup registry" is obviously a
        # source, a path is obviously a path.
        # One unbreakable token, elided in the middle so the drive and the
        # executable both survive. Wrapping it would make it the panel's
        # minimum width — measured at 1056px against a ~500px sidebar.
        self._path_lbl = ElidedLabel("—", mode=Qt.ElideMiddle)
        layout.addWidget(self._path_lbl)

        self._meta_lbl = ElidedLabel("")
        layout.addWidget(self._meta_lbl)

        # ── What it does at login ─────────────────────────────────
        self._impact_frame = QFrame()
        self._impact_frame.setObjectName("StartupDetailSection")
        impact_l = QVBoxLayout(self._impact_frame)
        impact_l.setContentsMargins(0, 6, 0, 0)
        impact_l.setSpacing(3)
        impact_hdr = QLabel(tr("IMPACT"))
        apply_tactical_label(impact_hdr, font_size=8, letter_spacing=2)
        impact_l.addWidget(impact_hdr)
        self._impact_lbl = QLabel("—")
        self._impact_lbl.setWordWrap(True)
        impact_l.addWidget(self._impact_lbl)
        self._reason_lbl = QLabel("")
        self._reason_lbl.setWordWrap(True)
        impact_l.addWidget(self._reason_lbl)
        layout.addWidget(self._impact_frame)

        # ── The verdict ───────────────────────────────────────────
        self._recommendation_frame = QFrame()
        self._recommendation_frame.setObjectName("StartupRecommendationSection")
        rec_layout = QVBoxLayout(self._recommendation_frame)
        rec_layout.setContentsMargins(0, 6, 0, 0)
        rec_layout.setSpacing(3)

        # Not the model's. _startup_recommendation() reads the entry's risk,
        # whether the publisher could be verified, and whether the role does
        # work at login — rules, every one of them, and they answer whether AI
        # ran or not. Headed "AI RECOMMENDATIONS" it claimed otherwise, and on
        # an entry with AI switched off the panel said both things at once: a
        # recommendation attributed to AI, above a line reading "AI disabled
        # for this entry".
        rec_title = QLabel(tr("RECOMMENDATION"))
        apply_tactical_label(rec_title, font_size=8, letter_spacing=2)
        rec_layout.addWidget(rec_title)
        self._rec_status_lbl = QLabel(tr("WAITING"))
        # Stacked so translations of the heading and the verdict can each
        # use the inspector's full width.
        rec_layout.addWidget(self._rec_status_lbl, alignment=Qt.AlignLeft)

        self._rec_text_lbl = QLabel(tr("Select a startup entry to see Podbye's recommendation."))
        self._rec_text_lbl.setWordWrap(True)
        rec_layout.addWidget(self._rec_text_lbl)

        self._rec_evidence_lbl = QLabel("")
        self._rec_evidence_lbl.setWordWrap(True)
        rec_layout.addWidget(self._rec_evidence_lbl)

        # ── What was read into it ─────────────────────────────────
        #
        # The same shape as the Findings inspector's reasoning block: a
        # heading, a state beside it saying where the words came from, the
        # on-demand button, and the prose. It used to be fenced off behind a
        # left rule, which made it look like a component borrowed from another
        # screen rather than the last section of this one.
        self._explanation_host = QFrame()
        self._explanation_host.setObjectName("StartupDetailReasoning")
        expl_layout = QVBoxLayout(self._explanation_host)
        expl_layout.setContentsMargins(0, 6, 0, 0)
        expl_layout.setSpacing(3)

        expl_hdr_row = QHBoxLayout()
        expl_hdr_row.setSpacing(8)
        # The same heading Findings gives this section, for the same reason:
        # what is under it may be the model's or may be the rules standing in
        # for it, and the state beside it is what says which. "AI REASONING"
        # would have been the mislabel above it in a smaller font.
        expl_hdr = QLabel(tr("PODBYE ASSESSMENT"))
        apply_tactical_label(expl_hdr, font_size=8, letter_spacing=2)
        expl_hdr_row.addWidget(expl_hdr)
        # Says which of the two wrote what is below: the model, or the rules
        # standing in for it. Elided, because "AI unavailable · using fallback
        # explanation" is 156px of fixed text in a header that also holds a
        # caption and a button — three fixed widths that together set the
        # panel's minimum above the sidebar it lives in.
        self._ai_status_lbl = ElidedLabel()
        self._ai_status_lbl.setObjectName("Muted")
        expl_hdr_row.addWidget(self._ai_status_lbl)
        expl_hdr_row.addStretch()
        # On-demand "Ask AI" — explain this one entry even when startup AI is
        # off. It has its own compact line: localized assessment headings plus
        # localized action labels otherwise form three fixed-width controls in
        # a narrow inspector header.
        self._ask_ai_btn = QPushButton(tr("Ask AI"))
        self._ask_ai_btn.setCursor(Qt.PointingHandCursor)
        self._ask_ai_btn.setStyleSheet(ask_ai_button_qss())
        self._ask_ai_btn.setVisible(False)
        self._ask_ai_btn.clicked.connect(self._on_ask_ai_clicked)
        expl_layout.addLayout(expl_hdr_row)
        ask_ai_row = QHBoxLayout()
        ask_ai_row.addStretch()
        ask_ai_row.addWidget(self._ask_ai_btn)
        expl_layout.addLayout(ask_ai_row)

        # A QTextEdit, as the Findings inspector uses for the same kind of
        # content, because generated prose can contain a token no line break
        # fits: this text opens with the entry's own name, and a wrapping
        # QLabel reports its longest unbreakable word — 315px for a scheduled
        # task — as the minimum width it must be given. A text document wraps
        # anywhere and asks for nothing.
        #
        # It does not scroll: it grows to its content and lets the panel
        # scroll, so there is never a bar inside a bar.
        self._explanation_lbl = QTextEdit()
        self._explanation_lbl.setReadOnly(True)
        self._explanation_lbl.setFrameShape(QFrame.NoFrame)
        self._explanation_lbl.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._explanation_lbl.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._explanation_lbl.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self._explanation_lbl.document().setDocumentMargin(2)
        # A bound method, not a lambda: Qt drops the connection when this panel
        # is destroyed, and a lambda would keep firing into a dead widget. The
        # audit that builds and drops a screen per window width segfaulted on
        # exactly that.
        self._explanation_lbl.document().documentLayout().documentSizeChanged.connect(
            self._fit_explanation_height)
        expl_layout.addWidget(self._explanation_lbl)

        layout.addWidget(self._recommendation_frame)
        layout.addWidget(self._explanation_host)

        # Footer actions, matching the Findings inspector. There used to be a
        # "QUICK ACTION" frame here holding a second Open Task Manager button —
        # but it was never added to a layout, so it could not be shown and
        # set_task_manager_handler wired a click nobody could make. The screen
        # header already carries that button; what was actually missing was any
        # way to act on the path this panel displays.
        self._action_frame = QFrame()
        self._action_frame.setObjectName("StartupDetailSection")
        action_layout = QVBoxLayout(self._action_frame)
        action_layout.setContentsMargins(0, 6, 0, 0)
        action_layout.setSpacing(5)

        # Give the file actions a shared line when both fit, letting the
        # second wrap below on narrow sidebars or with longer translations.
        file_actions = QFormLayout()
        file_actions.setContentsMargins(0, 0, 0, 0)
        file_actions.setSpacing(6)
        file_actions.setRowWrapPolicy(QFormLayout.WrapLongRows)
        file_actions.setFieldGrowthPolicy(QFormLayout.FieldsStayAtSizeHint)
        file_actions.setLabelAlignment(Qt.AlignLeft)
        self._open_btn = QPushButton(tr("Open in Explorer"))
        self._open_btn.setObjectName("Subtle")
        self._open_btn.setStyleSheet("font-size: 10px; padding: 3px 8px;")
        self._open_btn.setCursor(Qt.PointingHandCursor)
        self._open_btn.clicked.connect(self._on_open_location)

        self._copy_btn = QPushButton(tr("Copy path"))
        self._copy_btn.setObjectName("Subtle")
        self._copy_btn.setStyleSheet("font-size: 10px; padding: 3px 8px;")
        self._copy_btn.setCursor(Qt.PointingHandCursor)
        self._copy_btn.clicked.connect(self._on_copy_path)
        file_actions.addRow(self._open_btn, self._copy_btn)

        # The one route to an actual change. The row used to carry a
        # Disable button that changed nothing outside Podbye's memory; this
        # is where the change is really made, offered next to the entry the
        # user has just read about.
        # Podbye's own switch, for the two sources it can change without
        # asking for administrator rights. Everything else still goes to
        # Task Manager, and says why.
        self._toggle_btn = QPushButton("")
        self._toggle_btn.setObjectName("Subtle")
        self._toggle_btn.setStyleSheet("font-size: 10px; padding: 3px 8px;")
        self._toggle_btn.setCursor(Qt.PointingHandCursor)
        self._toggle_btn.setVisible(False)
        self._toggle_btn.clicked.connect(self._on_toggle_clicked)

        self._tm_btn = QPushButton(tr("Change in Task Manager ↗"))
        self._tm_btn.setObjectName("Subtle")
        self._tm_btn.setStyleSheet("font-size: 10px; padding: 3px 8px;")
        self._tm_btn.setCursor(Qt.PointingHandCursor)
        self._tm_btn.clicked.connect(self._on_change_clicked)
        # Its own line, like the Task Manager hand-off below it. The comment
        # on file_actions above says why: three actions do not fit side by side
        # in this panel at the application's minimum width, and the translated
        # labels are wider still. Putting the switch beside the hand-off gave
        # the panel a 360px minimum inside a 279px viewport, in every language
        # except English.
        toggle_action = QHBoxLayout()
        toggle_action.addWidget(self._toggle_btn)
        toggle_action.addStretch()
        task_manager_action = QHBoxLayout()
        task_manager_action.addWidget(self._tm_btn)
        task_manager_action.addStretch()
        action_layout.addLayout(file_actions)
        action_layout.addLayout(toggle_action)
        action_layout.addLayout(task_manager_action)

        # Set per entry: what Podbye may do here depends on where the entry
        # lives, and one fixed sentence cannot be true for all of them.
        self._change_note = QLabel("")
        self._change_note.setObjectName("Muted")
        self._change_note.setWordWrap(True)
        self._change_note.setStyleSheet("font-size: 9px;")
        action_layout.addWidget(self._change_note)

        self._action_frame.setVisible(False)
        layout.addWidget(self._action_frame)

        # Absorb leftover vertical space so the inspector content stays packed
        # at the top. Without this, the widgetResizable scroll area spreads the
        # slack between labels, producing the large gaps (name ↔ publisher etc).
        layout.addStretch(1)

        self._apply_section_styles()
        self.set_entry(None)

    def _entry_path(self) -> str:
        entry = self._current_entry
        if not entry:
            return ""
        return entry.path or entry.command or ""

    def _on_toggle_clicked(self):
        """Ask for the opposite of what Windows currently says."""
        entry = self._current_entry
        if entry is None:
            return
        self.toggle_requested.emit(entry, not entry.enabled)

    def _sync_change_controls(self, entry):
        """Show the switch only where Podbye can really operate it."""
        from app.services import startup_control as sc

        supported = sc.is_supported(entry.source)
        self._toggle_btn.setVisible(supported)
        if supported:
            self._toggle_btn.setText(
                tr("Enable at startup") if not entry.enabled
                else tr("Disable at startup"))
            self._change_note.setText(tr(
                "Podbye switches this the way Windows does - the entry is kept, "
                "so turning it back on restores it exactly."))
        else:
            self._change_note.setText(
                tr(sc.describe_unsupported(entry.source)) + " "
                + tr("Podbye explains it here and Windows makes the change."))

    def _on_open_location(self):
        """Reveal the launch target in Explorer, selecting the file itself."""
        path = self._entry_path()
        if not path:
            return
        try:
            if os.path.exists(path):
                subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
            else:
                # A command line with arguments, or a target that has since been
                # uninstalled — fall back to the folder it was supposed to be in.
                parent = os.path.dirname(path)
                if os.path.isdir(parent):
                    subprocess.Popen(["explorer", os.path.normpath(parent)])
        except OSError:
            pass

    def _on_copy_path(self):
        path = self._entry_path()
        if not path:
            return
        from PySide6.QtWidgets import QApplication
        QApplication.clipboard().setText(path)
        self._copy_btn.setText(tr("Copied"))
        QTimer.singleShot(
            1200, self, lambda: self._copy_btn.setText(tr("Copy path")))

    def set_embedded_header_visible(self, visible: bool):
        self._header_row.setVisible(visible)

    def _apply_section_styles(self):
        """One grammar for the whole panel.

        It carried four competing treatments at once: a two-column property
        table with a phantom key column, a tinted bordered box around the
        verdict, a left rule fencing off the reasoning, and plain rows for
        everything else. Now every section is a tactical heading over its text,
        and colour is the only thing that varies — carried by the risk badge
        and the verdict chip, which is where Findings puts it too.
        """
        p = get_palette()
        text = p.get("text", "#d6e2da")
        dim = p.get("text_dim", "#8a9b8f")
        faint = p.get("text_faint", "#57685e")
        flat = "background: transparent; border: none;"
        for frame in (self._impact_frame, self._recommendation_frame,
                      self._action_frame):
            frame.setStyleSheet(f"QFrame#{frame.objectName()} {{ {flat} }}")
        # The assessment is the one block here whose text is generated rather
        # than composed from the entry's own fields, and with every section
        # drawn as a heading over prose it had nothing to separate it from the
        # metadata above. It takes the box the Findings inspector gives its
        # generated lists, which is the container the rest of the app already
        # means by "this part was produced for you".
        self._explanation_host.setStyleSheet(
            f"QFrame#{self._explanation_host.objectName()} {{ "
            f"background: transparent; border: 1px solid "
            f"{p.get('border', '#213028')}; border-radius: 2px; }}")
        if self._explanation_host.layout():
            self._explanation_host.layout().setContentsMargins(10, 9, 10, 9)
        self._name_lbl.setStyleSheet(
            f"{flat} font-family: 'JetBrains Mono'; font-size: 15px; "
            f"font-weight: bold; color: {text};")
        self._publisher_lbl.setStyleSheet(
            f"{flat} font-family: 'JetBrains Mono'; font-size: 12px; "
            f"color: {dim};")
        # The quiet pair under the name, exactly as the Findings identity block
        # states a path and a scale.
        for lbl in (self._path_lbl, self._meta_lbl):
            lbl.setStyleSheet(
                f"{flat} font-family: 'JetBrains Mono'; font-size: 11px; "
                f"color: {faint};")
        self._impact_lbl.setStyleSheet(
            f"{flat} font-family: 'JetBrains Mono'; font-size: 12px; "
            f"color: {text};")
        for lbl in (self._reason_lbl, self._rec_evidence_lbl):
            lbl.setStyleSheet(
                f"{flat} font-family: 'JetBrains Mono'; font-size: 10px; "
                f"color: {dim};")
        # padding: 0 — the app-wide sheet gives every QTextEdit 12px of it for
        # the input fields it was written for, and this is prose in a card.
        self._explanation_lbl.setStyleSheet(
            f"QTextEdit {{ {flat} padding: 0; font-family: 'JetBrains Mono'; "
            f"font-size: 12px; color: {text}; }}")
        self._ai_status_lbl.setStyleSheet(
            f"{flat} font-family: 'JetBrains Mono'; font-size: 10px; "
            f"color: {dim};")
        self._apply_recommendation_style(dim)

    def _fit_explanation_height(self, _size=None):
        """Grow the assessment to its text, with a two-line floor.

        The same rule the Findings answer card follows: no inner scrollbar, a
        floor so the section does not resize under the reader when a shorter
        answer replaces a longer one, and the chrome measured rather than
        assumed.
        """
        edit = self._explanation_lbl
        doc = edit.document()
        doc.setTextWidth(max(1, edit.viewport().width()))
        two_lines = int(edit.fontMetrics().lineSpacing() * 2)
        chrome = edit.height() - edit.viewport().height()
        if not 0 <= chrome <= 64:
            chrome = 0
        edit.setFixedHeight(max(int(doc.size().height()), two_lines) + chrome + 2)

    def _apply_recommendation_style(self, accent: str):
        """The verdict's colour, on the chip that states it.

        The section used to be a panel tinted in this accent with a border
        around it — the only filled box on the screen, louder than the entry's
        own name, and unlike anything in Findings, which carries the same
        verdict on a small outlined chip and leaves the prose plain. Nothing is
        lost by dropping the fill: the chip was already the thing saying
        BOOT IMPACT or NEEDS REVIEW, in this exact colour.
        """
        p = get_palette()
        border = _rgba(accent, 130)
        self._rec_status_lbl.setStyleSheet(
            f"font-family: 'JetBrains Mono'; font-size: 10px; "
            f"color: {accent}; padding: 1px 6px; border: 1px solid {border}; "
            "border-radius: 2px; background: transparent;"
        )
        self._rec_text_lbl.setStyleSheet(
            f"background: transparent; border: none; font-size: 12px; "
            f"font-weight: 650; color: {p.get('text', '#d6e2da')};"
        )
    def _ask_ai_visible_for(self, entry: StartupEntry | None) -> bool:
        return (
            self._ask_ai_cb is not None
            and entry is not None
            and entry.ai_status not in ("analyzing", "pending", "stopping")
        )

    def _sync_ask_ai_button(self, entry: StartupEntry | None):
        saved = entry is not None and has_saved_explanation(entry.ai_status, entry.ai_explanation)
        again = saved and self._explanation_open
        label = tr("Ask AI")
        if saved:
            label = tr("Ask again") if again else tr("View explanation")
        self._ask_ai_btn.setVisible(self._ask_ai_visible_for(entry))
        self._ask_ai_btn.setText(label)
        self._ask_ai_btn.setToolTip(
            tr("Generate a new explanation and replace the saved one")
            if again else "")

    def _on_ask_ai_clicked(self):
        """Explain just the selected startup entry on demand."""
        entry = self._current_entry
        if not self._ask_ai_visible_for(entry):
            return
        if has_saved_explanation(entry.ai_status, entry.ai_explanation) and not self._explanation_open:
            self._explanation_open = True
            self._sync_ask_ai_button(entry)
            self._show_explanation(entry)
            return
        reason = self._ask_ai_cb(entry)
        if reason:
            return  # couldn't start (e.g. no model) — handled by the callback
        self._explanation_open = True
        self._ask_ai_btn.setVisible(False)
        self._ai_status_lbl.setText(tr("Queued for AI explanation"))
        self._show_explanation(entry)

    @staticmethod
    def _is_scheduled_task(entry) -> bool:
        return getattr(entry, "source", "") == "scheduled_task"

    def _on_change_clicked(self):
        if self._is_scheduled_task(getattr(self, "_current_entry", None)):
            self.task_scheduler_requested.emit()
        else:
            self.task_manager_requested.emit()

    def _sync_change_button(self, entry):
        self._tm_btn.setText(tr("Change in Task Scheduler ↗")
                             if self._is_scheduled_task(entry)
                             else tr("Change in Task Manager ↗"))

    def set_entry(self, entry: StartupEntry | None):
        if entry is None or self._current_entry is None or self._current_entry.key != entry.key:
            self._explanation_open = False
        self._current_entry = entry
        self._sync_ask_ai_button(entry)
        self._sync_change_button(entry)
        if entry is None:
            # The invitation, and nothing else. It used to draw the whole
            # skeleton with nothing in it — IMPACT over a dash, a WAITING chip
            # over "select an entry", an assessment heading over a placeholder
            # — while quietly hiding the two buttons, so the panel looked both
            # full and broken at once. A section with no subject is not shown.
            self._selection_lbl.setText(tr("// inspection"))
            self._name_lbl.setText(tr("Select a startup entry"))
            self._publisher_lbl.setText(tr("Choose an entry on the left to inspect impact and recommendation."))
            self._state_lbl.setText("")
            self._state_lbl.setStyleSheet("")
            self._risk_badge.setVisible(False)
            self._meta_lbl.setText("")
            self._path_lbl.setText("")
            for section in (self._impact_frame, self._recommendation_frame,
                            self._explanation_host, self._action_frame):
                section.setVisible(False)
            return

        self._selection_lbl.setText(tr("// selected"))
        for section in (self._impact_frame, self._recommendation_frame,
                        self._explanation_host):
            section.setVisible(True)
        # Actions operate on the launch path, so they only make sense once
        # there is one to act on.
        self._action_frame.setVisible(bool(entry.path or entry.command))
        self._sync_change_controls(entry)
        self._name_lbl.setText(entry.name)
        self._publisher_lbl.setText(_publisher_text(entry))
        self._state_lbl.setText(tr(entry.status_label).upper())
        self._state_lbl.setStyleSheet(_state_pill_style(entry.enabled))
        self._risk_badge.setVisible(True)
        risk_label = _startup_risk_label(entry.risk)
        self._risk_badge.set_badge(risk_label,
                                   _RISK_VARIANT.get(entry.risk, "info"))
        rec_status, rec_text, rec_evidence, rec_accent = _startup_recommendation(entry)
        impact_reason = tr(entry.risk_reason) or tr(entry.recommendation) or ""
        self._rec_status_lbl.setText(rec_status)
        self._rec_status_lbl.setVisible(rec_status.casefold() != risk_label.casefold())
        self._rec_text_lbl.setText(rec_text)
        self._rec_evidence_lbl.setText(rec_evidence)
        self._rec_evidence_lbl.setVisible(bool(rec_evidence) and rec_evidence != impact_reason)
        self._apply_recommendation_style(rec_accent)
        self._ai_status_lbl.setText({
            "pending": tr("Queued for AI explanation"),
            "analyzing": tr("Analyzing startup behavior…"),
            "stopping": tr("Stopping… waiting for the AI server to finish the request it is "
                           "already working on."),
            "failed": tr("AI unavailable · using fallback explanation"),
            "disabled": tr("AI disabled for this entry"),
            "unconfigured": tr("No AI model configured · not analyzed"),
        }.get(entry.ai_status, ""))
        if entry.ai_status == "failed" and entry.ai_error:
            from app.services.ai_explainer import explain_ai_error
            self._ai_status_lbl.setToolTip(explain_ai_error(entry.ai_error))
        else:
            self._ai_status_lbl.setToolTip("")
        self._show_explanation(entry)
        # Where it is registered and how old the binary is: the two facts that
        # were a property row and a rail column, now one quiet line under the
        # path, the way Findings states size, count and last-updated together.
        meta = [_startup_source_text(entry.source_label)]
        if entry.target_modified_display:
            meta.append(tr("updated {date}", date=entry.target_modified_display))
        self._meta_lbl.setText("  ·  ".join(m for m in meta if m))
        self._meta_lbl.setToolTip(_rail_tooltip(entry) if _target_is_stale(entry) else "")
        self._impact_lbl.setText(tr(entry.impact) if entry.impact else "—")
        self._path_lbl.setText(entry.path or entry.command or "—")
        self._reason_lbl.setText(impact_reason)

    def update_entry(self, entry: StartupEntry):
        self.set_entry(entry)

    def _show_explanation(self, entry: StartupEntry):
        saved = has_saved_explanation(entry.ai_status, entry.ai_explanation)
        explanation = self._resolve_explanation(entry)
        self._explanation_lbl.setPlainText(explanation if saved else self._compact_text(explanation))
        self._explanation_lbl.setToolTip("" if saved else explanation)
        self._explanation_lbl.setVisible(bool(explanation) and
                                         (not saved or self._explanation_open or
                                          not self._ask_ai_visible_for(entry)))

    @staticmethod
    def _resolve_explanation(entry: StartupEntry) -> str:
        if has_saved_explanation(entry.ai_status, entry.ai_explanation):
            return entry.ai_explanation
        if entry.ai_status in ("disabled", "unconfigured") and entry.ai_explanation:
            return entry.ai_explanation
        # The built-in explanation, in the language shown now: it is stored
        # as English when the entry is detected.
        from app.services.startup_detector import startup_explanation_text
        fallback = startup_explanation_text(entry)
        if not fallback and getattr(entry, "system_managed", False):
            fallback = tr("Managed by Windows or the device vendor — the reason above is exact.")
        if entry.ai_status == "failed":
            return fallback or entry.ai_error or tr("Startup explanation failed.")
        if entry.ai_status in ("pending", "analyzing", "stopping"):
            return fallback or tr("Startup analysis is in progress.")
        return fallback or tr("Startup explanation not available yet.")

    @staticmethod
    def _compact_text(text: str, limit: int = 220) -> str:
        """Shorten an explanation for the panel, ending on a whole word.

        A hard slice cut mid-word — "Disabling startup removes background
        features until the app is opened manually. Disabl..." — which reads as
        corrupted text rather than as a summary. These explanations are written
        as three sentences, so preferring the last sentence end that fits
        usually yields a clean, complete thought; a word boundary is the
        fallback. The untruncated text stays available as the tooltip.
        """
        text = " ".join((text or "").split())
        if len(text) <= limit:
            return text
        window = text[:limit]
        end = max(window.rfind(". "), window.rfind("! "), window.rfind("? "))
        # Only if a sentence ends late enough to still say something.
        if end >= limit // 2:
            return window[:end + 1]
        cut = window.rfind(" ")
        return (window[:cut] if cut > 0 else window).rstrip(" ,;:") + "…"


def _publisher_text(entry) -> str:
    """The publisher as shown: a missing one is named in the user's language."""
    return entry.publisher or tr("Unknown publisher")


class StartupRightSidebar(QFrame):
    """Persistent right-side inspector for selected startup metadata."""

    def __init__(self, parent=None, ask_ai_cb=None):
        super().__init__(parent)
        self._ask_ai_cb = ask_ai_cb
        self.setObjectName("StartupRightSidebar")
        self.setMinimumWidth(280)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 12)
        layout.setSpacing(8)

        hdr = QHBoxLayout()
        hdr.setSpacing(8)
        title = QLabel(tr("STARTUP INSPECTION"))
        apply_tactical_label(title, font_size=8, letter_spacing=1)
        hdr.addWidget(title)
        self._meta = meta_caption(tr("// details"))
        hdr.addWidget(self._meta)
        hdr.addStretch()
        layout.addLayout(hdr)

        self._sep = QFrame()
        self._sep.setFixedHeight(1)
        layout.addWidget(self._sep)

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._scroll.setFrameShape(QFrame.NoFrame)
        style_container(self._scroll, "border: none; background: transparent;")

        self.detail_widget = StartupInspectorPanel(compact=True, ask_ai_cb=ask_ai_cb)
        style_container(self.detail_widget, "background: transparent; border: none;")
        self.detail_widget.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)
        self.detail_widget.set_embedded_header_visible(False)
        self._scroll.setWidget(self.detail_widget)
        layout.addWidget(self._scroll, stretch=1)

        self.apply_style()
        self.clear()

    def apply_style(self):
        p = get_palette()
        detail_bg = p.get("panel_alt", "#18241e")
        border = p.get("border_alt", "#2b3d33")
        line = QColor(p.get("border", "#213028"))
        line.setAlpha(58)
        line_rgba = f"rgba({line.red()}, {line.green()}, {line.blue()}, {line.alpha()})"
        self.setStyleSheet(
            f"QFrame#StartupRightSidebar {{ background: {detail_bg}; "
            f"border: 1px solid {border}; border-radius: 2px; }}"
        )
        self._sep.setStyleSheet(f"background: {line_rgba}; border: none;")
        # Scoped, like the copy in __init__. Unscoped here it cascaded into the
        # panel on every theme change and on construction — apply_style() runs
        # from the constructor — and took the border off Open in Explorer and
        # Copy path, which is the report this pass began with. The first sweep
        # missed it because the audits built the panel directly and the screen
        # in its empty state, and this sidebar is not built until results are.
        style_container(self.detail_widget,
                        f"background: {detail_bg}; border: none;")
        self.detail_widget._apply_section_styles()

    def set_entry(self, entry: StartupEntry):
        self.detail_widget.set_entry(entry)
        self._meta.setText(tr("// selected"))

    def clear(self):
        self.detail_widget.set_entry(None)
        self._meta.setText(tr("// details"))


class _StartupFilters(QWidget):
    """Keep related filters together as the list pane changes width."""

    def __init__(self, search_and_state: QWidget, categories: QWidget):
        super().__init__()
        self._groups = (search_and_state, categories)
        self._layout = QGridLayout(self)
        self._layout.setContentsMargins(14, 8, 14, 8)
        self._layout.setSpacing(8)
        self._layout.setSizeConstraint(QGridLayout.SetNoConstraint)
        self._stacked = None
        self._arrange()

    def minimumSizeHint(self):
        hint = super().minimumSizeHint()
        margins = self._layout.contentsMargins()
        hint.setWidth(max(group.minimumSizeHint().width() for group in self._groups)
                      + margins.left() + margins.right())
        return hint

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._arrange()

    def _arrange(self):
        margins = self._layout.contentsMargins()
        available = self.width() - margins.left() - margins.right()
        needed = sum(group.sizeHint().width() for group in self._groups)
        stacked = available < needed + self._layout.horizontalSpacing()
        if stacked == self._stacked:
            return
        self._stacked = stacked
        for group in self._groups:
            self._layout.removeWidget(group)
        search_and_state, categories = self._groups
        self._layout.addWidget(search_and_state, 0, 0)
        self._layout.addWidget(categories, int(stacked), int(not stacked), Qt.AlignLeft)
        self._layout.setColumnStretch(0, int(stacked))
        self._layout.setColumnStretch(1, int(not stacked))
        self.updateGeometry()


class StartupsScreen(QWidget):
    background_work_changed = Signal()
    _BTN_IDLE = "padding: 4px 10px; font-size: 11px;"

    def __init__(self, parent=None):
        super().__init__(parent)
        self._settings_store = None
        self._entries: list[StartupEntry] = []
        self._filtered: list[StartupEntry] = []
        self._selected_key: str | None = None
        self._row_widgets: dict[str, StartupListRow] = {}
        self._detail_widget: StartupInspectorPanel | None = None
        self._ai_worker: StartupAIWorker | None = None
        self._ask_workers: list = []  # single-entry on-demand "Ask AI" workers
        self._btn_retry_ai: QPushButton | None = None
        # The set of risks currently shown. Multi-select, matching Findings —
        # this used to be a single string, so the identical-looking chip row
        # behaved as radio buttons here and as toggles there. All four present
        # means "no filter".
        self._risk_filter: set[str] = set(STARTUP_RISK_ORDER)
        self._status_filter = "All"
        self._search = ""
        self._risk_btns: dict[str, QPushButton] = {}
        self._status_btns: dict[str, QPushButton] = {}
        self._count_lbl: QLabel | None = None
        self._list_layout: QVBoxLayout | None = None
        self._empty_lbl: QLabel | None = None
        # Rows are rebound, not rebuilt — see _rebuild_entry_list. The pool
        # outlives every filter change and every re-analysis.
        self._row_pool: list = []
        # Set the first time the page is opened, so a detection that finds
        # nothing does not restart on every visit.
        self._first_detection_started = False
        self._pending_adopt_render = False
        self._adopt_selection = ""
        # Typing is a burst; the list is rebuilt once at the end of it.
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(160)
        self._search_timer.timeout.connect(self._reapply_filters)
        self._right_sidebar: StartupRightSidebar | None = None

        self._build_ui()
        theme_signaller().theme_changed.connect(self._rebuild_styles)

    def set_settings_store(self, store):
        self._settings_store = store

    def _rebuild_styles(self, theme_key: str = ""):
        self._apply_detail_widget_style()
        if self._detail_widget is not None:
            self._detail_widget._apply_section_styles()
        if self._entries:
            self._show_results()
        else:
            self._show_idle()

    def _apply_detail_widget_style(self):
        if self._detail_widget is None:
            return
        if self._right_sidebar is not None:
            self._right_sidebar.apply_style()

    def _build_ui(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        style_container(self._scroll, "border: none;")
        outer.addWidget(self._scroll)

        self._show_idle()

    def _make_header(self, parent_layout: QVBoxLayout, analyzing: bool = False):
        header = QHBoxLayout()
        header.setSpacing(10)

        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        title = QLabel(tr("STARTUPS"))
        apply_tactical_label(title, font_size=16, letter_spacing=4)
        title_col.addWidget(title)
        sub = QLabel(tr("Disable or re-enable user startup entries · system entries are read-only"))
        sub.setObjectName("Dim")
        sub.setStyleSheet("font-size: 12px;")
        sub.setWordWrap(True)
        title_col.addWidget(sub)
        header.addLayout(title_col, stretch=1)

        self._queue_lbl = QLabel()
        self._queue_lbl.setObjectName("Muted")
        # From the palette, not a literal: #d8b46a is a dark-theme amber
        # and sat almost invisibly on the light "paper" theme.
        self._queue_lbl.setStyleSheet(
            "font-family: 'JetBrains Mono'; font-size: 10px; "
            f"color: {get_palette().get('review', '#d8b46a')};")
        self._queue_lbl.setVisible(False)
        header.addWidget(self._queue_lbl)

        self._btn_analyze = QPushButton(tr("Re-analyze") if analyzing else tr("Analyze Startups"))
        self._btn_analyze.setObjectName("Subtle")
        self._btn_analyze.setCursor(Qt.PointingHandCursor)
        self._btn_analyze.clicked.connect(self._analyze)
        header.addWidget(self._btn_analyze)

        self._btn_retry_ai = QPushButton(tr("Retry failed"))
        self._btn_retry_ai.setObjectName("Subtle")
        self._btn_retry_ai.setCursor(Qt.PointingHandCursor)
        self._btn_retry_ai.setVisible(False)
        self._btn_retry_ai.clicked.connect(self._retry_failed_ai)
        header.addWidget(self._btn_retry_ai)

        btn_tm = QPushButton(tr("Open Task Manager ↗"))
        btn_tm.setObjectName("Subtle")
        btn_tm.setCursor(Qt.PointingHandCursor)
        btn_tm.clicked.connect(self._open_task_manager)
        header.addWidget(btn_tm)

        parent_layout.addLayout(header)

    def _show_idle(self):
        """The page while the first detection is running.

        It used to be a button and a sentence asking for permission to look.
        Reading the registry and the Startup folders takes 275ms on the
        reporting machine — measured over three runs, 25 entries — which is
        not a cost worth an extra click, and the screen had nothing else to
        offer until it was paid. Opening the page is the request.

        Re-analyze stays in the header for the deliberate re-run, and it is
        still the only thing that re-asks the model.
        """
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(22, 16, 22, 22)
        layout.setSpacing(20)

        self._make_header(layout, analyzing=True)

        idle_frame = Panel()
        idle_lay = idle_frame.with_layout(vertical=True, margins=(24, 32, 24, 32), spacing=12)
        idle_lbl = QLabel(tr("Detecting Windows startup programs…"))
        idle_lbl.setAlignment(Qt.AlignCenter)
        idle_lbl.setObjectName("Muted")
        idle_lbl.setStyleSheet("font-size: 14px;")
        idle_lay.addWidget(idle_lbl)
        layout.addWidget(idle_frame)
        layout.addStretch()

        self._scroll.setWidget(content)

    def _show_results(self):
        # The page is rebuilt here, so the pooled rows go with it: they belong
        # to the list layout that is about to be replaced.
        self._row_widgets = {}
        self._row_pool = []

        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(22, 16, 22, 22)
        layout.setSpacing(12)

        self._make_header(layout, analyzing=True)
        self._build_summary(layout)
        self._build_body(layout)

        self._scroll.setWidget(content)
        self._reapply_filters(initial=True)

    def _build_summary(self, layout: QVBoxLayout):
        entries = self._entries
        total = len(entries)
        enabled = sum(1 for e in entries if e.enabled)
        needs_review = sum(1 for e in entries if e.risk == "Review")
        optional_count = sum(1 for e in entries if e.risk == "Optional")

        p = get_palette()
        cards_row = QHBoxLayout()
        cards_row.setSpacing(8)

        for hdr, val, unit, color in [
            (tr("TOTAL ENTRIES"), str(total), "", ""),
            (tr("ENABLED"), str(enabled), "", ""),
            (tr("NEEDS REVIEW"), str(needs_review),
             "", p.get("review", "#d8b46a")),
            (tr("OPTIONAL AT STARTUP"), str(optional_count), tr("manual launch is fine"), p.get("accent", "#7ab8d4")),
        ]:
            card = Panel()
            cl = card.with_layout(vertical=True, margins=(14, 10, 14, 10), spacing=2)

            h = QLabel(hdr)
            h.setObjectName("Muted")
            h.setStyleSheet("font-family: 'Silkscreen', 'JetBrains Mono'; font-size: 9px; letter-spacing: 2px;")
            cl.addWidget(h)

            vrow = QHBoxLayout()
            vrow.setSpacing(4)
            vrow.setAlignment(Qt.AlignBaseline)
            num_style = "font-family: 'JetBrains Mono'; font-size: 28px; font-weight: bold;"
            if color:
                num_style += f" color: {color};"
            n = QLabel(val)
            n.setStyleSheet(num_style)
            vrow.addWidget(n)
            if unit:
                u = QLabel(unit)
                u.setObjectName("Dim")
                u.setStyleSheet("font-size: 11px;")
                vrow.addWidget(u)
            vrow.addStretch()
            cl.addLayout(vrow)
            cards_row.addWidget(card, stretch=1)

        layout.addLayout(cards_row)

    def _filter_btn(self, label: str, active: bool) -> QPushButton:
        btn = QPushButton(label)
        btn.setObjectName("Subtle")
        btn.setCursor(Qt.PointingHandCursor)
        btn.setCheckable(True)
        btn.setChecked(active)
        btn.setStyleSheet("padding: 5px 10px; min-height: 18px; font-size: 11px;")
        return btn

    def _build_body(self, layout: QVBoxLayout):
        body = QWidget()
        body_layout = QHBoxLayout(body)
        body_layout.setContentsMargins(0, 0, 0, 0)
        body_layout.setSpacing(12)

        left_panel = Panel(alt=True)
        left_panel.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        left_layout = left_panel.with_layout(vertical=True, margins=(0, 0, 0, 0), spacing=0)
        self._build_left_panel(left_layout)
        body_layout.addWidget(left_panel, stretch=7)

        self._right_sidebar = StartupRightSidebar(ask_ai_cb=self._on_ask_ai_startup)
        self._right_sidebar.detail_widget.toggle_requested.connect(
            self._on_toggle_startup)
        self._right_sidebar.detail_widget.task_manager_requested.connect(
            self._open_task_manager)
        self._right_sidebar.detail_widget.task_scheduler_requested.connect(
            self._open_task_scheduler)
        self._detail_widget = self._right_sidebar.detail_widget
        body_layout.addWidget(self._right_sidebar, stretch=3)
        self._apply_detail_widget_style()

        layout.addWidget(body, stretch=1)

    def _build_left_panel(self, layout: QVBoxLayout):
        hdr = QHBoxLayout()
        hdr.setContentsMargins(14, 12, 14, 10)
        hdr.setSpacing(8)

        lbl = QLabel(tr("STARTUP ENTRIES"))
        apply_tactical_label(lbl, font_size=9, letter_spacing=2)
        hdr.addWidget(lbl)

        self._count_lbl = QLabel()
        self._count_lbl.setObjectName("Muted")
        self._count_lbl.setStyleSheet("font-family: 'JetBrains Mono'; font-size: 9px;")
        hdr.addWidget(self._count_lbl)
        hdr.addStretch()
        layout.addLayout(hdr)
        layout.addWidget(_separator())

        self._build_filters(layout)

        self._list_scroll = QScrollArea()
        self._list_scroll.setWidgetResizable(True)
        self._list_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        style_container(self._list_scroll, "border: none; background: transparent;")

        list_host = QWidget()
        self._list_layout = QVBoxLayout(list_host)
        self._list_layout.setContentsMargins(10, 8, 22, 8)
        self._list_layout.setSpacing(6)

        self._empty_lbl = QLabel(tr("No startup entries match the current filters."))
        self._empty_lbl.setAlignment(Qt.AlignCenter)
        self._empty_lbl.setObjectName("Muted")
        self._empty_lbl.setStyleSheet("font-size: 13px; padding: 24px 0px;")
        self._list_layout.addWidget(self._empty_lbl)
        self._list_layout.addStretch()

        self._list_scroll.setWidget(list_host)
        layout.addWidget(self._list_scroll, stretch=1)

    def _build_filters(self, layout: QVBoxLayout):
        search_and_state = QWidget()
        search_row = QHBoxLayout(search_and_state)
        search_row.setContentsMargins(0, 0, 0, 0)
        search_row.setSpacing(6)

        self._search_input = QLineEdit()
        self._search_input.setPlaceholderText(tr("Search startups…"))
        self._search_input.setAccessibleName(tr("Search startups…"))
        self._search_input.setMinimumWidth(168)
        self._search_input.setMaximumWidth(280)
        self._search_input.setFixedHeight(30)
        self._search_input.setText(self._search)
        self._search_input.setStyleSheet(
            f"font-family: 'JetBrains Mono'; font-size: 11px; "
            f"padding: 0px 10px; border-radius: 2px; "
            f"border: 1px solid {get_palette().get('border_alt', '#2b3d33')}; "
            f"background: {get_palette().get('panel', '#141d18')};"
        )
        self._search_input.textChanged.connect(self._on_search_typed)
        search_row.addWidget(self._search_input, 1)

        self._status_btns = {}
        for key in ("Enabled", "Disabled"):
            btn = self._filter_btn(tr(key), self._status_filter == key)
            btn.clicked.connect(lambda _=False, k=key: self._set_status_filter(k))
            self._status_btns[key] = btn
            search_row.addWidget(btn)
        search_row.addStretch()

        categories = QWidget()
        top = QHBoxLayout(categories)
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(6)

        self._all_risks_btn = self._filter_btn(
            tr("All"), len(self._risk_filter) == len(STARTUP_RISK_ORDER))
        self._all_risks_btn.clicked.connect(self._on_all_risks_clicked)
        top.addWidget(self._all_risks_btn)

        self._risk_btns = {}
        for key in STARTUP_RISK_ORDER:
            # Optional is a cleanup-oriented classifier name. On Startups it
            # means automatic launch is not normally required; the rows,
            # inspector, and summary card use the same startup-scoped label.
            btn = self._filter_btn(_startup_risk_label(key), key in self._risk_filter)
            btn.clicked.connect(lambda _=False, k=key: self._toggle_risk_filter(k))
            self._risk_btns[key] = btn
            top.addWidget(btn)

        layout.addWidget(_StartupFilters(search_and_state, categories))

    def _on_all_risks_clicked(self):
        """'All' means no filter — turn every risk chip back on."""
        self._risk_filter = set(STARTUP_RISK_ORDER)
        self._refresh_risk_chips()
        self._reapply_filters()

    def _toggle_risk_filter(self, key: str):
        """Add or remove one risk from the shown set.

        Turning the last one off would leave an empty list with no way back
        except All, so the final chip refuses to switch itself off.
        """
        if key in self._risk_filter:
            if len(self._risk_filter) == 1:
                self._risk_btns[key].setChecked(True)
                return
            self._risk_filter.discard(key)
        else:
            self._risk_filter.add(key)
        self._refresh_risk_chips()
        self._reapply_filters()

    def _refresh_risk_chips(self):
        for key, btn in self._risk_btns.items():
            btn.setChecked(key in self._risk_filter)
        showing_everything = len(self._risk_filter) == len(STARTUP_RISK_ORDER)
        self._all_risks_btn.setChecked(showing_everything)

    def _set_status_filter(self, label: str):
        self._status_filter = "All" if self._status_filter == label else label
        for lbl, btn in self._status_btns.items():
            btn.setChecked(lbl == self._status_filter)
        self._reapply_filters()

    def _on_search_typed(self, text: str):
        """Filter after the typing stops, not on every character.

        The same debounce the Findings search uses. Clearing the box is
        immediate: that is a person asking to see everything again, and making
        them wait for it reads as the screen being stuck.
        """
        self._search = text
        if not text:
            self._search_timer.stop()
            self._reapply_filters()
        else:
            self._search_timer.start()

    def _on_search_changed(self, text: str):
        self._search = text
        self._reapply_filters()

    def _passes_filter(self, entry: StartupEntry) -> bool:
        if entry.risk not in self._risk_filter:
            return False
        if self._status_filter == "Enabled" and not entry.enabled:
            return False
        if self._status_filter == "Disabled" and entry.enabled:
            return False
        if self._search:
            haystack = f"{entry.name} {_publisher_text(entry)} {entry.path} {entry.source_label} {entry.command}".lower()
            if self._search.lower() not in haystack:
                return False
        return True

    def _reapply_filters(self, initial: bool = False):
        self._filtered = [e for e in self._entries if self._passes_filter(e)]
        if self._selected_key and not any(e.key == self._selected_key for e in self._filtered):
            self._selected_key = None
        self._rebuild_entry_list()

    def _rebuild_entry_list(self):
        """Rebind the rows to the filtered entries. Never rebuild them.

        This used to clear the layout and construct a StartupListRow per entry
        on every keystroke in the search box. Measured on this screen: 73 ms
        for 25 entries, 306 ms for 100, 1034 ms for 300 — a visible freeze on
        every character typed, and identical whether or not an AI pass was
        running (73.7 ms idle against 74.3 ms during). The analysis was never
        the cause; it was just what people were doing when they noticed.

        A pooled row costs a rebind instead of a construction, which is the
        pattern the Findings list already uses for the same reason.
        """
        if self._list_layout is None:
            return

        if self._count_lbl is not None:
            self._count_lbl.setText(tr("// {shown} of {total} shown",
                                       shown=len(self._filtered), total=len(self._entries)))
            self._count_lbl.setVisible(len(self._filtered) != len(self._entries))

        self._row_widgets = {}
        empty = not self._filtered
        if self._empty_lbl is not None:
            self._empty_lbl.setVisible(empty)
        if empty:
            for spare in self._row_pool:
                spare.setVisible(False)
            self._selected_key = None
            self._clear_detail_sidebar()
            return

        selected_visible = False
        for index, entry in enumerate(self._filtered):
            if index < len(self._row_pool):
                row = self._row_pool[index]
                row.update_entry(entry)
            else:
                row = StartupListRow(entry)
                row.clicked.connect(self._select_entry)
                self._row_pool.append(row)
                # Before the trailing stretch, so the list stays top-aligned.
                self._list_layout.insertWidget(
                    self._list_layout.count() - 1, row)
            is_selected = entry.key == self._selected_key and bool(self._selected_key)
            row.set_selected(is_selected)
            selected_visible = selected_visible or is_selected
            self._row_widgets[entry.key] = row
            row.setVisible(True)
        for spare in self._row_pool[len(self._filtered):]:
            spare.setVisible(False)

        # No _sync_row_selection() here: the loop above already set it on every
        # row, and calling it again was a third full restyle of the list.
        if not selected_visible:
            self._selected_key = None
            self._clear_detail_sidebar()

    def _select_entry(self, key: str):
        entry = next((e for e in self._filtered if e.key == key), None)
        if entry is None:
            return
        if self._selected_key == key:
            self._selected_key = None
            self._sync_row_selection()
            self._clear_detail_sidebar()
            return
        self._selected_key = key
        self._sync_row_selection()
        self._show_detail_sidebar(entry)

    def _sync_row_selection(self):
        for row_key, row in self._row_widgets.items():
            row.set_selected(row_key == self._selected_key and bool(self._selected_key))

    def _show_detail_sidebar(self, entry: StartupEntry):
        if self._right_sidebar is None:
            return
        try:
            self._right_sidebar.set_entry(entry)
            if self._list_scroll is not None:
                row = self._row_widgets.get(entry.key)
                if row is not None:
                    self._list_scroll.ensureWidgetVisible(row, 0, 28)
        except Exception:
            # Recovering silently makes a real failure inside set_entry()
            # indistinguishable from "nothing is selected": the panel clears,
            # the action buttons stay hidden, and nothing anywhere says why.
            # That is the shape of a CI-only failure of
            # test_the_startup_inspector_actions_read_as_buttons which does not
            # reproduce locally, so record the cause before recovering. The
            # recovery below is unchanged — this line adds a log record and
            # nothing a user can see.
            _log.exception("startup inspector failed to show entry %r",
                           getattr(entry, "key", None))
            self._clear_detail_sidebar()

    def _on_toggle_startup(self, entry, enable: bool):
        """Switch one entry, then believe Windows rather than the click.

        The state shown afterwards is re-read from the registry, so a write
        that half-worked, or a change someone made in Task Manager in the
        meantime, cannot leave the row claiming something untrue.
        """
        from app.services import startup_control as sc

        code, detail = sc.set_enabled(entry, enable)
        if code == sc.OK:
            confirmed = sc.read_state(entry)
            if confirmed is not None:
                entry.enabled = confirmed
            self._refresh_one_entry(entry)
            return

        if code == sc.UNSUPPORTED:
            message = tr("Podbye cannot change this kind of startup entry.")
        elif code == sc.DENIED:
            message = tr("Windows refused the change. Refresh or check Task Manager to confirm the current state.")
        else:
            message = tr("The change could not be verified. Refresh or check Task Manager before trying again.")
        # Re-read regardless: if the write partly landed, the row must show
        # what is actually there rather than what was asked for.
        confirmed = sc.read_state(entry)
        if confirmed is not None:
            entry.enabled = confirmed
        self._refresh_one_entry(entry)
        panel = getattr(self._right_sidebar, "detail_widget", None)
        if panel is not None:
            panel._change_note.setText(message)

    def _refresh_one_entry(self, entry):
        """Redraw the row and the inspector for one entry, in place."""
        row = self._row_widgets.get(entry.key)
        if row is not None:
            row.update_entry(entry)
        if (self._right_sidebar is not None
                and self._selected_key == entry.key):
            self._right_sidebar.set_entry(entry)

    def _clear_detail_sidebar(self):
        if self._right_sidebar is None:
            return
        self._right_sidebar.clear()

    # ── Background work ───────────────────────────────────────────

    def _live_workers(self) -> list:
        """Every thread this screen owns — the bulk pass and each Ask AI.

        The per-entry workers were invisible to both methods below. They are
        parented to this screen, so a language switch (which rebuilds the
        shell and deletes the outgoing widget tree) or closing the app while
        one is thinking destroyed a running QThread: 0xC0000409, no traceback,
        the crash app/services/workers.py exists to prevent. Reachable by
        clicking Ask AI on a startup entry and then switching language — a
        local model takes seconds to minutes to answer.
        """
        workers = [self._ai_worker]
        workers.extend(getattr(self, "_ask_workers", []) or [])
        return [w for w in workers if w is not None]

    def busy_reason(self) -> str:
        for worker in self._live_workers():
            try:
                if worker.isRunning():
                    return tr("startup entries are being analyzed")
            except RuntimeError:
                continue        # the C++ object is already gone
        return ""

    def stop_background_work(self, timeout_ms: int = 3000) -> bool:
        from app.services.workers import stop_all
        return stop_all(*self._live_workers(), timeout_ms=timeout_ms)

    def closeEvent(self, event):
        """Never let the widget tree be destroyed over a live thread.

        Until the page detected on open, the only way to start the model was
        to click Analyze, so a screen that was merely built never owned a
        thread. It can now, which makes teardown a path that actually runs.
        """
        if not self.stop_background_work(500):
            event.ignore()
            return
        self._ai_worker = None
        self._ask_workers = []
        super().closeEvent(event)

    # Re-reading the registry and the Startup folders costs about a third of a
    # second, and a screen can be shown several times in a row while a window
    # settles. Collapse those into one read.
    #
    # Class-level, not per-instance: the rate limit belongs to the machine's
    # startup list, not to a particular widget. The app only ever has one of
    # these screens, so this changes nothing there - but it stops a rebuilt or
    # second instance re-reading the registry a moment after the first did.
    _REFRESH_INTERVAL_S = 3.0
    _last_refresh = 0.0

    def showEvent(self, event):
        """Refresh the list whenever the page is opened.

        Startup entries change outside this app - an installer adds one, an
        uninstaller leaves one behind - so a list built on a previous visit
        describes a machine that has moved on. Opening the page is when the
        user expects it to be true.
        """
        super().showEvent(event)
        if getattr(self, "_pending_adopt_render", False):
            # Entries were handed over while this screen was off-screen (a
            # shell rebuild for a language change). Draw them now.
            self._render_adopted()
        if not self._entries and not self._first_detection_started:
            # Paint the detecting state first, then read the machine on the
            # next turn of the event loop — otherwise the 275ms walk happens
            # before anything is drawn and the page arrives already finished,
            # with no sign it did anything.
            self._first_detection_started = True
            self._show_idle()
            QTimer.singleShot(0, self, self._analyze)
            return
        self._refresh_entries()

    def adopt_entries(self, entries: list, selected_key: str = "",
                      render_now: bool = False) -> None:
        """Take over a previous screen's detection results.

        Used when the shell is rebuilt for a language change. Without it the
        new screen starts empty, re-walks the registry and the Startup folders
        on the UI thread, and throws away every AI explanation those entries
        were carrying — answers the model spent minutes on, written in
        ai_explanation_language, which a UI language change does not touch.

        The entries hold raw values (``source_label``, ``impact``,
        ``risk_reason``); every one of them is passed through tr() at render
        time, so they display in the new language without being re-detected.
        """
        if not entries:
            return
        self._entries = list(entries)
        self._first_detection_started = True
        # Held aside rather than assigned: _select_entry() is a *toggle*, so
        # setting _selected_key first and then calling it deselects the row
        # instead of restoring it.
        self._adopt_selection = (selected_key
                                 if selected_key
                                 and any(e.key == selected_key for e in entries)
                                 else "")
        self._selected_key = None
        self._reapply_filters()
        # Rendering is deferred unless this screen is the one on screen. A
        # language switch rebuilds every screen, and drawing rows for the five
        # the user is not looking at is what turned a 2.4s switch into 3.9s.
        # showEvent paints them on the way in, which is a cost they would pay
        # then anyway.
        if render_now or self.isVisible():
            self._render_adopted()
        else:
            self._pending_adopt_render = True

    def _render_adopted(self) -> None:
        """Draw entries handed over by a previous screen, and reselect."""
        self._pending_adopt_render = False
        self._show_results()
        key = getattr(self, "_adopt_selection", "")
        self._adopt_selection = ""
        if key:
            self._selected_key = None
            self._select_entry(key)

    def _refresh_entries(self):
        """Re-read the machine and merge into what is already on screen.

        Deliberately does not touch the model. An automatic refresh may not
        start work that costs money and minutes: Re-analyze is the action that
        re-runs the AI, and it stays the only one that does. A newly appeared
        entry is listed immediately and carries no verdict until asked for.
        """
        if self._ai_worker and self._ai_worker.isRunning():
            return                      # a full analysis is mid-flight; leave it alone
        if not self._entries:
            # Nothing to refresh yet. The first read of the machine stays the
            # explicit action it already was - the idle page offers "Analyze
            # Startups" for it - because walking the registry and the Startup
            # folders on a page the user has only glanced at is work nobody
            # asked for. This is the refresh, not the first analysis.
            return

        now = time.monotonic()
        if now - StartupsScreen._last_refresh < self._REFRESH_INTERVAL_S:
            return
        StartupsScreen._last_refresh = now

        from app.services.startup_detector import detect_startup_entries
        try:
            found = detect_startup_entries()
        except Exception:
            return                      # a refresh nobody asked for must not break the page

        # Carry the AI work across for entries that are still here. Matching is
        # by key, which is what the row widgets and the selection are keyed on.
        previous = {e.key: e for e in self._entries}
        for entry in found:
            old = previous.get(entry.key)
            if old is None:
                continue
            entry.ai_status = old.ai_status
            entry.ai_explanation = old.ai_explanation
            entry.recommendation = old.recommendation

        self._entries = found
        # Nothing is cleared first: the rows on screen are replaced by the
        # rebuilt list, so reopening does not blank a list mid-read.
        self._reapply_filters()
        # The selected entry may have been uninstalled between visits.
        if self._selected_key and self._selected_key not in {e.key for e in self._entries}:
            self._selected_key = None
            self._clear_detail_sidebar()

    def _analyze(self):
        # retire_worker, not a bare wait(): a thread that will not stop in
        # time is disowned there, so dropping this reference cannot destroy a
        # QThread mid-run.
        from app.services.workers import retire_worker
        retire_worker(self._ai_worker, 500)
        self._ai_worker = None

        from app.services.startup_detector import detect_startup_entries
        self._entries = detect_startup_entries()
        self._filtered = [e for e in self._entries if self._passes_filter(e)]
        self._selected_key = None
        self._show_results()
        self._start_ai()

    def _start_ai(self, entries: list | None = None):
        """Run the model over *entries*, defaulting to the whole list.

        The worker analyses everything it is handed - there is no skip for an
        entry that already has a verdict - so the subset matters. Re-analyze
        passes nothing and gets the full run it promises; the refresh on open
        passes only what arrived since the last visit, or opening the page
        would silently do the expensive thing the button is for.
        """
        if not self._settings_store:
            return
        if not self._settings_store.get("ai_startups_enabled", True):
            for e in self._entries:
                e.ai_status = "disabled"
            self._reapply_filters()
            return

        # The same rule the per-item Ask AI path has always applied: with no
        # model chosen there is nothing to ask. This path did not check, so
        # opening Startups on a stock install started a worker that walked
        # every entry against an endpoint that was not there — one failed
        # request per program, a thread doing nothing useful for as long as
        # the timeouts took, and every row ending on "failed" as though the
        # analysis had been tried and gone wrong. Not configured is not a
        # failure, and it is not the same state.
        if not self._settings_store.get("ai_model", ""):
            for e in self._entries:
                e.ai_status = "unconfigured"
            self._reapply_filters()
            return

        targets = self._entries if entries is None else entries
        if not targets:
            return

        # One at a time. Re-analyze, the refresh on open and an adopted list
        # can each land here, and two workers over the same entries race each
        # other onto the same rows.
        if self._ai_worker is not None and self._ai_worker.isRunning():
            return

        from app.services.workers import retire_worker
        retire_worker(self._ai_worker)
        self._ai_worker = StartupAIWorker(targets, self._settings_store, parent=self)
        self._ai_worker.entry_updated.connect(self._on_ai_entry_updated)
        self._ai_worker.queue_status.connect(self._on_queue_status)
        self._ai_worker.finished.connect(self.background_work_changed.emit)
        self._ai_worker.start()
        self.background_work_changed.emit()

    def _on_ask_ai_startup(self, entry: StartupEntry) -> str:
        """On-demand AI for a single startup entry — runs even when startup AI
        is switched off. Returns "" when queued, or a reason code otherwise."""
        if not self._settings_store:
            return "unavailable"
        if not self._settings_store.get("ai_model", ""):
            from PySide6.QtWidgets import QMessageBox
            QMessageBox.information(
                self, tr("AI model needed"),
                tr("Select an AI model in Settings to use Ask AI."),
            )
            return "no-model"
        for old in self._live_workers():
            if old.isRunning() and any(e is entry for e in old._entries):
                old.cancel()
        # Queued until the worker holds the AI slot; it says "analyzing" when
        # the request is actually sent.
        entry.ai_status = "pending"
        entry.ai_explanation = ""
        entry.ai_error = ""
        worker = StartupAIWorker([entry], self._settings_store, parent=self)
        worker.entry_updated.connect(self._on_ai_entry_updated)
        worker.queue_status.connect(self._on_queue_status)
        # Keep a reference so the QThread isn't collected mid-run, and drop it
        # (and its signals) once finished.
        self._ask_workers.append(worker)
        worker.finished.connect(lambda w=worker: self._finish_ask_worker(w))
        worker.start()
        self.background_work_changed.emit()
        return ""

    def _finish_ask_worker(self, worker):
        from app.services.workers import retire_worker
        retire_worker(worker)
        if worker in self._ask_workers:
            self._ask_workers.remove(worker)
        worker.deleteLater()
        self.background_work_changed.emit()

    def _on_ai_entry_updated(self, entry: StartupEntry):
        row = self._row_widgets.get(entry.key)
        if row is not None:
            row.update_entry(entry)
        if self._selected_key == entry.key and self._right_sidebar is not None:
            self._show_detail_sidebar(entry)
        if self._btn_retry_ai is not None:
            ai_running = self._ai_worker is not None and self._ai_worker.isRunning()
            has_failed = any(e.ai_status == "failed" for e in self._entries)
            self._btn_retry_ai.setVisible(has_failed and not ai_running)

    def _on_queue_status(self, status: str):
        lbl = getattr(self, "_queue_lbl", None)
        if lbl is None:
            return
        if status == "waiting":
            # U+25D4, not U+25D0 — see _AI_SYMBOL in findings_table_model.
            lbl.setText(tr("◔ AI queued — waiting for another analysis to finish"))
            lbl.setVisible(True)
        else:
            lbl.setVisible(False)

    def _retry_failed_ai(self):
        failed = [e for e in self._entries if e.ai_status == "failed"]
        if not failed:
            return
        for entry in failed:
            entry.ai_status = "none"
            entry.ai_explanation = ""
            entry.ai_error = ""
        if self._btn_retry_ai is not None:
            self._btn_retry_ai.setVisible(False)
        # retire_worker, not a bare wait(): a thread that will not stop in
        # time is disowned there, so dropping this reference cannot destroy a
        # QThread mid-run.
        from app.services.workers import retire_worker
        retire_worker(self._ai_worker, 500)
        self._ai_worker = None
        if not self._settings_store:
            return
        self._rebuild_entry_list()
        self._ai_worker = StartupAIWorker(failed, self._settings_store, parent=self)
        self._ai_worker.entry_updated.connect(self._on_ai_entry_updated)
        self._ai_worker.queue_status.connect(self._on_queue_status)
        self._ai_worker.finished.connect(self.background_work_changed.emit)
        self._ai_worker.start()
        self.background_work_changed.emit()

    def _open_task_manager(self):
        try:
            subprocess.Popen(["taskmgr.exe"])
        except OSError:
            pass

    def _open_task_scheduler(self):
        try:
            subprocess.Popen(["mmc.exe", "taskschd.msc"])
        except OSError:
            pass
