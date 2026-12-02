"""Project learning: the learner studies folders read only and writes knowledge/project_profile.md."""
import unittest
from pathlib import Path
from unittest import mock

from tests.helpers import base_cfg, temp_dir
from qa_flow.agents import Agents
from qa_flow.orchestrator import Orchestrator, WorkflowError, check_profile
from qa_flow.store import RunStore

APP = {"summary": "Online shop for customers and admins.",
       "users_and_roles": ["Customer: buys", "Admin: manages products"],
       "modules": [{"name": "Checkout", "purpose": "cart to paid order", "evidence": "src/checkout/",
                    "screens": ["Cart", "Payment"], "apis": ["POST /api/orders"], "data": ["orders.status"]}],
       "business_rules": ["Cart holds max 20 items (CartService.java)"], "integrations": [], "statuses": [],
       "automation": {}, "open_questions": ["Is guest checkout allowed?"]}
AUTO = {**APP, "modules": [], "users_and_roles": [], "business_rules": [], "open_questions": [],
        "summary": "Selenium + TestNG project.",
        "automation": {"framework": "Selenium 4, TestNG", "run_command": "mvn test", "base_test": "BaseTest",
                       "conventions": ["tests extend BaseTest", "one page object per page"]}}


class CheckProfileTest(unittest.TestCase):
    def test_valid_profiles(self):
        check_profile("application", 12000)(dict(APP))
        check_profile("automation", 12000)(dict(AUTO))

    def test_modules_need_evidence(self):
        bad = {**APP, "modules": [{"name": "Checkout", "purpose": "x"}]}
        with self.assertRaisesRegex(ValueError, "evidence"):
            check_profile("application", 12000)(bad)

    def test_automation_needs_conventions(self):
        with self.assertRaisesRegex(ValueError, "conventions"):
            check_profile("automation", 12000)({**AUTO, "automation": {"run_command": "mvn test"}})

    def test_profile_must_be_short(self):
        with self.assertRaisesRegex(ValueError, "limit is 200"):
            check_profile("application", 200)(dict(APP))


class LearnFlowTest(unittest.TestCase):
    def test_writes_profile_from_app_and_automation_folders(self):
        app_dir, auto_dir = temp_dir(), temp_dir()
        cfg = base_cfg()
        cfg["learn"]["app_dirs"] = [str(app_dir)]
        cfg["automation"]["projects"] = {"ui": {"project_dir": str(auto_dir), "framework": "selenium-java", "base_url": "", "layers": ["ui"]}}
        own_note = Path(cfg["inputs"]["knowledge_dir"]) / "my_notes.md"
        own_note.parent.mkdir(parents=True)
        own_note.write_text("my own notes")
        store = RunStore.create(Path(cfg["flow"]["runs_dir"]) / "_learn", "learn")
        seen = []

        def fake_write(_self, role, task, step, previous=None, issues=None, validate=None, toolset=None):
            seen.append((task["kind"], toolset))
            data = dict(APP if task["kind"] == "application" else AUTO)
            validate(data)
            return data

        def fake_review(_self, stage, task, draft, step, previous_issues=None, toolset=None):
            return {"verdict": "approve", "issues": []}

        with mock.patch.object(Agents, "write", fake_write), mock.patch.object(Agents, "review", fake_review):
            path = Orchestrator(cfg, store).learn()

        self.assertEqual([k for k, _ in seen], ["application", "automation"])
        self.assertEqual(seen[0][1].tools, ["Read", "Grep", "Glob"])
        self.assertEqual(seen[0][1].cwd, str(app_dir))
        text = path.read_text()
        self.assertIn("## Application:", text)
        self.assertIn("**Checkout**: cart to paid order (from: src/checkout/)", text)
        self.assertIn("- Run command: mvn test", text)
        self.assertIn("Is guest checkout allowed?", text)
        self.assertEqual(own_note.read_text(), "my own notes")
        self.assertEqual(store.state["status"], "done")

    def test_needs_something_to_learn_from(self):
        cfg = base_cfg()
        store = RunStore.create(temp_dir(), "learn")
        with self.assertRaises(WorkflowError):
            Orchestrator(cfg, store).learn()


if __name__ == "__main__":
    unittest.main()
