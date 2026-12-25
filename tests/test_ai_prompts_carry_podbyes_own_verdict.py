"""The AI is told what Podbye already decided — as context, not as proof.

Podbye shows a rating (Safe / Optional / Review / Protected) and the reason
for it beside every explanation, and knows how long ago the contents last
changed. build_prompt() and build_entity_prompt() accepted the rating and
dropped it; the dates never left ai_explainer. A small model could then call
an item "safe to remove" right beside a badge that says Review.

Pinned here: the rating, its reason and the age reach every prompt that has
them; a folder's own modification time does not (it says nothing about the
files inside); Protected is spelled out as "do not recommend removing it";
and the prompt says a rating or an age is context, not proof.
"""
import time

from app.services.prompt_builder import build_entity_prompt, build_prompt

DAY = 86400
NOW = time.time()


def _file(**kw):
    base = dict(path="C:/Users/x/Downloads/setup_old.exe", name="setup_old.exe",
                is_dir=False, size="80 MB", size_bytes=80_000_000,
                category="Installers", risk="Optional", source_rule="installer",
                risk_reason="Installer file — usually removable once installed",
                modified=NOW - 900 * DAY, accessed=0.0)
    base.update(kw)
    return build_prompt(**base)


def _entity(**kw):
    base = dict(path="C:/Projects/app/node_modules", name="node_modules",
                entity_type="node_modules", entity_type_label="npm Packages",
                size="1.2 GB", size_bytes=1_200_000_000, file_count=9000,
                folder_count=800, category="Developer", risk="Safe",
                risk_reason="Known directory: node_modules",
                modified=NOW - 1200 * DAY, children_sample=["react", "lodash"])
    base.update(kw)
    return build_entity_prompt(**base)


# ── the rating and why ───────────────────────────────────────────

def test_a_file_prompt_carries_the_rating_and_its_reason():
    for length in ("standard", "detailed"):
        p = _file(length=length)
        assert "Podbye rating: Optional" in p
        assert "Installer file — usually removable once installed" in p


def test_without_a_reason_the_rule_name_stands_in():
    p = _file(risk_reason="")
    assert "Podbye rating: Optional (installer)" in p


def test_an_entity_prompt_carries_the_rating_and_its_reason():
    for length in ("standard", "detailed"):
        p = _entity(length=length)
        assert "Podbye rating: Safe (Known directory: node_modules)" in p


def test_compact_prompts_keep_the_rating_but_not_the_reason():
    """Compact stays compact: one word of rating, no sentence of reason."""
    p = _file(length="compact")
    assert "Podbye rating: Optional" in p
    assert "usually removable" not in p
    e = _entity(length="compact")
    assert "Podbye rating: Safe" in e
    assert "Known directory" not in e


def test_the_compact_entity_prompt_already_named_its_type():
    """Qwen's F4 said it did not; it did, and still does."""
    assert "Type: npm Packages" in _entity(length="compact")


def test_protected_is_spelled_out_as_do_not_remove():
    p = _entity(risk="Protected", risk_reason="Inside the Windows folder")
    assert "do not recommend removing it" in p


def test_a_long_reason_is_cut_not_the_prompt():
    p = _file(risk_reason="word " * 200)
    line = next(l for l in p.splitlines() if l.startswith("Podbye rating"))
    assert len(line) < 260


# ── how old ───────────────────────────────────────────────────────

def test_a_file_prompt_says_how_long_ago_it_changed():
    p = _file()
    assert "Last modified:" in p
    assert "about 2 years ago" in p


def test_an_entity_prompt_says_when_anything_inside_last_changed():
    p = _entity()
    assert "Newest change inside:" in p
    assert "about 3 years ago" in p


def test_a_folder_finding_gets_no_date():
    """A folder's own mtime changes only when entries are added or removed
    directly in it — it is no measure of how stale its contents are."""
    p = _file(is_dir=True, path="C:/Users/x/Stuff", name="Stuff")
    assert "Last modified" not in p


def test_an_unknown_time_is_left_out_not_sent_as_1970():
    assert "1970" not in _file(modified=0.0)
    assert "Last modified" not in _file(modified=0.0)
    assert "Newest change" not in _entity(modified=0.0)


def test_access_times_are_not_sent():
    """Windows does not keep last-access times reliably."""
    p = _file(accessed=NOW - 5 * DAY)
    assert "access" not in p.lower()


# ── context, not proof ────────────────────────────────────────────

def test_ratings_and_dates_are_framed_as_context_not_proof():
    for p in (_file(), _file(length="detailed"), _entity(), _entity(length="detailed")):
        low = p.lower()
        assert "context, not proof" in low
        assert "rated safe or untouched for years can still matter" in low


def test_compact_prompts_keep_the_rule_against_deleting_for_age():
    """Compact prompts have no room for the context sentence; the rule they
    already carried covers age."""
    for p in (_file(length="compact"), _entity(length="compact")):
        assert "never recommend deletion solely because a file is small, old" in p.lower()


def test_compact_protected_still_says_do_not_remove():
    assert "do not recommend removing it" in _file(length="compact", risk="Protected")


def test_compact_prompts_stay_under_budget_with_the_new_facts():
    assert len(_file(length="compact")) < 1200
    folder = _file(length="compact", is_dir=True, path="C:/Users/x/.codeium",
                   name=".codeium", size="120 MB", size_bytes=120_000_000)
    assert len(folder) < 1200


# ── end to end: the explainer sends them ─────────────────────────

class _Store:
    def __init__(self, **kw):
        self._d = {"ai_model": "llama", "ai_endpoint": "http://x",
                   "ai_tone": "neutral", "ai_length": "standard",
                   "ai_explanation_language": "English", "ai_timeout": 5}
        self._d.update(kw)

    def get(self, key, default=None):
        return self._d.get(key, default)


def _captured_prompt(monkeypatch, item, explain):
    from app.services import ai_explainer as ax
    seen = {}

    def _generate(**kw):
        seen["prompt"] = kw["prompt"]
        return True, "An answer."

    monkeypatch.setattr(ax, "generate", _generate)
    for name in ("_save_cached", "_load_cached", "_save_entity_cached",
                 "_load_entity_cached"):
        monkeypatch.setattr(ax, name, lambda *a, **k: None)
    explainer = ax.AIExplainer(_Store())
    explainer._running = True       # run here, not on the dispatcher thread
    explainer.explain_item(item)
    getattr(explainer, explain)(item)
    return seen["prompt"]


def test_the_explainer_sends_a_files_rating_reason_and_age(monkeypatch):
    from app.models.finding import Finding
    f = Finding(path="C:/Users/x/Downloads/old.zip", name="old.zip", is_dir=False,
                size_bytes=5_000_000, extension=".zip", modified=NOW - 1000 * DAY,
                accessed=0.0, parent="C:/Users/x/Downloads")
    prompt = _captured_prompt(monkeypatch, f, "_explain")
    assert f"Podbye rating: {f.risk} ({f.risk_reason})" in prompt
    assert "about 2 years ago" in prompt


def test_the_explainer_sends_an_entitys_rating_reason_and_age(monkeypatch):
    from app.models.smart_entity import SmartEntity
    e = SmartEntity(path="C:/Projects/app/node_modules", name="node_modules",
                    entity_type="node_modules", size_bytes=10 ** 9, file_count=9000,
                    folder_count=800, risk="Safe", risk_reason="Known directory: node_modules",
                    modified=NOW - 1200 * DAY)
    prompt = _captured_prompt(monkeypatch, e, "_explain_entity")
    assert "Podbye rating: Safe (Known directory: node_modules)" in prompt
    assert "Newest change inside:" in prompt


def test_a_file_with_no_readable_time_still_gets_a_prompt(monkeypatch):
    """datetime.fromtimestamp() used to run on it in the explainer."""
    from app.models.finding import Finding
    f = Finding(path="C:/x/y.bin", name="y.bin", is_dir=False, size_bytes=1,
                extension=".bin", modified=-1.0, accessed=-1.0, parent="C:/x")
    assert _captured_prompt(monkeypatch, f, "_explain")
