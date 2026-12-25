"""Sidebar navigation widget for Podbye — matches mockup design."""
from __future__ import annotations

from PySide6.QtWidgets import (
    QFrame, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QApplication,
)
from PySide6.QtCore import Signal, Qt
from app.i18n import tr
from app.widgets.controls import ElidedLabel
from app.widgets.panels import apply_tactical_label
from app.widgets.logo import logo_pixmap
from app.themes.theme_manager import get_palette, theme_signaller


def _nav_label(name: str) -> str:
    """The sidebar's label for a screen, which may be shorter than its name.

    The nav column is 119px of a fixed 196px sidebar, and an inflected
    language does not always have a word that fits: "Quick Cleanup" is 96px in
    English, 126 in Ukrainian, 128 in German and 136 in Polish, so three
    languages were cut mid-word with an ellipsis.

    Shrinking the type was considered and rejected — per-language font sizes
    are a trap the next locale falls into, and this is the most-read text in
    the app. Shortening the shared string was rejected too: "Швидке очищення"
    is the right phrase in a sentence about what the cleanup did, and only the
    sidebar has 119px.

    So a language may define ``nav:<screen>`` for a short form, and gets the
    full name when it does not. English needs none.
    """
    key = "nav:" + name
    short = tr(key)
    # tr() returns the key when there is no entry. Falling back to *name* here
    # would hand back the English screen name and undo the translation for
    # every language that does not need a short form.
    return tr(name) if short == key else short


class SidebarButton(QPushButton):
    """A sidebar navigation button with icon + shortcut hint."""

    def __init__(self, text: str, icon_char: str = "", shortcut: str = "", parent=None):
        super().__init__(parent)
        self.screen_name = text
        self._icon_char = icon_char
        self._shortcut = shortcut
        self.setObjectName("SidebarBtn")
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedHeight(34)
        self._setup_layout(text, icon_char, shortcut)

    def _setup_layout(self, text, icon_char, shortcut):
        lay = QHBoxLayout(self)
        lay.setContentsMargins(16, 0, 14, 0)
        lay.setSpacing(10)

        icon = QLabel(icon_char)
        icon.setFixedWidth(14)
        icon.setStyleSheet("font-size: 12px; background: transparent; border: none;")
        icon.setAlignment(Qt.AlignCenter)
        # Children must not absorb mouse events — otherwise QPushButton:hover
        # only fires when the cursor is in the narrow gaps between the icon
        # and the text labels, which is what makes the sidebar feel like
        # hover "works from time to time".
        icon.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        lay.addWidget(icon)
        self._icon_lbl = icon

        # Elided, not plain: the sidebar is a fixed 196px and leaves the name
        # ~119px, so a long translation was cut mid-glyph with no ellipsis and
        # no tooltip ("Автозавантаження" needed 129px). A shorter term is the
        # real fix per language; this is the guard for the next one.
        name = ElidedLabel(text)
        name.setStyleSheet(
            "font-size: 13px; letter-spacing: 0.4px; background: transparent; border: none;"
        )
        name.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        lay.addWidget(name, stretch=1)
        self._name_lbl = name

        if shortcut:
            hint = QLabel(shortcut)
            hint.setObjectName("Muted")
            hint.setStyleSheet("font-family: 'JetBrains Mono'; font-size: 10px; background: transparent; border: none;")
            hint.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            hint.setAttribute(Qt.WA_TransparentForMouseEvents, True)
            lay.addWidget(hint)
            self._hint_lbl = hint

    def set_active(self, active: bool):
        self.setObjectName("SidebarBtnActive" if active else "SidebarBtn")
        self.style().unpolish(self)
        self.style().polish(self)


class Sidebar(QFrame):
    """Left navigation sidebar with brand, nav sections, and compact status block."""

    screen_changed = Signal(str)

    NAV_ITEMS = {
        "WORKSTATION": [
            ("Home",          "⌂",  "⌘1"),
            ("Quick Cleanup", "⚡", "⌘2"),
            ("Analyze",       "◎",  "⌘3"),
            ("Findings",      "≡",  "⌘4"),
            ("Startups",      "⏻",  "⌘5"),
            # Not U+25F7 (◷): absent from both bundled fonts, so it rendered
            # as a .notdef box — the same failure the Settings icon hit below.
            # U+21BA is in the font and reads as "go back over what happened".
            ("History",       "↺",  "⌘6"),
        ],
        "SYSTEM": [
            # Not a gear: the bundled UI font has no U+2699, so Windows fell
            # back to the colour emoji font, whose glyphs are bitmaps and
            # ignore the label's colour. It stayed pale lavender on the light
            # Paper theme while every other icon followed the palette. U+229B
            # is in the font, so it inherits the colour like the rest.
            ("Settings",      "⊛",  "⌘7"),
        ],
    }

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("Sidebar")
        self.setFixedWidth(196)
        self._buttons: list[SidebarButton] = []
        self._build_ui()

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # Brand area
        brand_frame = QFrame()
        brand_layout = QHBoxLayout(brand_frame)
        brand_layout.setContentsMargins(14, 6, 14, 16)
        brand_layout.setSpacing(10)

        # Brand mark — the Cycle, in the active theme's text colour. Wider
        # than tall, so the label is too; 26px high keeps the row's height.
        self._logo_lbl = QLabel()
        self._logo_lbl.setStyleSheet("background: transparent; border: none;")
        self._logo_lbl.setFixedSize(36, 26)
        self._logo_lbl.setAlignment(Qt.AlignCenter)
        self._render_logo()
        theme_signaller().theme_changed.connect(self._render_logo)
        brand_layout.addWidget(self._logo_lbl)

        brand_text = QVBoxLayout()
        brand_text.setSpacing(4)
        wordmark = QLabel("PODBYE")
        wordmark.setObjectName("Wordmark")
        brand_text.addWidget(wordmark)

        from app.version import short_version
        version = QLabel(short_version())
        version.setObjectName("Muted")
        version.setStyleSheet("font-family: 'JetBrains Mono'; font-size: 9px; letter-spacing: 1px;")
        brand_text.addWidget(version)
        brand_layout.addLayout(brand_text)
        brand_layout.addStretch()

        layout.addWidget(brand_frame)

        # What the name means, for everyone who does not read Ukrainian:
        # "Podbye" is подбай — take care of it. A wordmark that has to be
        # explained is a wordmark with a line under it. Full sidebar width
        # rather than beside the mark, because 196px minus the logo leaves
        # nowhere for a sentence to go.
        self._slogan = QLabel(tr("Take care of your system"))
        self._slogan.setObjectName("Slogan")
        self._slogan.setWordWrap(True)
        self._slogan.setContentsMargins(14, 0, 14, 0)
        layout.addWidget(self._slogan)
        layout.addSpacing(12)

        # Navigation sections
        for index, (section, items) in enumerate(self.NAV_ITEMS.items()):
            if index > 0:
                layout.addSpacing(12)
                divider = QFrame()
                divider.setObjectName("SidebarDivider")
                divider.setFixedHeight(1)
                layout.addWidget(divider)
                layout.addSpacing(8)
            sec_lbl = QLabel(tr(section))
            sec_lbl.setObjectName("SectionHeader")
            apply_tactical_label(
                sec_lbl,
                font_size=8,
                letter_spacing=3,
                # Left-aligned, so the right padding never shows; at 16px
                # the Spanish "ESTACIÓN DE TRABAJO" was 5px too wide for the
                # fixed-width sidebar and lost its last letter.
                padding="14px 8px 6px 16px",
            )
            sec_lbl.setStyleSheet(sec_lbl.styleSheet() + " background: transparent; border: none;")
            sec_lbl.setFixedHeight(32)
            layout.addWidget(sec_lbl)

            for name, icon, shortcut in items:
                btn = SidebarButton(_nav_label(name), icon, shortcut)
                btn.screen_name = name  # keep English key for routing
                btn.clicked.connect(lambda checked=False, n=name: self._on_click(n))
                self._buttons.append(btn)
                layout.addWidget(btn)

        layout.addStretch()

        # Status block — compact live app state
        status = QFrame()
        status.setObjectName("StatusBlock")
        status_layout = QVBoxLayout(status)
        status_layout.setContentsMargins(14, 12, 14, 12)
        status_layout.setSpacing(0)

        op_row = QHBoxLayout()
        op_row.setSpacing(6)
        dot = QLabel("●")
        dot.setObjectName("Accent")
        dot.setStyleSheet("font-size: 6px; background: transparent; border: none;")
        dot.setFixedWidth(10)
        op_row.addWidget(dot)
        op_lbl = QLabel(tr("Ready"))
        op_lbl.setObjectName("Muted")
        op_lbl.setStyleSheet(
            "font-family: 'JetBrains Mono'; font-size: 10px; "
            "letter-spacing: 1px; background: transparent; border: none;"
        )
        op_lbl.setAlignment(Qt.AlignVCenter | Qt.AlignLeft)
        op_lbl.setWordWrap(True)
        op_row.addWidget(op_lbl)
        op_row.addStretch()
        status_layout.addLayout(op_row)
        self._status_lbl = op_lbl

        layout.addWidget(status)

    def _render_logo(self, theme_key: str = None):
        """Keep the transparent Cycle mark legible against the active sidebar."""
        foreground = get_palette(theme_key)["text"]
        dpr = 1.0
        screen = QApplication.primaryScreen()
        if screen is not None:
            dpr = screen.devicePixelRatio()
        self._logo_lbl.setPixmap(logo_pixmap(foreground, 36, dpr))

    def _on_click(self, name: str):
        self._set_active(name)
        self.screen_changed.emit(name)

    def _set_active(self, name: str):
        for btn in self._buttons:
            btn.set_active(btn.screen_name == name)

    def set_screen(self, name: str):
        self._set_active(name)

    def update_status(self, status: str = ""):
        """Refresh the compact footer status."""
        self._status_lbl.setText(status or tr("Ready"))
