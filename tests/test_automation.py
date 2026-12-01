"""Automation scenario validator and Gherkin rendering."""
import unittest

from qa_flow.orchestrator import check_automation
from qa_flow.render import gherkin_scenario

YES = {"test_id": "TC-1", "automate": "yes", "reason": "r", "layer": "ui", "priority": "medium",
       "scenario": {"name": "Submit a valid form", "tags": ["smoke"],
                    "steps": ["Given a logged in employee", "When the employee submits the form",
                              "Then a success message is shown", "And the record is saved"]}}
NO = {"test_id": "TC-2", "automate": "no", "reason": "Visual check"}


class AutomationTest(unittest.TestCase):
    def test_valid_decisions_pass(self):
        check_automation(["TC-1", "TC-2"])({"decisions": [YES, NO]})

    def test_missing_case_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "TC-2"):
            check_automation(["TC-1", "TC-2"])({"decisions": [YES]})

    def test_scenario_needs_given_when_then(self):
        bad = {**YES, "scenario": {**YES["scenario"], "steps": ["Given a user", "Then it works"]}}
        with self.assertRaisesRegex(ValueError, "'When'"):
            check_automation(["TC-1"])({"decisions": [bad]})

    def test_step_must_start_with_keyword(self):
        bad = {**YES, "scenario": {**YES["scenario"], "steps": YES["scenario"]["steps"] + ["Click save"]}}
        with self.assertRaisesRegex(ValueError, "must start with"):
            check_automation(["TC-1"])({"decisions": [bad]})

    def test_layer_and_examples_are_checked(self):
        with self.assertRaisesRegex(ValueError, "layer"):
            check_automation(["TC-1"])({"decisions": [{**YES, "layer": "mobile"}]})
        bad = {**YES, "scenario": {**YES["scenario"], "examples": {"headers": ["a", "b"], "rows": [["1"]]}}}
        with self.assertRaisesRegex(ValueError, "examples"):
            check_automation(["TC-1"])({"decisions": [bad]})

    def test_gherkin_rendering(self):
        text = gherkin_scenario({"id": "TC-1"}, YES)
        self.assertEqual(text.splitlines(), [
            "  @TC-1 @ui @medium @smoke",
            "  Scenario: Submit a valid form",
            "    Given a logged in employee",
            "    When the employee submits the form",
            "    Then a success message is shown",
            "    And the record is saved",
        ])


if __name__ == "__main__":
    unittest.main()
