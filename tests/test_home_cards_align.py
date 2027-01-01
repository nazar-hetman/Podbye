"""The three metric cards on Home share one top and one bottom edge.

TOTAL SIZE carries the risk bar and is taller; the other two, fixed at their
own height, were centred beside it and sat 8 px lower in every theme.
"""
from PySide6.QtWidgets import QWidget

from app.screens.home import HomeScreen


def test_metric_cards_line_up(qapp):
    home = HomeScreen()
    home.resize(1100, 2400)
    while home._summary_container.count():
        home._summary_container.takeAt(0)
    home._build_metrics_row(total_size=34_000_000_000, findings=120, ai_ready=0,
                            risk_totals={"Safe": 3, "Review": 2, "Protected": 1},
                            cat_totals={"a": 1})
    home.show()
    qapp.processEvents()
    try:
        row = home._summary_container.itemAt(home._summary_container.count() - 1).layout()
        cards = [row.itemAt(i).widget() for i in range(row.count())
                 if isinstance(row.itemAt(i).widget(), QWidget)]
        assert len(cards) == 3
        assert len({c.geometry().top() for c in cards}) == 1
        assert len({c.geometry().bottom() for c in cards}) == 1
        # A tall window does not stretch the row.
        assert cards[0].height() == cards[0].sizeHint().height()
    finally:
        home.deleteLater()
        qapp.processEvents()


def test_home_reads_from_the_totals_to_the_drives_to_the_analysis(qapp, tmp_path, monkeypatch):
    """All-time impact, the three cards, the drives, then the scan itself."""
    from PySide6.QtWidgets import QLabel, QPushButton
    from app.state import session_store as store
    from tests.test_home_shows_drive_space import DRIVES
    monkeypatch.setenv("APPDATA", str(tmp_path))
    data = store.build_snapshot(
        session_id="a", target="C:/", scan_mode="smart", status="completed", start_time=1000.0,
        scanned_count=1, total_size=1, category_totals={}, risk_totals={"Safe": 1},
        findings_dicts=[], entities_dicts=[], scan_roots=["C:/"])
    assert store.save_session(data) and store.append_to_history(data)
    home = HomeScreen()
    home.resize(1100, 1200)
    home._drives.set_drives(DRIVES)
    home.show()
    qapp.processEvents()
    try:
        def top(widget):
            return widget.mapTo(home, widget.rect().topLeft()).y()

        labels = {w.text(): w for w in home.findChildren(QLabel) if w.isVisible()}
        [opens] = [b for b in home.findChildren(QPushButton)
                   if b.isVisible() and "findings" in b.text().lower()]
        places = [top(labels["ALL-TIME IMPACT"]), top(labels["TOTAL SIZE"]),
                  top(home._drives), top(opens)]
        assert places == sorted(places) and len(set(places)) == 4, places
        assert not any("GREW" in text for text in labels)
        for _ in range(2):              # and stays so, with nothing doubled
            home.refresh()
            qapp.processEvents()
        assert sum(w.text() == "TOTAL SIZE" for w in home.findChildren(QLabel)
                   if w.isVisible()) == 1
        assert top(home._drives) == places[2]
    finally:
        home.hide()
        home.deleteLater()
        qapp.processEvents()
