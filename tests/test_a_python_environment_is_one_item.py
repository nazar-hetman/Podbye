"""What is in a Python environment is a part of it.

Real: 2,283 __pycache__ folders in copies of one environment were rows of their
own, Safe to remove, and their site-packages (10.4 GB in one of them) came back
as a folder nobody knows. Nothing here deletes.
"""
import pytest

from app.models import finding_case as fc
from app.models.detail_actions import generated_parts
from app.models.python_env import is_part
from app.models.smart_entity import SmartEntity
from app.services import entity_detector as ed
from app.services.entity_detector import name_saved_env_parts
from tests.test_vs_code_data_is_one_item import HOME, MB, _found


def _env(root, *, marker, python=True):
    files = {f"{root}/Lib/site-packages/torch/lib/torch.dll": 90 * MB,
             f"{root}/Lib/site-packages/plotly/graph_objs/__pycache__/a.pyc": 9 * MB,
             f"{root}/Lib/site-packages/osgeo/data/proj/proj.db": 8 * MB,
             f"{root}/Lib/encodings/__pycache__/b.pyc": 2 * MB,
             f"{root}/Scripts/pip.exe": 100_000}
    if python:
        files[f"{root}/python.exe"] = 100_000
    if marker:
        files[f"{root}/{marker}"] = 500
    return files


@pytest.mark.parametrize("root, marker, python, name", [
    ("D:/work/.conda-env", "conda-meta/history", True, "Python environment – work"),
    ("D:/work/venv", "pyvenv.cfg", False, "Python environment – work"),
    ("D:/work/build-env-312", "pyvenv.cfg", False, "Python environment – build-env-312"),
    ("D:/work/runtime-py312", "", True, "Python environment – runtime-py312"),
])
def test_it_is_one_item_with_everything_in_it(root, marker, python, name):
    files = _env(root, marker=marker, python=python)
    found = _found({**files, "D:/work/plan.md": 5 * MB}, "D:/")
    assert [p for p in found if p.startswith(root)] == [root]
    row = found[root]
    assert (row.name, row.entity_type, row.category, row.risk) == (
        name, "venv", "Dev Artifacts", "Review")
    assert row.size_bytes == sum(files.values()) and row.file_count == len(files)
    assert fc.can_tick(row.to_dict(), False), "the environment itself may go, after a look"


def test_an_environment_that_can_be_rebuilt_is_still_safe():
    found = _found({**_env("D:/work/.venv", marker="pyvenv.cfg", python=False),
                    "D:/work/requirements.txt": 100, "D:/work/app.py": 5 * MB}, "D:/")
    assert (found["D:/work/.venv"].entity_type, found["D:/work/.venv"].risk) == ("venv", "Safe")


def test_environments_in_an_environment_are_part_of_it():
    found = _found({**_env("D:/conda", marker="conda-meta/history"),
                    **_env("D:/conda/envs/one", marker="conda-meta/history")}, "D:/")
    assert [p for p in found if p.startswith("D:/conda")] == ["D:/conda"]


def test_unpacked_conda_packages_are_one_item():
    store = "D:/work/.conda-pkgs"
    files = {f"{store}/urls.txt": 900}
    for name in ("numpy-2.4-py312", "cgal-5.6-py312"):
        files[f"{store}/{name}/Lib/site-packages/x/x.pyd"] = 20 * MB
        files[f"{store}/{name}/info/index.json"] = 300
    found = _found(files, "D:/")
    assert list(found) == [store]
    assert (found[store].name, found[store].risk) == ("Conda packages – work", "Review")


def test_the_environment_of_an_application_stays_with_the_application():
    app = f"{HOME}/AppData/Local/Programs/Acme"
    files = {f"{app}/Acme.exe": 30 * MB, **_env(f"{app}/.conda-env", marker="")}
    found = _found(files)
    assert sum(e.size_bytes for e in found.values()) == sum(files.values()), "nothing is lost"
    assert not [p for p in found if is_part(p)]
    assert app in found and found[app].entity_type == "application"


def test_the_parts_of_an_installed_python_go_with_it():
    """Real: Lib/venv of Python 3.11 was a folder nobody knows."""
    root = f"{HOME}/AppData/Local/Programs/Python"
    files = {**_env(f"{root}/Python311", marker=""), **_env(f"{root}/Python38", marker=""),
             f"{root}/Python311/Lib/venv/scripts/nt/python.exe": 2 * MB}
    found = _found(files)
    assert not [p for p in found if p.startswith(root + "/")]
    assert found[root].entity_type == "application"
    assert found[root].size_bytes == sum(files.values())


@pytest.mark.parametrize("root", ["C:/Python312", "C:/Users/demo/miniconda3"])
def test_python_and_conda_themselves_are_not_environments(root):
    found = _found(_env(root, marker="conda-meta/history" if "conda" in root else ""))
    assert not [e for e in found.values() if e.name.startswith("Python environment")]


# ── never on its own ──────────────────────────────────────────────

@pytest.mark.parametrize("path, part", [
    ("E:/Forge/.conda-env/Lib/site-packages", True),
    ("E:\\Forge\\.conda-env\\Lib\\site-packages\\plotly\\__pycache__", True),
    ("/usr/lib/python3/dist-packages/apt", True),
    ("E:/Forge/.conda-env/Lib/__pycache__", True), ("E:/Forge/.conda-env/Lib", True),
    ("D:\\work\\venv\\Scripts", True), ("C:/Users/demo/miniconda3/envs/one/DLLs", True),
    ("E:/Forge/lib/__pycache__", False), ("E:/envs/one/lib", False),
    ("E:/Forge/.conda-env", False), ("E:/work/site-packages-notes", False), ("", False)])
def test_what_counts_as_a_part(path, part):
    assert is_part(path) is part


def _row(path, kind="cache_folder", risk="Safe"):
    return SmartEntity(path=path, name=path.rpartition("/")[2], entity_type=kind, risk=risk,
                       size_bytes=9 * MB, file_count=3, confidence_score=.95)


def test_a_part_listed_by_an_older_scan_is_not_offered():
    part = _row("D:/work/.venv/Lib/site-packages/plotly/__pycache__").to_dict()
    same_elsewhere = _row("D:/work/app/__pycache__").to_dict()
    assert not fc.can_tick(part, False) and fc.can_tick(same_elsewhere, False)
    assert "Part of a Python environment" in fc.describe(part)[0]
    project = {"path": "D:/work", "entity_type": "dev_project"}
    assert generated_parts(project, [part, same_elsewhere]) == [same_elsewhere]


def test_an_older_scan_no_longer_calls_it_unknown():
    packages = _row("E:/Forge/.conda-env/Lib/site-packages", "unknown_folder", "Review")
    env = _row("D:/build/env", "unknown_folder", "Review")
    env.risk_reason = ed.Reason(ed._VENV_NOT_REBUILDABLE)
    other = _row("E:/Forge/stuff", "unknown_folder", "Review")
    assert name_saved_env_parts([packages, env, other]) == 2
    assert [e.category for e in (packages, env, other)] == [
        "Dev Artifacts", "Dev Artifacts", "Unknown"]
    assert not fc.can_tick(packages.to_dict(), False)
