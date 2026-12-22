"""What is asked of an answer before it is shown: its alphabet, and one word of
advice the panel can compare with Podbye's own rule."""
import pytest

from app.models.ai_answers import DETAILED, QUICK, advice_of, answers_of, land, stand_in
from app.models.smart_entity import SmartEntity
from app.services.ai_answer import (
    WRONG_ALPHABET, checked, split_advice, wrong_alphabet)
from app.services.folder_sample import sample_folder
from app.services.prompt_builder import build_entity_prompt

UA = "Це засіб для роботи з мультимедіа, який використовують інші програми на цьому комп'ютері."


# ── the word at the end ───────────────────────────────────────────

@pytest.mark.parametrize("raw,text,advice", [
    ("It plays media.\n[UNINSTALL]", "It plays media.", "uninstall"),
    ("It plays media. [KEEP]", "It plays media.", "keep"),
    ("It plays media.\n**[PARTS]**.", "It plays media.", "parts"),
    ("It plays media.\nCHECK", "It plays media.", "check"),
    # Prose is never cut, and a tag nobody asked for is not advice.
    ("There is nothing left to CHECK", "There is nothing left to CHECK", ""),
    ("It plays media.", "It plays media.", ""),
    ("[KEEP] it for now, it is yours.", "[KEEP] it for now, it is yours.", ""),
])
def test_the_advice_word_is_taken_off_the_text(raw, text, advice):
    assert split_advice(raw) == (text, advice)


# ── the alphabet ──────────────────────────────────────────────────

@pytest.mark.parametrize("text,language,wrong", [
    (UA, "Ukrainian", False),
    (UA + " Це 多媒体 бібліотека.", "Ukrainian", True),
    (UA + " Він у папці GStreamer (msvc_x86_64).", "Ukrainian", False),
    ("This is a multimedia framework that other programs on this PC use.", "Ukrainian", True),
    (UA, "English", True),
    ("Größe und Übersicht: ein Werkzeug für Medien, das andere Programme nutzen.", "German", False),
    ("OK", "Ukrainian", False),
])
def test_an_answer_in_the_wrong_alphabet_is_noticed(text, language, wrong):
    assert wrong_alphabet(text, language) is wrong


def test_letters_the_item_itself_has_are_allowed():
    text = "The folder 微信 belongs to WeChat, a chat program many people use every day."
    assert wrong_alphabet(text, "English")
    assert not wrong_alphabet(text, "English", known="Entity: 微信")


def test_it_is_asked_again_once_and_then_given_up():
    asked = []

    def model(*answers):
        replies = iter(answers)

        def ask(prompt):
            asked.append(prompt)
            return True, next(replies)
        return ask
    assert checked(model("Це 多媒体", UA), "P", "Ukrainian") == (True, UA)
    assert len(asked) == 2 and asked[1].startswith("P") and "Ukrainian" in asked[1]
    assert checked(model("Це 多媒体", "也是"), "P", "Ukrainian") == (False, WRONG_ALPHABET)
    assert checked(model(UA), "P", "Ukrainian") == (True, UA)
    assert checked(lambda _p: (False, "offline"), "P", "Ukrainian") == (False, "offline")


# ── two answers with two jobs ─────────────────────────────────────

def _prompt(sample="", length="standard"):
    return build_entity_prompt(
        path="C:/Program Files/gstreamer", name="gstreamer", entity_type="application",
        entity_type_label="Application", size="4.2 GB", file_count=900, folder_count=40,
        category="Applications", risk="Review", children_sample=["1.0"],
        contents_sample=sample, length=length)


def test_the_quick_answer_may_not_describe_what_it_has_not_seen():
    assert "have not looked inside" in _prompt()


def test_the_detailed_answer_does_not_repeat_what_the_quick_one_said():
    prompt = _prompt("Measured contents: largest subfolders: lib (3 GB).")
    assert "do not say it again" in prompt and "have not looked inside" not in prompt
    assert "50 words" in _prompt("x", "compact") and "140 words" in _prompt("x", "detailed")


def test_no_answer_may_suggest_clearing_parts_of_a_program():
    for sample in ("", "Measured contents: lib (3 GB)."):
        assert "never suggest clearing some of them" in _prompt(sample)


def test_a_cache_that_comes_back_by_itself_is_not_one_to_keep():
    """Asked about five real caches, a model said "keep" of three because they
    save time, and Podbye would have reported a disagreement over each."""
    from app.services.ai_answer import ADVICE_RULE
    assert "[KEEP] if deleting it would lose something for good" in ADVICE_RULE
    assert "[REMOVE] if programs make or download it again" in ADVICE_RULE


@pytest.mark.parametrize("sample", ["", "Measured contents: lib (3 GB)."])
def test_no_answer_may_judge_use_from_a_date(sample):
    prompt = _prompt(sample)
    assert "Never judge use by dates" in prompt
    assert "newest file" not in prompt and "abandoned" not in prompt


def test_the_sample_goes_down_to_where_folders_branch(tmp_path):
    root = tmp_path / "gstreamer" / "1.0" / "msvc_x86_64"
    for name, size in (("lib/gstreamer-1.0", 9000), ("lib/gio", 500), ("bin", 900)):
        (root / name).mkdir(parents=True)
        (root / name / "a.dll").write_bytes(b"x" * size)
    said = sample_folder(str(tmp_path / "gstreamer"))
    assert "everything is inside 1.0" in said
    assert "largest subfolders: lib" in said and "bin" in said
    assert "inside lib: gstreamer-1.0" in said
    assert "changed" not in said


# ── kept with the answer it came with ─────────────────────────────

def test_the_advice_travels_with_its_answer():
    item = SmartEntity(path="C:/x", name="x", entity_type="cache_folder",
                       ai_explanation="Quick.", ai_status="ready", ai_advice="remove")
    twin = stand_in(item)
    twin.ai_status, twin.ai_explanation, twin.ai_advice = "ready", "Detailed.", "uninstall"
    land(twin)
    shown = answers_of(item.to_dict())
    assert (shown[QUICK]["advice"], shown[DETAILED]["advice"]) == ("remove", "uninstall")
    assert advice_of(item.to_dict()) == "uninstall", "the more careful one counts"


def test_an_older_answer_gives_no_advice():
    item = SmartEntity(path="C:/x", name="x", entity_type="cache_folder",
                       ai_explanation="Old text. Safe to remove.", ai_status="ready")
    assert advice_of(item.to_dict()) == ""


def test_the_advice_is_saved_and_restored():
    from app.state.scan_state import _entity_from_dict
    item = SmartEntity(path="C:/x", name="x", entity_type="cache_folder",
                       ai_explanation="Quick.", ai_status="ready", ai_advice="keep")
    assert _entity_from_dict(item.to_dict()).ai_advice == "keep"
