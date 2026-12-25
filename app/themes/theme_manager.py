"""Theme manager for Podbye — loads QSS files and exposes palette constants.

Typography:
  body_font   = Inter          — UI text, labels, buttons
  mono_font   = JetBrains Mono — tables, paths, metrics, feeds
  pixel_font  = Silkscreen     — tiny section headers, badges, wordmark
"""

import os

from PySide6.QtCore import QObject, Signal

THEME_DIR = os.path.dirname(os.path.abspath(__file__))


class _ThemeSignaller(QObject):
    """Module-level broadcaster — screens subscribe once in their constructor."""
    theme_changed = Signal(str)   # emits theme_key after each theme switch


_signaller = _ThemeSignaller()


def theme_signaller() -> _ThemeSignaller:
    """Return the singleton signaller for theme-change subscriptions."""
    return _signaller

# ─── Font family names (must match loaded TTF family names) ───
_BODY  = "Inter"
_MONO  = "JetBrains Mono"
_PIXEL = "Silkscreen"

PALETTES = {
    "forest": {
        "bg":           "#0c1511",
        "bg_deep":      "#070c09",
        "panel":        "#151e18",
        "panel_alt":    "#19231c",
        "panel_hover":  "#1f2c24",
        "border":       "#25332b",
        "border_alt":   "#32443a",
        "border_hover": "#486252",
        "text":         "#d9e1db",
        "text_dim":     "#93a297",
        "text_faint":   "#6a7c71",
        "accent":       "#7aa88a",
        "accent_hover": "#96bd9f",
        "accent_soft":  "#1c2d23",
        "on_accent":    "#070c09",
        "safe":         "#7aa88a",
        "review":       "#c7a66c",
        "risk":         "#c67a69",
        "optional":     "#6e93a8",
        "safe_soft":    "#1c2d23",
        "review_soft":  "#2a2316",
        "risk_soft":    "#2a1d1a",
        "optional_soft": "#18262d",
        "tint_bg":      "#101a15",
        "header_font":  _PIXEL,
        "body_font":    _BODY,
        "mono_font":    _MONO,
    },
    "amber": {
        "bg":           "#141312",
        "bg_deep":      "#0c0b0a",
        "panel":        "#1c1a18",
        "panel_alt":    "#222020",
        "panel_hover":  "#2a2725",
        "border":       "#2e2b28",
        "border_alt":   "#3d3935",
        "border_hover": "#575049",
        "text":         "#ebdbbd",
        "text_dim":     "#a29a8d",
        "text_faint":   "#837c72",
        "accent":       "#d79c54",
        "accent_hover": "#e4b572",
        "accent_soft":  "#32281c",
        "on_accent":    "#0b0805",
        "safe":         "#b0bc6a",
        "review":       "#d5c173",
        "risk":         "#cb785d",
        "optional":     "#7e96a4",
        "safe_soft":    "#222613",
        "review_soft":  "#262213",
        "risk_soft":    "#2a1a13",
        "optional_soft": "#1c2228",
        "tint_bg":      "#171514",
        "header_font":  _PIXEL,
        "body_font":    _BODY,
        "mono_font":    _MONO,
    },
    "mono": {
        "bg":           "#080808",
        "bg_deep":      "#030303",
        "panel":        "#161616",
        "panel_alt":    "#1d1d1d",
        "panel_hover":  "#252525",
        "border":       "#2a2a2a",
        "border_alt":   "#3a3a3a",
        "border_hover": "#4a4a4a",
        "text":         "#f0f0f0",
        "text_dim":     "#9a9a9a",
        "text_faint":   "#707070",
        "accent":       "#c2c2c2",
        "accent_hover": "#dcdcdc",
        "accent_soft":  "#262626",
        "on_accent":    "#050505",
        "safe":         "#86a89f",
        "review":       "#bea26f",
        "risk":         "#bb786c",
        "optional":     "#8c9ba4",
        "safe_soft":    "#121918",
        "review_soft":  "#1a1711",
        "risk_soft":    "#1a1311",
        "optional_soft": "#15181b",
        "tint_bg":      "#121212",
        "header_font":  _PIXEL,
        "body_font":    _BODY,
        "mono_font":    _MONO,
    },
    "paper": {
        "bg":           "#ece5d8",
        "bg_deep":      "#dbd1c0",
        "panel":        "#f3ede1",
        "panel_alt":    "#e6ddcd",
        "panel_hover":  "#ddd4c4",
        "border":       "#bfb29f",
        "border_alt":   "#9f907d",
        "border_hover": "#817360",
        "text":         "#232621",
        "text_dim":     "#5c5e52",
        "text_faint":   "#7b776b",
        "accent":       "#6a7562",
        "accent_hover": "#525b4d",
        "accent_soft":  "#d8cfbe",
        "on_accent":    "#f3ede1",
        "safe":         "#5c7358",
        "review":       "#92714a",
        "risk":         "#8f5d52",
        "optional":     "#4f6678",
        "safe_soft":    "#dad1c1",
        "review_soft":  "#e3d8c3",
        "risk_soft":    "#e2d3cb",
        "optional_soft": "#d6dde1",
        "tint_bg":      "#e2d9c8",
        "header_font":  _PIXEL,
        "body_font":    _BODY,
        "mono_font":    _MONO,
    },
}

THEME_NAMES = ["Forest", "Amber", "Black", "Paper"]
THEME_KEYS  = ["forest", "amber", "mono", "paper"]

_current_theme_key = "forest"


# ─── Category color palettes ─────────────────────────────────────
# These are data colours, not theme accents. A category's colour is what ties
# a row marker to its slice of the donut, so it carries meaning the way a key
# on a chart does — which means it has to survive the theme, not follow it.
#
# Black used to get its own greyscale ramp here. That broke the mapping twice
# over: the donut went grey while the row markers stayed coloured, and the
# ramp held only nine distinct greys for nineteen categories, so Applications,
# Media and Protected / Restricted were all #dedede — three different slices
# the eye had no way to tell apart. Black's monochrome treatment belongs to
# chrome, surfaces, borders, text and controls; the data keeps its colours.
#
# Two palettes, then, split by background rather than by theme: one for the
# dark themes and one for Paper, whose light surface needs deeper, more
# saturated inks. Measured on Black's panel the dark set sits at the same
# readability as on Forest's and Amber's — min 2.13 against 2.00 and 2.04 —
# so sharing it puts Black on the footing the other two already had.

# Protected / Restricted and Unknown used to repeat Media and Documents
# exactly, so four categories drew as two colours: a row and its donut segment
# could agree with each other and still be indistinguishable from a different
# category's pair. Both moved into hue bands the palette was not using - 315
# and 53 - and both were picked to sit in its muted tier (L 0.36-0.50,
# S 0.21-0.38) rather than to maximise separation, so the set still reads as
# one family. Each clears dE 21 from every other category, measured against
# the palette's own tightest existing pair, Applications / Media at dE 18.

_DARK_CATEGORY_COLORS = {
    "Applications": "#086798",
    "Application Data": "#11a5b1",
    "System": "#b00f50",
    "Dev Artifacts": "#409e02",
    "Cache & Temp": "#8f6304",
    "AI / ML": "#6e33ce",
    "Browser Data": "#8f80e7",
    "Databases & Saves": "#d46d7c",
    "Media": "#33546b",
    "Documents": "#578a8f",
    "Archives": "#7a3748",
    "Games": "#578149",
    "Virtual Machines": "#6d5837",
    "User Profile": "#554286",
    "System Logs": "#7d79aa",
    "Duplicates": "#a27075",
    "Protected / Restricted": "#8a4478",
    "Unknown": "#948d55",
    "Other": "#d1d1d1",
}

_CATEGORY_COLORS = {
    # One object, deliberately shared: a category means the same thing in every
    # dark theme, and a second copy is a second thing to forget to update.
    "forest": _DARK_CATEGORY_COLORS,
    "amber": _DARK_CATEGORY_COLORS,
    "mono": _DARK_CATEGORY_COLORS,
    "paper": {
        "Applications": "#1d8ac7",
        "Application Data": "#2b9860",
        "System": "#91006f",
        "Dev Artifacts": "#8b3305",
        "Cache & Temp": "#ca5d30",
        "AI / ML": "#8e5bf5",
        "Browser Data": "#2c37c9",
        "Databases & Saves": "#d83299",
        "Media": "#4c7592",
        "Documents": "#507c60",
        "Archives": "#632b51",
        "Games": "#603626",
        "Virtual Machines": "#96614d",
        "User Profile": "#7563aa",
        "System Logs": "#2d3c7c",
        "Duplicates": "#9e547c",
        "Protected / Restricted": "#4c7592",
        "Unknown": "#507c60",
        "Other": "#1f1f1f",
    },
}


def rgba(hex_color: str, alpha: float) -> str:
    """CSS rgba() from a #rrggbb palette colour.

    Qt parses an eight-digit hex as #AARRGGBB, so appending two alpha digits to
    a #rrggbb value silently reorders the channels into a different colour
    rather than fading the one you asked for.
    """
    h = hex_color.lstrip("#")
    if len(h) != 6:
        return hex_color
    r, g, b = (int(h[i:i + 2], 16) for i in (0, 2, 4))
    return f"rgba({r}, {g}, {b}, {alpha:.2f})"


def get_category_colors(theme_key: str = None) -> dict:
    """Return the category color map for the given theme (defaults to active theme)."""
    if theme_key is None:
        theme_key = _current_theme_key
    return _CATEGORY_COLORS.get(theme_key, _CATEGORY_COLORS["forest"])


def get_palette(theme_key: str = None) -> dict:
    if theme_key is None:
        theme_key = _current_theme_key
    return PALETTES.get(theme_key, PALETTES["forest"])


def build_qss(theme_key: str) -> str:
    """Build complete QSS for the given theme key."""
    global _current_theme_key
    _current_theme_key = theme_key
    p = get_palette(theme_key)
    qss = _BASE_QSS.format(**p)
    _signaller.theme_changed.emit(theme_key)
    return qss


# ─────────────────────────────────────────────────────────
#  Master QSS template — matched to Podbye design system
#
#  Typography hierarchy (design):
#    64px  mono 300   — hero big number
#    48px  mono 300   — secondary big number
#    36px  mono 300   — stat card number
#    14px  pixel      — screen crumb / wordmark
#    13px  body 500   — primary body text, nav items
#    12px  body 500   — buttons, labels, secondary
#    11px  body       — chips
#    10px  pixel/mono — eyebrows, headers (uppercase)
#     9px  pixel      — build version, tiny labels
#
#  Color philosophy:
#    {text}       — primary text
#    {text_dim}   — secondary descriptions, help text
#    {text_faint} — muted, timestamps, disabled, footnotes
#    {accent}     — highlights, active states, primary button bg
# ─────────────────────────────────────────────────────────

_BASE_QSS = """
/* ─── Podbye — Generated QSS — Design System v2 ─── */

* {{
    margin: 0;
    padding: 0;
    outline: none;
}}

/* QMainWindow paints the page background. Plain QWidgets inherit colour
 * and font but NOT a background — otherwise every custom container
 * (model_w / ai_lang_w / ai_toggle_w / method_w in Settings, etc.)
 * filled itself with bg colour and read as a darker rectangle on top
 * of its parent panel. */
QMainWindow {{
    background-color: {bg};
}}
/* Dialogs are top-level windows, so the QMainWindow rule above never reached
 * them: every dialog painted Qt's default #efefef while inheriting the light
 * text colour from the QWidget rule below. On the three dark themes that put
 * near-white text on light grey — the close prompt, the cleanup confirmation
 * and the Ask AI dialog were all barely readable. Naming QDialog explicitly
 * is safe in a way that styling QWidget is not: it matches only real dialogs,
 * not the custom containers described above. */
QDialog, QMessageBox {{
    background-color: {bg};
    color: {text};
}}
/* QMessageBox builds its own children, and anything it does not paint falls
 * back to the *system* palette — which on a Windows light theme is white text
 * on white. Naming the parts leaves nothing for the OS to decide. */
QMessageBox QLabel {{
    background: transparent;
    color: {text};
}}
QDialogButtonBox {{
    background: transparent;
}}
/* A layout's spacing cannot be set from a stylesheet, and the default one in
 * a message box put the buttons all but touching. A margin does the same job
 * from here, so every popup in the app spaces its buttons alike. */
QDialogButtonBox QPushButton {{
    min-width: 92px;
    margin-left: 8px;
}}
QMainWindow, QWidget {{
    color: {text};
    font-family: "{body_font}";
    font-size: 13px;
}}

/* ─── Scrollbars ─── */
QScrollBar:vertical {{
    background: {bg_deep};
    width: 8px;
    border: none;
}}
QScrollBar::handle:vertical {{
    background: {border_alt};
    min-height: 40px;
    border-radius: 0px;
}}
QScrollBar::handle:vertical:hover {{
    background: {text_faint};
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
    height: 0px;
}}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
    background: none;
}}
QScrollBar:horizontal {{
    background: {bg_deep};
    height: 8px;
    border: none;
}}
QScrollBar::handle:horizontal {{
    background: {border_alt};
    min-width: 40px;
}}
QScrollBar::handle:horizontal:hover {{
    background: {text_faint};
}}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{
    width: 0px;
}}
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{
    background: none;
}}

/* ─── Panels ─── */
QFrame[frameShape="1"] {{
    border: 1px solid {border};
}}
QFrame#Panel {{
    background-color: {panel};
    border: 1px solid {border_alt};
    border-radius: 2px;
}}
QFrame#PanelAlt {{
    background-color: {panel_alt};
    border: 1px solid {border_alt};
    border-radius: 2px;
}}

/* ─── Labels — typography hierarchy ─── */
QLabel {{
    background: transparent;
    border: none;
    color: {text};
    font-size: 13px;
    font-weight: 500;
}}
QLabel#Dim {{
    color: {text_dim};
    font-size: 12px;
    font-weight: 500;
}}
QLabel#Muted {{
    color: {text_faint};
    font-size: 11px;
    font-weight: 500;
}}
QLabel#Accent {{
    color: {accent};
}}
QLabel#SectionHeader {{
    color: {text_dim};
    font-family: "{header_font}", "JetBrains Mono";
    font-size: 10px;
    letter-spacing: 2px;
    padding: 4px 0px;
}}
QLabel#Eyebrow {{
    color: {text_faint};
    font-family: "{header_font}", "JetBrains Mono";
    font-size: 10px;
    letter-spacing: 3px;
    padding: 2px 0px;
}}
QLabel#BigNumber {{
    font-family: "{mono_font}";
    font-size: 28px;
    font-weight: 300;
    color: {text};
}}
QLabel#Wordmark {{
    font-family: "{header_font}", "JetBrains Mono";
    font-size: 14px;
    color: {text};
    letter-spacing: 5px;
}}
QLabel#Slogan {{
    font-family: "JetBrains Mono";
    font-size: 9px;
    color: {text_faint};
    letter-spacing: 1px;
}}

/* ─── Buttons ─── */
QPushButton {{
    background-color: {panel_alt};
    color: {text};
    border: 1px solid {border_alt};
    padding: 7px 14px;
    font-family: "{body_font}";
    font-size: 12px;
    font-weight: 500;
    min-height: 28px;
    border-radius: 2px;
}}
QPushButton:hover {{
    background-color: {panel_hover};
    border-color: {border_hover};
}}
QPushButton:pressed {{
    background-color: {accent_soft};
}}
QPushButton:disabled {{
    color: {text_faint};
    border-color: {border};
    background-color: {bg_deep};
}}
QPushButton#Primary {{
    background-color: {accent};
    color: {on_accent};
    border: 1px solid {accent};
    font-weight: 600;
    border-radius: 2px;
}}
QPushButton#Primary:hover {{
    background-color: {accent_hover};
    border-color: {accent_hover};
}}
QPushButton#Primary:pressed {{
    background-color: {accent_hover};
    border-color: {accent_hover};
}}
QPushButton#Primary:focus {{
    border-color: {text};
}}
QPushButton#Primary:disabled {{
    background-color: {accent_soft};
    color: {text_dim};
    border-color: {border_alt};
}}
QPushButton#Danger {{
    background-color: {risk};
    color: {on_accent};
    border: 1px solid {risk};
    font-weight: 600;
    border-radius: 2px;
}}
QPushButton#Danger:hover {{
    border-color: {text};
}}
QPushButton#Danger:pressed {{
    background-color: {risk_soft};
    color: {risk};
}}
QPushButton#Danger:focus {{
    border-color: {text};
}}
QPushButton#Ghost {{
    background-color: {panel_hover};
    border: 1px solid {border_hover};
    color: {text};
    padding: 7px 14px;
    border-radius: 2px;
}}
QPushButton#Ghost:hover {{
    background-color: {tint_bg};
    border-color: {border_hover};
}}
QPushButton#Ghost:disabled {{
    color: {text_faint};
    border-color: {border};
    background: transparent;
}}
QPushButton#Subtle {{
    background-color: {panel_hover};
    border: 1px solid {border_hover};
    color: {text_dim};
    padding: 7px 14px;
    border-radius: 2px;
}}
QPushButton#Subtle:hover {{
    color: {text};
    border-color: {border_hover};
    background-color: {tint_bg};
}}
QPushButton#SecondaryAction {{
    background-color: {panel_alt};
    border: 1px solid {border_alt};
    color: {text};
    padding: 7px 14px;
    border-radius: 2px;
}}
QPushButton#SecondaryAction:hover {{
    background-color: {panel_hover};
    border-color: {border_hover};
}}
QPushButton#SecondaryAction:pressed {{
    background-color: {tint_bg};
    border-color: {border_hover};
}}
QPushButton#SecondaryAction:focus {{
    border-color: {accent};
}}
QPushButton#SecondaryAction:disabled {{
    background-color: {bg_deep};
    color: {text_faint};
    border-color: {border};
}}
QPushButton#LinkButton {{
    background: transparent;
    color: {text_dim};
    border: none;
    border-bottom: 1px solid transparent;
    padding: 0px 0px 1px 0px;
    min-height: 0px;
    font-size: 11px;
    font-weight: 500;
    text-align: left;
}}
QPushButton#LinkButton:hover {{
    color: {accent};
    border-bottom: 1px solid {accent};
}}
QPushButton#LinkButton:pressed {{
    color: {accent_hover};
    border-bottom: 1px solid {accent_hover};
}}
QPushButton#LinkButton:focus {{
    color: {text};
    border-bottom: 1px solid {accent};
}}

/* ─── Sidebar ─── */
QFrame#Sidebar {{
    background-color: {bg_deep};
    border-right: 1px solid {border};
}}
QPushButton#SidebarBtn {{
    background: transparent;
    border: none;
    border-left: 2px solid transparent;
    color: {text_dim};
    text-align: left;
    padding: 7px 14px 7px 16px;
    font-size: 13px;
    font-family: "{body_font}";
    border-radius: 0px;
}}
QPushButton#SidebarBtn:hover {{
    background-color: {panel_alt};
    border-left: 2px solid {border_hover};
    color: {text};
}}
QPushButton#SidebarBtnActive {{
    background-color: {accent_soft};
    border: none;
    border-left: 2px solid {accent};
    color: {text};
    text-align: left;
    padding: 7px 14px 7px 16px;
    font-size: 13px;
    font-family: "{body_font}";
    border-radius: 0px;
}}

/* ─── Topbar ─── */
QFrame#Topbar {{
    background-color: {bg_deep};
    border-bottom: 1px solid {border};
}}
QFrame#SidebarDivider {{
    background-color: {border_alt};
    border: none;
}}

/* ─── Tables ─── */
QTableWidget, QTreeWidget, QTableView {{
    background-color: transparent;
    alternate-background-color: transparent;
    border: none;
    gridline-color: transparent;
    color: {text};
    font-family: "{mono_font}";
    font-size: 12px;
    selection-background-color: {accent_soft};
    selection-color: {text};
}}
QTableWidget::item, QTreeWidget::item, QTableView::item {{
    padding: 10px 10px;
    border-bottom: 1px solid {border};
}}
QTableWidget::item:hover, QTreeWidget::item:hover, QTableView::item:hover {{
    background-color: {panel_alt};
}}
QTableWidget::item:selected, QTreeWidget::item:selected, QTableView::item:selected {{
    background-color: {accent_soft};
    color: {text};
    border-bottom: 1px solid {border_alt};
}}
QTableWidget:focus, QTreeWidget:focus, QTableView:focus {{
    border: 1px solid {border_alt};
}}
QHeaderView::section {{
    background-color: {panel};
    color: {text_faint};
    border: none;
    border-bottom: 1px solid {border};
    border-right: none;
    padding: 10px 10px;
    font-family: "{mono_font}";
    font-size: 10px;
    font-weight: 500;
    letter-spacing: 2px;
}}

/* ─── Checkboxes — minimal tactical ─── */
QCheckBox {{
    spacing: 8px;
    color: {text};
    font-size: 12px;
}}
QCheckBox::indicator {{
    width: 14px;
    height: 14px;
    border: 1px solid {border_alt};
    background: {bg_deep};
    border-radius: 2px;
}}
QCheckBox::indicator:hover {{
    border-color: {border_hover};
    background: {panel_alt};
}}
QCheckBox::indicator:checked {{
    background: {accent_soft};
    border-color: {accent};
    /* NB Qt does NOT draw a checkmark once ::indicator carries a background
       and border — a checked box styled this way is an empty filled square.
       app.widgets.controls.TacticalCheckBox paints its own tick and is what
       the app uses; this block only covers any stray plain QCheckBox. */
}}
QCheckBox::indicator:checked:hover {{
    background: {panel_hover};
    border-color: {accent_hover};
}}
QCheckBox::indicator:disabled {{
    border-color: {text_faint};
}}

/* ─── Combo Box ─── */
QComboBox {{
    background-color: {panel_alt};
    color: {text};
    border: 1px solid {border_alt};
    padding: 7px 28px 7px 10px;
    font-size: 12px;
    min-height: 28px;
    border-radius: 2px;
}}
QComboBox:hover {{
    border-color: {border_hover};
    background-color: {panel_hover};
}}
QComboBox:focus {{
    border-color: {accent};
}}
QComboBox::drop-down {{
    border: none;
    width: 24px;
    background: transparent;
}}
QComboBox::down-arrow {{
    image: none;
    width: 0px;
    height: 0px;
    border-left: 4px solid transparent;
    border-right: 4px solid transparent;
    border-top: 5px solid {text_dim};
    margin-right: 8px;
}}
QMenu#SelectByRisk {{
    background-color: {panel};
    color: {text};
    border: 1px solid {border_alt};
}}
QMenu#SelectByRisk::item {{ padding: 6px 16px; }}
QMenu#SelectByRisk::item:disabled {{ color: {text_faint}; }}
QMenu#SelectByRisk::item:selected {{ background-color: {accent_soft}; }}
QComboBox QAbstractItemView {{
    background-color: {panel};
    color: {text};
    border: 1px solid {border};
    selection-background-color: {accent_soft};
    selection-color: {text};
    padding: 2px;
}}

/* ─── Line Edit ─── */
QLineEdit {{
    background-color: {panel_alt};
    color: {text};
    border: 1px solid {border_alt};
    padding: 7px 10px;
    font-size: 12px;
    selection-background-color: {accent_soft};
    min-height: 28px;
    border-radius: 2px;
}}
QLineEdit:focus {{
    border-color: {accent};
}}

/* ─── Progress Bar ─── */
QProgressBar {{
    background-color: {bg_deep};
    border: 1px solid {border};
    height: 6px;
    text-align: center;
    color: {text_dim};
    font-family: "{mono_font}";
    font-size: 9px;
    border-radius: 0px;
}}
QProgressBar::chunk {{
    background-color: {accent};
    border-radius: 0px;
}}

/* ─── Tab Widget ─── */
QTabWidget::pane {{
    border: 1px solid {border};
    background-color: {bg};
    padding: 4px;
}}
QTabBar::tab {{
    background-color: transparent;
    color: {text_dim};
    border: none;
    border-bottom: 2px solid transparent;
    padding: 9px 14px;
    font-size: 12px;
    font-family: "{body_font}";
    font-weight: 500;
}}
QTabBar::tab:selected {{
    color: {text};
    border-bottom: 2px solid {accent};
}}
QTabBar::tab:hover:!selected {{
    color: {text};
}}

/* ─── Splitter ─── */
QSplitter::handle {{
    background-color: {border};
}}
QSplitter::handle:horizontal {{
    width: 1px;
}}
QSplitter::handle:vertical {{
    height: 1px;
}}

/* ─── Disabled state ─── */
QPushButton#Subtle:disabled {{
    color: {text_faint};
    border-color: {border};
    background: transparent;
}}

/* ─── Tooltip ─── */
QToolTip {{
    background-color: {panel_hover};
    color: {text};
    border: 1px solid {border_hover};
    padding: 6px 8px;
    font-size: 12px;
    border-radius: 2px;
}}

/* ─── Slider — industrial ─── */
QSlider {{
    background: transparent;
    min-height: 20px;
}}
QSlider::groove:horizontal {{
    border: 1px solid {border};
    height: 4px;
    background: {bg_deep};
    border-radius: 0px;
    margin: 0px;
}}
QSlider::handle:horizontal {{
    background: {accent};
    border: 1px solid {accent};
    width: 10px;
    height: 14px;
    margin: -6px 0;
    border-radius: 0px;
}}
QSlider::handle:horizontal:hover {{
    background: {accent_hover};
    border-color: {accent_hover};
}}
QSlider::sub-page:horizontal {{
    background: {accent_hover};
    border: 1px solid {border};
    border-radius: 0px;
}}

/* ─── Status Bar area ─── */
QFrame#StatusBlock {{
    background-color: {bg_deep};
    border-top: 1px solid {border_alt};
}}

/* ─── Checked chip / toggle button ─── */
QPushButton#Subtle:checked {{
    background-color: {accent_soft};
    color: {text};
    border-color: {accent};
}}
QPushButton#Subtle:checked:hover {{
    background-color: {accent};
    color: {on_accent};
}}

/* ─── Focus indicators (subtle) ─── */
QPushButton:focus {{
    border-color: {border_hover};
}}
QLineEdit:focus, QComboBox:focus {{
    border-color: {accent};
}}
QCheckBox:focus {{
    outline: none;
}}

/* ─── Text Edit / Console Feed ─── */
QTextEdit, QPlainTextEdit {{
    background-color: {bg_deep};
    color: {text_dim};
    border: 1px solid {border};
    padding: 12px 14px;
    font-size: 11px;
    font-family: "{mono_font}";
    selection-background-color: {accent_soft};
    line-height: 155%;
}}
QTextEdit:focus, QPlainTextEdit:focus {{
    border-color: {accent};
}}

/* ─── Scroll area transparent ─── */
QScrollArea {{
    background: transparent;
    border: none;
}}
QScrollArea > QWidget > QWidget {{
    background: transparent;
}}

/* ─── Group Box ─── */
QGroupBox {{
    border: 1px solid {border};
    margin-top: 10px;
    padding-top: 14px;
    color: {text_dim};
    font-size: 12px;
    border-radius: 2px;
}}
QGroupBox::title {{
    subcontrol-origin: margin;
    padding: 0 8px;
    color: {text_faint};
    font-family: "{header_font}", "JetBrains Mono";
    font-size: 10px;
    letter-spacing: 2px;
}}

/* ─── Settings inner nav rail ─── */
QFrame#SettingsRail {{
    background-color: {bg_deep};
    border-right: 1px solid {border};
}}
"""
