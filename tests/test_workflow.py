"""End-to-end for one story: design -> fill results -> report, with fake agents (no Claude, no network)."""
import csv
import unittest
from unittest import mock

from openpyxl import load_workbook

from tests.helpers import base_cfg, temp_dir
from qa_flow import orchestrator
from qa_flow.store import RunStore

STORY_TEXT = """# US-1234 Leave request with balance check
The employee submits a leave request with start and end dates. The system rejects the request
when the requested days are more than the remaining leave balance."""


def fake_write(self, role, task, step, previous=None, issues=None, validate=None, toolset=None):
    if role == "story_analysis":
        assert "US-1234" in task["story"]["text"]
        out = {"summary": "Leave balance check", "flow_steps": ["submit request", "manager approval"], "systems": ["Web portal", "DB"],
               "requirements": [
                   {"id": "R1", "text": "Employee submits a leave request", "acceptance_criteria": ["ac"],
                    "modules": ["Leave"], "systems": ["Web portal"],
                    "scenarios": [{"id": "S1", "title": "valid dates", "type": "positive", "priority": "high"},
                                  {"id": "S2", "title": "empty dates", "type": "negative", "priority": "high"}],
                    "risks": ["r"], "risk_impact": 5, "risk_likelihood": 4, "risk_reason": "core flow"},
                   {"id": "R2", "text": "Reject when days exceed the balance", "modules": ["Leave"],
                    "scenarios": [{"id": "S1", "title": "days equal balance", "type": "boundary", "priority": "high"}],
                    "risks": [], "risk_impact": 4, "risk_likelihood": 3, "risk_reason": "status logic"}],
               "regression_areas": [{"area": "Leave balance report", "reason": "same field"}],
               "questions": [{"requirement": "R2", "question": "Do weekends count as leave days?", "confirm_with": "BA"}],
               "exploratory_charters": ["Explore date ranges"], "test_data_needed": ["Employee with 10 days balance"]}
    elif role == "test_plan":
        ids = [r["id"] for r in task["requirements"]]
        assert "REG" in ids
        out = {"approach": "a", "systems_and_environments": ["Web portal", "DB"], "exit_criteria": ["no critical open"],
               "execution_order": ids, "requirement_plans": [{"id": i, "focus": "f"} for i in ids]}
    elif role == "test_cases":
        out = {"test_cases": [{"requirement": r["id"], "scenario": s["id"], "summary": f"{r['id']} {s['title']}",
                               "module": "Leave", "system": "Web portal", "preconditions": ["Employee role"],
                               "steps": ["Open leave form", "Enter dates", "Submit"], "test_data": "2026-12-01 to 2026-12-03",
                               "expected_result": "UI: saved\nDB: status accepted", "type": s["type"],
                               "priority": s["priority"]}
                              for r in task["requirements"] for s in r["scenarios"]]}
    elif role == "automation_scenarios":
        out = {"decisions": []}
        for c in task["test_cases"]:
            if "empty dates" in c["summary"]:
                out["decisions"].append({"test_id": c["id"], "automate": "no", "reason": "Needs a visual check"})
            else:
                out["decisions"].append({
                    "test_id": c["id"], "automate": "yes", "reason": "Stable regression flow", "layer": "api",
                    "priority": "high", "scenario": {
                        "name": f"Leave request {c['summary']}", "tags": ["Leave module", "regression"],
                        "steps": ["Given an employee with \"<balance>\" days of leave balance",
                                  "When the employee submits a leave request for \"<days>\" days",
                                  "Then the request is \"<result>\""],
                        "examples": {"headers": ["balance", "days", "result"], "rows": [["10", "10", "accepted"]]}}})
    elif role == "report_rows":
        out = {"rows": [{"id": r["id"], "actual_result": r.get("actual_result", ""),
                         "defect_title": "[Leave] Request accepted above balance" if r["status"] == "Fail" else "",
                         "severity": "critical" if r["status"] == "Fail" else "", "recommendation": ""}
                        for r in task["rows"]]}
    elif role == "uat_summary":
        assert task["open_questions"] and task["open_bugs"]
        out = {"what_changed": ["Leave balance check"], "how_tested": ["Positive, negative, boundary"], "results": "r",
               "exit_criteria": [{"criterion": "no critical open", "met": "No", "note": "1 critical"}],
               "recommendation": "Not ready for sign-off until BUG-1 is fixed.", "risks": []}
    if validate:
        validate(out)
    return out


class WorkflowTest(unittest.TestCase):
    def test_design_and_report(self):
        cfg = base_cfg(temp_dir())
        stories_dir_ = temp_dir()
        (stories_dir_ / "US-1234.md").write_text(STORY_TEXT, encoding="utf-8")
        cfg["inputs"]["stories_dir"] = str(stories_dir_)
        store = RunStore.create(cfg["flow"]["runs_dir"], "US-1234")
        self.assertTrue(store.dir.name.endswith("-US-1234"))
        with mock.patch.object(orchestrator.Agents, "write", fake_write), \
                mock.patch.object(orchestrator.Agents, "review", lambda *a, **k: {"issues": []}), \
                mock.patch.object(orchestrator, "LLM", lambda cfg, store: None):
            flow = orchestrator.Orchestrator(cfg, store)
            flow.design("US-1234")

            for name in ("story_analysis.md", "test_plan.md", "test_cases.xlsx", "requirement_gaps.csv", "results.csv"):
                self.assertTrue((store.dir / name).exists(), name)
            analysis = (store.dir / "story_analysis.md").read_text()
            self.assertIn("high (20 = 5x4)", analysis)
            self.assertIn("Do weekends count as leave days?", analysis)
            wb = load_workbook(store.dir / "test_cases.xlsx")
            self.assertEqual(wb.sheetnames, ["Test Cases", "Traceability", "Gaps for BA-Dev", "Exploratory Charters",
                                             "Automation"])
            auto = wb["Automation"]
            self.assertEqual([c.value for c in auto[1]][:4], ["Test ID", "Summary", "Automate", "Layer"])
            self.assertEqual(auto.max_row - 1, 4)
            self.assertEqual(sorted(auto.cell(r, 3).value for r in range(2, 6)), ["no", "yes", "yes", "yes"])
            feature = (store.dir / "automation_scenarios.feature").read_text()
            self.assertIn("Feature: US-1234 Leave request with balance check\n", feature)
            self.assertIn("@US-1234-TC-001 @api @high @Leave_module @regression", feature)
            self.assertIn("Scenario Outline: Leave request R1 valid dates", feature)
            self.assertIn("| balance | days | result |", feature)
            self.assertIn("# Kept manual:", feature)
            self.assertIn("Needs a visual check", feature)
            self.assertEqual(feature.count("Scenario Outline:"), 3)
            ws = wb["Test Cases"]
            self.assertEqual(ws["A2"].value, "US-1234-TC-001")
            self.assertEqual(ws.max_row - 1, 4)  # 3 requirement scenarios + 1 regression area
            self.assertEqual(ws["F2"].value, "1. Open leave form\n2. Enter dates\n3. Submit")

            # fill in the results like a tester would
            path = store.dir / "results.csv"
            with path.open(encoding="utf-8-sig") as f:
                rows = list(csv.DictReader(f))
            rows[0].update(status="Fail", actual_result="12 days accepted with 10 days balance", bug_id="BUG-1", root_cause="code",
                           evidence="TC001.png", reference_numbers="REQ-2026-55", build="1.4.2")
            for r in rows[1:]:
                r.update(status="Pass", evidence=f"{r['id']}.png", build="1.4.2")
            with path.open("w", newline="", encoding="utf-8-sig") as f:
                writer = csv.DictWriter(f, fieldnames=rows[0].keys())
                writer.writeheader()
                writer.writerows(rows)
            flow.report()

        pot = load_workbook(store.dir / "pot.xlsx")["POT US-1234"]
        self.assertEqual([c.value for c in pot[1]][4:8],
                         ["Result", "Actual Result", "Screenshot Reference", "Reference / Message Numbers"])
        self.assertEqual(pot["E2"].value, "Fail")
        self.assertEqual(pot["H2"].value, "REQ-2026-55")
        bugs = (store.dir / "bug_reports.md").read_text()
        self.assertIn("**Title:** [Leave] Request accepted above balance", bugs)
        self.assertIn("QA environment - build 1.4.2", bugs)
        self.assertIn("TC001.png; reference numbers: REQ-2026-55", bugs)
        self.assertIn("5 Whys", bugs)  # critical defect
        uat = (store.dir / "uat_summary.md").read_text()
        self.assertIn("Not ready for sign-off", uat)
        self.assertIn("Do weekends count as leave days?", uat)
        quality = (store.dir / "quality.md").read_text()
        self.assertIn("Pareto - failed cases by module", quality)
        data = store.load("report_data")
        self.assertEqual(data["story"], "US-1234")
        self.assertEqual(data["matrix"][0]["coverage"], "Failed")
        self.assertEqual(RunStore.open(cfg["flow"]["runs_dir"], story_id="US-1234").dir, store.dir)


if __name__ == "__main__":
    unittest.main()
