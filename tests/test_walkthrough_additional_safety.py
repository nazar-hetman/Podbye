"""Narrow safety observations from the native beta.6 walkthrough."""
import pytest


def test_completed_scan_footer_and_warning_identify_duplicate_comparison():
    from types import SimpleNamespace
    from app.main import PodbyeWindow
    fake = SimpleNamespace(_ai_explainer=None, _model_download=None,
        _screens={"Analyze": SimpleNamespace(busy_reason=lambda: "duplicates are being compared")},
        _scan_state=SimpleNamespace(is_analysis_active=False, is_running=False,
                                    current_phase="complete", total_count=2, entity_count=1),
        findChildren=lambda *_: [])
    assert PodbyeWindow._shell_status_text(fake) == "Duplicate comparison"
    assert PodbyeWindow._activity_label(fake) == "Duplicate comparison"


def test_ssh_credentials_are_protected_in_both_classifiers_and_executor():
    from app.models.finding import _is_protected_path as raw
    from app.models.finding import assign_risk
    from app.services.entity_detector import _is_protected_path as grouped
    from app.services.cleanup_engine import _is_protected_for_delete as executor
    for path in ("T:/Users/fixture/.ssh/config", "T:/Users/fixture/.ssh/id_ed25519"):
        assert raw(path.lower())
        assert grouped(path.lower())
        assert executor(path)
        assert assign_risk("Archives", path, 64)[0] == "Protected"


def test_whole_folder_cannot_bypass_nested_ssh_protection(tmp_path):
    from app.services.cleanup_engine import _is_protected_for_delete
    credentials = tmp_path / "profile" / ".ssh"
    credentials.mkdir(parents=True)
    (credentials / "config").write_text("fixture only")
    assert _is_protected_for_delete(str(credentials.parent))


@pytest.mark.parametrize("risk,system", [("Safe", False), ("Optional", False), ("Review", True)])
def test_disabled_startup_recommendation_describes_current_state(risk, system):
    from app.models.startup_entry import StartupEntry
    from app.screens.startups import _bottom_line
    entry = StartupEntry(name="fixture", command="fixture.exe", path="T:/fixture.exe",
        publisher="Fixture", source="run_hkcu", source_label="Registry (User)",
        enabled=False, risk=risk, risk_reason="fixture", impact="High", system_managed=system)
    entry.path = ""        # no launch target to look for in this fixture
    said = _bottom_line(entry)
    assert "is off" in said or "already off" in said
    assert "turn this off" not in said and "leave this on" not in said.lower()


@pytest.mark.parametrize("length", ["compact", "standard", "detailed"])
def test_file_and_group_prompts_do_not_treat_small_size_as_disposable(length):
    from app.services.prompt_builder import build_prompt, build_entity_prompt
    common = dict(path="T:/Documents/data.csv", name="data.csv", size="64 B",
                  category="Documents", risk="Review", length=length)
    prompts = [build_prompt(**common, is_dir=False, source_rule="extension", modified="", accessed=""),
               build_entity_prompt(**common, entity_type="document_folder", entity_type_label="Documents",
                                   file_count=1, folder_count=0, children_sample=["data.csv"])]
    for prompt in prompts:
        assert "Never recommend deletion solely because" in prompt
        assert "personal documents" in prompt
