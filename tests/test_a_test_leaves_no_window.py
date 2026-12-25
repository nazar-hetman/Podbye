"""A window that a test forgets is gone before the next test starts.

Forgotten screens piled up through a batch and each later style sheet had to
restyle them all, which is a good part of why the Qt job in CI became slow.
"""
import shiboken6
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QWidget

from app.themes.theme_manager import theme_signaller


def test_what_a_test_built_goes_and_the_rest_stays(qapp, request):
    conftest = next(plugin for plugin in request.config.pluginmanager.get_plugins()
                    if hasattr(plugin, "remove_windows_left"))
    earlier = QWidget()
    before = set(conftest.lone_windows())
    forgotten, shared, inside = QWidget(), QWidget(), QWidget(earlier)
    # Held as a screen is held: by a connection to a signal of the whole app.
    changed, holder = theme_signaller().theme_changed, lambda _key: forgotten.update()
    changed.connect(holder)
    shared.setProperty(conftest.SHARED_ACROSS_TESTS, True)
    try:
        conftest.remove_windows_left(before)
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        assert not shiboken6.isValid(forgotten)
        assert all(shiboken6.isValid(kept) for kept in (earlier, shared, inside))
    finally:
        changed.disconnect(holder)
        shared.deleteLater()
        earlier.deleteLater()
