"""ScenarioInput contract: schema export, valid samples, invalid samples and references."""
from __future__ import annotations

import copy
import json
import unittest
from pathlib import Path

from backend.app.contracts import (
    CONTRACT_MODELS,
    SCENARIO_SCHEMA_VERSION,
    ScenarioInput,
    check_schemas,
    content_digest,
    from_dict,
    to_jsonable,
)
from backend.app.contracts.scenario import CodingStandards
from backend.app.validation import validate_scenario_input

REPO_ROOT = Path(__file__).resolve().parents[2]
SCENARIOS = REPO_ROOT / "examples" / "scenarios"
VALID = ("campus-secondhand.json", "erp-desktop.json")
INVALID = ("missing-coding-standards.json", "unknown-business-rule.json")


def _load(name: str) -> dict:
    path = SCENARIOS / name
    if not path.exists():
        path = SCENARIOS / "invalid" / name
    return json.loads(path.read_text(encoding="utf-8"))


class ScenarioContractTests(unittest.TestCase):
    def test_schema_is_exported_and_current(self) -> None:
        self.assertIn("scenario_input", CONTRACT_MODELS)
        self.assertEqual(CONTRACT_MODELS["scenario_input"], ScenarioInput)
        self.assertEqual(check_schemas(), [])
        self.assertTrue((REPO_ROOT / "backend/app/contracts/schema/scenario_input.schema.json").exists())

    def test_valid_samples_pass_and_round_trip(self) -> None:
        for name in VALID:
            with self.subTest(sample=name):
                data = _load(name)
                self.assertEqual(validate_scenario_input(data), [])
                self.assertEqual(data["schema_version"], SCENARIO_SCHEMA_VERSION)
                model = from_dict(ScenarioInput, data)
                self.assertIsInstance(model, ScenarioInput)
                self.assertIsInstance(model.coding_standards, CodingStandards)
                self.assertGreaterEqual(len(model.requirements), 1)
                self.assertGreaterEqual(len(model.business_rules), 1)
                self.assertEqual(to_jsonable(model), data)
                self.assertEqual(content_digest(to_jsonable(model)), content_digest(data))

    def test_invalid_samples_are_rejected(self) -> None:
        expected = {
            "missing-coding-standards.json": "FIELD_REQUIRED",
            "unknown-business-rule.json": "SCENARIO_REQUIREMENT_RULE_UNKNOWN",
        }
        for name, code in expected.items():
            with self.subTest(sample=name):
                issues = validate_scenario_input(_load(name))
                self.assertTrue(issues)
                self.assertIn(code, {issue.code for issue in issues})

    def test_duplicate_ids_and_unknown_references(self) -> None:
        data = _load("campus-secondhand.json")

        duplicate = copy.deepcopy(data)
        duplicate["requirements"].append(copy.deepcopy(duplicate["requirements"][0]))
        codes = {issue.code for issue in validate_scenario_input(duplicate)}
        self.assertIn("SCENARIO_REQUIREMENT_ID_DUPLICATE", codes)

        unknown_ref = copy.deepcopy(data)
        unknown_ref["business_rules"][0]["requirement_ids"] = ["R-NOPE"]
        issues = validate_scenario_input(unknown_ref)
        self.assertIn("SCENARIO_RULE_REQUIREMENT_UNKNOWN", {issue.code for issue in issues})
        self.assertTrue(any("R-NOPE" in issue.related_ids for issue in issues))

        duplicate_rule = copy.deepcopy(data)
        duplicate_rule["business_rules"].append(copy.deepcopy(duplicate_rule["business_rules"][0]))
        codes = {issue.code for issue in validate_scenario_input(duplicate_rule)}
        self.assertIn("SCENARIO_BUSINESS_RULE_ID_DUPLICATE", codes)

        duplicate_standard = copy.deepcopy(data)
        duplicate_standard["coding_standards"]["rules"].append(
            copy.deepcopy(duplicate_standard["coding_standards"]["rules"][0])
        )
        codes = {issue.code for issue in validate_scenario_input(duplicate_standard)}
        self.assertIn("SCENARIO_STANDARD_RULE_ID_DUPLICATE", codes)

    def test_unknown_fields_are_rejected(self) -> None:
        data = _load("campus-secondhand.json")
        data["background"]["unknown_field"] = "not allowed"
        issues = validate_scenario_input(data)
        self.assertTrue(issues)
        self.assertIn("FIELD_UNKNOWN", {issue.code for issue in issues})

    def test_structural_issues_use_scenario_object_id(self) -> None:
        data = _load("campus-secondhand.json")
        del data["target_stack"]["language"]
        issues = validate_scenario_input(data)
        self.assertTrue(issues)
        self.assertTrue(all(issue.object_id == data["scenario_id"] for issue in issues))
        self.assertTrue(any(issue.field_path.endswith("target_stack.language") for issue in issues))


if __name__ == "__main__":
    unittest.main()
