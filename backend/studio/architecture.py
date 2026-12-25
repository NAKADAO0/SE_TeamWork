"""Derive the architecture input from approved artifacts, without changing them."""

from .structured_rules import generate


def inherited_flows(state):
    """Only exact program-generated scenarios may be carried forward to testing."""
    book = state.get("project_rules") or {}
    doc = book.get("structured")
    if not doc or book.get("rule_source") != "auto" or not state.get("detailed_design"):
        return False
    # Compare against a fresh projection, never trust an uploaded name or prefix.
    return generate(state).model_dump() == doc


def baseline(state):
    design = state.get("detailed_design") or {}
    spec = state["spec"]
    return {
        "stack": design.get("target_stack", {}),
        "modules": {m["id"]: m.get("requirement_ids", []) for m in spec.get("modules", [])},
        "owners": {f["path"]: f.get("owner_module") for f in design.get("repo_layout", [])},
        "interfaces": [f"{c['method']} {c['path']}" for c in design.get("api_contracts", [])],
        "entities": [e["name"] for e in design.get("entities", [])],
    }
