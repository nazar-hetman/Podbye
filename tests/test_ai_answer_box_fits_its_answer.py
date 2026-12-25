"""The Ask AI / View explanation window is as tall as its answer.

The answer box had a fixed size: a two-line answer floated in a mostly empty
panel (520 x 334 for two lines of text), and a long answer was cut to the
same small box with the screen half empty. Measured after the change on a
1920 x 1032 work area: the two-line answer opens at 520 x 196, a long one
grows to 60% of the screen and scrolls past that.

Pinned: the box takes the answer's height, never under three lines and never
over 60% of the screen; the whole answer is visible when it fits; the
buttons stay on screen; once shown, the user's own resizing is kept.
"""
import types

import pytest
from PySide6.QtCore import QObject, Signal

from app.widgets.text_fit import available_geometry

SHORT = "This folder holds packages a JavaScript project downloaded. It is rebuilt by npm install."
LONG = " ".join(["This is one sentence of a long AI answer that keeps going."] * 120)


class _Explainer(QObject):
    finding_updated = Signal(object)

    def explain_item(self, item, **_kw):
        return "queued"


def pump(qapp, n=5):
    for _ in range(n):
        qapp.processEvents()


def _dialog(qapp, answer="", cached=""):
    from app.widgets.ask_ai_dialog import AskAIDialog
    item = types.SimpleNamespace(name="node_modules", path="E:/Projects/app/node_modules",
                                 ai_status="ready" if answer else "", ai_explanation=answer,
                                 ai_error="")
    dialog = AskAIDialog(item, _Explainer(), cached_answer=cached)
    dialog.show()
    pump(qapp)
    return dialog


def _text_height(body):
    doc = body.document()
    doc.setTextWidth(body.viewport().width())
    return doc.size().height()


def test_a_short_answer_gets_a_small_window(qapp):
    dialog = _dialog(qapp, SHORT)
    try:
        body = dialog._body
        lines = body.fontMetrics().lineSpacing()
        assert body.viewport().height() >= _text_height(body) - 1   # all of it shown
        # Two lines of text: the three-line floor, and no big empty box.
        assert body.height() <= dialog._min_answer_height() + lines
    finally:
        dialog.close()


def test_a_cached_answer_is_fitted_the_same_way(qapp):
    dialog = _dialog(qapp, cached=SHORT)
    try:
        body = dialog._body
        assert body.height() <= dialog._min_answer_height() + body.fontMetrics().lineSpacing()
    finally:
        dialog.close()


def test_a_long_answer_uses_the_screen_but_no_more_than_60_percent(qapp):
    dialog = _dialog(qapp, LONG)
    try:
        avail = available_geometry(dialog).height()
        body = dialog._body
        # About 60%: the layout may hand the box a few more pixels once the
        # temporary limits are released.
        assert body.height() <= avail * 0.6 + body.fontMetrics().lineSpacing()
        assert body.height() >= avail * 0.6 - 60       # grew, rather than a small box
        assert _text_height(body) > body.viewport().height()  # the rest scrolls
        assert dialog.frameGeometry().bottom() <= dialog.screen().availableGeometry().bottom()
        assert dialog._btn_close.isVisible()
    finally:
        dialog.close()


def test_the_box_is_never_shorter_than_three_lines(qapp):
    dialog = _dialog(qapp, "Yes.")
    try:
        assert dialog._body.height() >= dialog._body.fontMetrics().lineSpacing() * 3
    finally:
        dialog.close()


def test_the_users_size_is_kept_after_the_answer_is_shown(qapp):
    dialog = _dialog(qapp, SHORT)
    try:
        dialog.resize(dialog.width(), dialog.height() + 200)
        pump(qapp)
        tall = dialog.height()
        dialog._set_status("")          # any later refit
        pump(qapp)
        assert dialog.height() == tall
    finally:
        dialog.close()


def test_the_user_can_still_make_the_window_smaller(qapp):
    dialog = _dialog(qapp, LONG)
    try:
        assert dialog._body.minimumHeight() == dialog._min_answer_height()
        assert dialog._body.maximumHeight() > 10_000
    finally:
        dialog.close()
