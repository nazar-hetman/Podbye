"""The three metric cards on Home share one top and one bottom edge.

TOTAL SIZE carries the risk bar and is taller; the other two, fixed at their
own height, were centred beside it and sat 8 px lower in every theme.
"""
from PySide6.QtWidgets import QWidget

from app.screens.home import HomeScreen


def test_metric_cards_line_up(qapp):
    home = HomeScreen()
    home.resize(1100, 2400)
    while home._dynamic_container.count():
        home._dynamic_container.takeAt(0)
    home._build_metrics_row(total_size=34_000_000_000, findings=120, ai_ready=0,
                            risk_totals={"Safe": 3, "Review": 2, "Protected": 1},
                            cat_totals={"a": 1})
    home.show()
    qapp.processEvents()
    try:
        row = home._dynamic_container.itemAt(home._dynamic_container.count() - 1).layout()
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
