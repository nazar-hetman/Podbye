"""Text a scan stored in English is shown in the reader's language."""
import pytest

from app.i18n import plural_form, set_language, tr, tr_count
from app.models.reasons import translate_reason
from app.models.stored_text import log_text, name_text, reason_text, shown_name


@pytest.fixture
def language():
    yield set_language
    set_language("English")


@pytest.mark.parametrize("count,uk,pl", [
    (0, "many", "many"), (1, "one", "one"), (2, "few", "few"), (4, "few", "few"),
    (5, "many", "many"), (11, "many", "many"), (12, "many", "many"), (14, "many", "many"),
    (21, "one", "many"), (22, "few", "few"), (25, "many", "many"), (101, "one", "many"),
    (111, "many", "many"), (112, "many", "many"), (1.5, "many", "many"),
])
def test_the_form_follows_the_number(count, uk, pl):
    assert plural_form("uk", count) == uk
    assert plural_form("pl", count) == pl
    assert plural_form("de", count) == ("one" if count == 1 else "many")


def test_a_count_is_written_in_its_own_form(language):
    language("Ukrainian")
    assert [tr("{n} categories", n=n) for n in (1, 2, 5, 21)] == [
        "1 категорія", "2 категорії", "5 категорій", "21 категорія"]
    assert tr("{n} items", n="1,002") == "1,002 елементи"       # formatted by the screen
    assert tr("// {n:,} items · {size}", n=1002, size="1 GB") == "// 1,002 елементи · 1 GB"
    assert tr_count("{n} items", 22, n=22) == "22 елементи"
    language("Polish")
    assert [tr("+{n} more kinds", n=n) for n in (1, 2, 5, 22)] == [
        "+1 kolejny typ", "+2 kolejne typy", "+5 kolejnych typów", "+22 kolejne typy"]
    language("English")
    assert tr("across {n_cats} categories", n_cats=1) == "across 1 category"


def test_a_form_a_language_does_not_have_falls_back_to_the_template(language):
    language("German")
    assert tr("{n} categories", n=2) == "2 Kategorien"


@pytest.mark.parametrize("stored,shown", [
    ("Loose documents in Projects", "Окремі документи в Projects"),
    ("Steam (app data)", "Steam (дані програми)"),
    ("Crash Dumps – Chrome", "Дампи збоїв – Chrome"),
    ("Misc files in Old · mostly images", "Різні файли в Old · переважно зображення"),
    ("Misc files in Old · images and videos", "Різні файли в Old · зображення та відео"),
    ("Visual Studio Code", "Visual Studio Code"),
])
def test_a_name_podbye_made_up_is_translated(language, stored, shown):
    language("Ukrainian")
    assert name_text(stored) == shown
    language("English")
    assert name_text(stored) == stored


def test_a_folders_own_name_is_left_alone(language):
    language("Ukrainian")
    assert shown_name({"name": "Yarn cache", "path": "C:/work/Yarn cache"}) == "Yarn cache"
    assert shown_name({"name": "Yarn cache", "path": "C:/u/AppData/Yarn"}) == "Кеш Yarn"


def test_a_reason_without_its_template_is_translated(language):
    language("Ukrainian")
    saved = {"risk_reason": "Likely database for Signal"}
    assert translate_reason(saved) == "Імовірно, база даних Signal"
    assert reason_text("Something Podbye never wrote") == "Something Podbye never wrote"


def test_the_scan_log_is_translated(language):
    line = "[scan] 1,200 items scanned · 3.4 GB · 900/s"
    assert log_text(line) == line
    language("Ukrainian")
    assert log_text(line) == "[scan] проскановано елементів: 1,200 · 3.4 GB · 900/с"
    # A reason inside a line is a text of its own.
    assert "Немає доступу" in log_text("[protected] Permission denied: 4 item(s) skipped")
    # Timings are for whoever reads a report.
    assert log_text("[perf] grouping 1.2s") == "[perf] grouping 1.2s"


def test_search_finds_the_name_on_the_screen_and_the_stored_one(language, qapp):
    from app.models.findings_table_model import FindingsFilterProxy
    language("Ukrainian")
    searched = FindingsFilterProxy._searched_name({"name": "Loose documents in Work"})
    assert "окремі документи" in searched and "loose documents" in searched
    assert "документи" in FindingsFilterProxy._name_words(searched)
