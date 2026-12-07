import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from backend.app.planner.workstreams import validate_traceability, validate_workstreams
from backend.studio.models import DetailedDesign


FIXTURES_DIR = Path(__file__).resolve().parents[2] / "docs" / "contracts" / "fixtures"


@pytest.mark.parametrize(
    "filename",
    [
        "xiaohongshu-mvp-blueprint.fixture.json",
        "todo-kanban-blueprint.fixture.json",
    ],
)
def test_fixture_detailed_design_schema_valid(filename: str):
    data = json.loads((FIXTURES_DIR / filename).read_text(encoding="utf-8"))
    model = DetailedDesign.model_validate(data["detailed_design"])
    assert model.target_stack.backend == "fastapi"
    assert len(model.repo_layout) >= 1
    assert len(model.api_contracts) >= 1
    assert len(model.db_ddl) >= 1
    assert len(model.smoke_scenarios) >= 3


def test_detailed_design_rejects_missing_smoke_scenarios():
    data = json.loads((FIXTURES_DIR / "todo-kanban-blueprint.fixture.json").read_text(encoding="utf-8"))
    dd = data["detailed_design"]
    dd["smoke_scenarios"] = dd["smoke_scenarios"][:2]
    with pytest.raises(ValidationError):
        DetailedDesign.model_validate(dd)


def test_workstreams_rejects_same_layer_file_conflict():
    tasks = [
        {"id": "T1", "target_files": ["app/a.py"]},
        {"id": "T2", "target_files": ["app/a.py"]},
        {"id": "T3", "target_files": ["app/b.py"]},
        {"id": "T4", "target_files": ["tests/test_a.py"]},
    ]
    raw = [
        {"id": "WP1", "title": "基座", "summary": "基座", "task_ids": ["T3"], "layer": 0},
        {"id": "WP2", "title": "模块A", "summary": "模块A", "task_ids": ["T1"], "layer": 1},
        {"id": "WP3", "title": "模块B", "summary": "模块B", "task_ids": ["T2"], "layer": 1},
        {"id": "WP4", "title": "测试", "summary": "测试", "task_ids": ["T4"], "layer": 2},
    ]
    with pytest.raises(ValueError, match="target_files 冲突"):
        validate_workstreams(raw, tasks)


def test_workstreams_passes_disjoint_layers():
    data = json.loads((FIXTURES_DIR / "todo-kanban-blueprint.fixture.json").read_text(encoding="utf-8"))
    allowed = {item["path"] for item in data["detailed_design"]["repo_layout"]}
    groups = validate_workstreams(data["plan"]["workstreams"], data["plan"]["tasks"], allowed_files=allowed)
    assert len(groups) == 4


def test_traceability_passes_on_xiaohongshu_fixture():
    data = json.loads((FIXTURES_DIR / "xiaohongshu-mvp-blueprint.fixture.json").read_text(encoding="utf-8"))
    validate_traceability(data["plan"]["tasks"], data["spec"])


def test_traceability_rejects_dangling_requirement_id():
    spec = {"requirements": [{"id": "REQ-1"}], "modules": [], "design_items": []}
    tasks = [{"id": "T1", "requirement_ids": ["REQ-999"], "module_ids": [], "design_refs": []}]
    with pytest.raises(ValueError, match="requirement_id"):
        validate_traceability(tasks, spec)
