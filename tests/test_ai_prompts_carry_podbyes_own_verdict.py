"""The AI is told Podbye's rating, as context and not as proof.

Podbye shows a rating (Safe / Optional / Review / Protected) and the reason for
it beside every answer. build_prompt() and build_entity_prompt() accepted the
rating and dropped it, so a small model could call an item "safe to remove"
beside a badge that says Review.

No dates are sent: models read them as proof of use.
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
                modified="2024-01-01")
    base.update(kw)
    return build_prompt(**base)


def _entity(**kw):
    base = dict(path="C:/Projects/app/node_modules", name="node_modules",
                entity_type="node_modules", entity_type_label="npm Packages",
                size="1.2 GB", size_bytes=1_200_000_000, file_count=9000,
                folder_count=800, category="Developer", risk="Safe",
                risk_reason="Known directory: node_modules",
                children_sample=["react", "lodash"])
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
    assert "Type: npm Packages" in _entity(length="compact")


def test_protected_is_spelled_out_as_do_not_remove():
    p = _entity(risk="Protected", risk_reason="Inside the Windows folder")
    assert "do not recommend removing it" in p


def test_a_long_reason_is_cut_not_the_prompt():
    p = _file(risk_reason="word " * 200)
    line = next(l for l in p.splitlines() if l.startswith("Podbye rating"))
    assert len(line) < 260


# ── context, not proof ────────────────────────────────────────────

def test_the_rating_is_framed_as_context_not_proof():
    for p in (_file(), _file(length="detailed"), _entity(), _entity(length="detailed"),
              _entity(contents_sample="Measured contents: lib (3 GB).")):
        assert "context, not proof" in p and "rated Safe can still matter" in p


def test_no_prompt_carries_a_date_or_an_age():
    for p in (_file(), _entity(risk_reason="Cache folder · 3y 2m old")):
        assert "ago" not in p.split("\n\n")[1] and " old" not in p.split("\n\n")[1]
        assert time.strftime("%Y-") not in p
    assert "(Cache folder)" in _entity(risk_reason="Cache folder · 3y 2m old")


def test_an_item_without_a_rating_gets_no_rating_line():
    assert "Podbye rating" not in _entity(risk="") + _entity(risk="", length="compact")


def test_compact_prompts_keep_the_rule_against_deleting_for_age():
    """Compact prompts have no room for the context sentence."""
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


def test_the_explainer_sends_a_files_rating_and_reason(monkeypatch):
    from app.models.finding import Finding
    f = Finding(path="C:/Users/x/Downloads/old.zip", name="old.zip", is_dir=False,
                size_bytes=5_000_000, extension=".zip", modified=NOW - 1000 * DAY,
                accessed=0.0, parent="C:/Users/x/Downloads")
    prompt = _captured_prompt(monkeypatch, f, "_explain")
    assert f"Podbye rating: {f.risk} ({f.risk_reason})" in prompt


def test_the_explainer_sends_an_entitys_rating_and_reason(monkeypatch):
    from app.models.smart_entity import SmartEntity
    e = SmartEntity(path="C:/Projects/app/node_modules", name="node_modules",
                    entity_type="node_modules", size_bytes=10 ** 9, file_count=9000,
                    folder_count=800, risk="Safe", risk_reason="Known directory: node_modules",
                    modified=NOW - 1200 * DAY)
    prompt = _captured_prompt(monkeypatch, e, "_explain_entity")
    assert "Podbye rating: Safe (Known directory: node_modules)" in prompt


def test_a_file_with_no_readable_time_still_gets_a_prompt(monkeypatch):
    """datetime.fromtimestamp() used to run on it in the explainer."""
    from app.models.finding import Finding
    f = Finding(path="C:/x/y.bin", name="y.bin", is_dir=False, size_bytes=1,
                extension=".bin", modified=-1.0, accessed=-1.0, parent="C:/x")
    assert _captured_prompt(monkeypatch, f, "_explain")
