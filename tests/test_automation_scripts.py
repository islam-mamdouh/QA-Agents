"""Automation scripts step: framework adapter, git branch handling, fixed checks and the full flow.
No Maven, browser or Claude login is needed: the framework and the agents are faked."""
import os
import subprocess
import unittest
from pathlib import Path
from unittest import mock

from tests.helpers import base_cfg, temp_dir
from qa_flow import gitrepo, orchestrator
from qa_flow.agents import Agents
from qa_flow.frameworks import CommandResult, TestResult, get_framework, read_junit_reports
from qa_flow.orchestrator import Orchestrator, check_scripts
from qa_flow.store import RunStore

GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}

SUREFIRE_XML = """<?xml version="1.0" encoding="UTF-8"?>
<testsuite name="com.shop.tests.LoginTest" tests="3" failures="1" skipped="1">
  <testcase name="validLogin" classname="com.shop.tests.LoginTest" time="1.2"/>
  <testcase name="lockedUser" classname="com.shop.tests.LoginTest" time="0.8">
    <failure message="expected [Locked] but found [Welcome]" type="java.lang.AssertionError">trace</failure>
  </testcase>
  <testcase name="later" classname="com.shop.tests.LoginTest"><skipped/></testcase>
</testsuite>"""


def make_repo() -> str:
    repo = temp_dir() / "automation"
    (repo / "src" / "test" / "java").mkdir(parents=True)
    (repo / "pom.xml").write_text("<project/>")
    (repo / "src" / "test" / "java" / "BaseTest.java").write_text("class BaseTest {}")
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo, check=True)
    return str(repo)


class FakeFramework:
    """Same interface as frameworks.Framework, with preset compile and test results."""
    description = "fake framework"
    editable = ("src/test/",)
    agent_commands = ("mvn test",)

    def __init__(self, compiles=True, results=None):
        self.compiles, self.results, self.runs = compiles, results or {}, []

    agent_guide = "class = short class name"

    def is_editable(self, path):
        return get_framework("selenium-java").is_editable(path)

    def is_generated(self, path):
        return get_framework("selenium-java").is_generated(path)

    def normalize(self, test_class):
        return get_framework("selenium-java").normalize(test_class)

    def compile(self, project_dir, timeout):
        return CommandResult(0 if self.compiles else 1, "" if self.compiles else "LoginTest.java:[3] cannot find symbol")

    def run_tests(self, project_dir, classes, timeout):
        self.runs.append(classes)
        return CommandResult(0, "ran"), [TestResult(c, m, s, msg) for (c, m), (s, msg) in self.results.items()]


class EnvTest(unittest.TestCase):
    def setUp(self):
        env = mock.patch.dict(os.environ, GIT_ENV)
        env.start()
        self.addCleanup(env.stop)


class FrameworkTest(unittest.TestCase):
    def test_reads_surefire_junit_reports(self):
        folder = temp_dir()
        (folder / "TEST-com.shop.tests.LoginTest.xml").write_text(SUREFIRE_XML)
        results = {r.key: r for r in read_junit_reports(folder)}
        self.assertEqual(results["LoginTest.validLogin"].status, "passed")
        self.assertEqual(results["LoginTest.lockedUser"].status, "failed")
        self.assertIn("expected [Locked]", results["LoginTest.lockedUser"].message)
        self.assertEqual(results["LoginTest.later"].status, "skipped")

    def test_selenium_java_protects_everything_outside_src_test(self):
        fw = get_framework("selenium-java")
        self.assertTrue(fw.is_editable("src/test/java/com/shop/LoginTest.java"))
        self.assertFalse(fw.is_editable("pom.xml"))
        self.assertFalse(fw.is_editable("src/main/java/App.java"))

    def test_playwright_names_tests_by_spec_file(self):
        fw = get_framework("playwright-ts")
        self.assertEqual(fw.normalize("tests/checkout/pay.spec.ts"), "pay.spec.ts")
        self.assertTrue(fw.is_editable("tests/pay.spec.ts"))
        self.assertFalse(fw.is_editable("playwright.config.ts"))
        self.assertTrue(fw.is_generated("test-results/x/trace.zip"))
        folder = temp_dir()
        (folder / "results.xml").write_text(
            '<testsuites><testsuite name="pay.spec.ts"><testcase name="Checkout › pay by card" classname="checkout/pay.spec.ts"/>'
            '</testsuite></testsuites>')
        self.assertEqual([r.key for r in read_junit_reports(folder, fw.normalize)], ["pay.spec.ts.Checkout › pay by card"])

    def test_playwright_passes_each_spec_as_its_own_argument(self):
        fw = get_framework("playwright-ts")
        calls = []
        with mock.patch("qa_flow.frameworks.run_command", lambda cmd, cwd, timeout, env=None: calls.append((cmd, env)) or CommandResult(0, "")):
            fw.run_tests(str(temp_dir()), ["tests/b.spec.ts", "tests/a.spec.ts"], 60)
        cmd, env = calls[0]
        self.assertEqual(cmd[:5], ["npx", "playwright", "test", "tests/a.spec.ts", "tests/b.spec.ts"])
        self.assertEqual(env["PLAYWRIGHT_JUNIT_OUTPUT_NAME"], "test-results-junit/results.xml")

    def test_unknown_framework(self):
        with self.assertRaises(ValueError):
            get_framework("cobol-magic")


class GitRepoTest(EnvTest):
    def test_creates_branch_and_reports_changes(self):
        repo = make_repo()
        self.assertEqual(gitrepo.prepare_branch(repo, "qa-agents/us-1"), "qa-agents/us-1")
        Path(repo, "src/test/java/LoginTest.java").write_text("class LoginTest {}")
        self.assertEqual(gitrepo.changed_files(repo), ["src/test/java/LoginTest.java"])
        self.assertEqual(gitrepo.prepare_branch(repo, "qa-agents/us-1"), "qa-agents/us-1")   # resume

    def test_refuses_uncommitted_changes(self):
        repo = make_repo()
        Path(repo, "pom.xml").write_text("<project>changed</project>")
        with self.assertRaises(gitrepo.GitError):
            gitrepo.prepare_branch(repo, "qa-agents/us-1")

    def test_refuses_folder_without_git(self):
        with self.assertRaises(gitrepo.GitError):
            gitrepo.prepare_branch(str(temp_dir()), "qa-agents/us-1")


class CheckScriptsTest(EnvTest):
    REPLY = {"tests": [{"test_id": "TC-1", "class": "LoginTest", "method": "validLogin"},
                       {"test_id": "TC-2", "class": "LoginTest", "method": "lockedUser"}],
             "not_automated": [{"test_id": "TC-3", "reason": "needs a printer"}]}

    def setUp(self):
        super().setUp()
        self.repo = make_repo()
        Path(self.repo, "src/test/java/LoginTest.java").write_text("class LoginTest {}")

    def check(self, fw, reply=None):
        data = dict(reply or self.REPLY)
        check_scripts(fw, self.repo, ["TC-1", "TC-2", "TC-3"], 60)(data)
        return data

    def test_passing_tests_are_accepted_with_run_results(self):
        fw = FakeFramework(results={("LoginTest", "validLogin"): ("passed", ""), ("LoginTest", "lockedUser"): ("passed", "")})
        data = self.check(fw)
        self.assertEqual([r["status"] for r in data["run_results"]], ["passed", "passed"])
        self.assertEqual(data["changed_files"], ["src/test/java/LoginTest.java"])
        self.assertEqual(fw.runs, [["LoginTest", "LoginTest"]])

    def test_every_case_needs_a_test_or_a_reason(self):
        with self.assertRaisesRegex(ValueError, "TC-3"):
            self.check(FakeFramework(), {"tests": self.REPLY["tests"], "not_automated": []})

    def test_build_output_is_ignored(self):
        Path(self.repo, "target", "surefire-reports").mkdir(parents=True)
        Path(self.repo, "target", "surefire-reports", "TEST-x.xml").write_text("<testsuite/>")
        fw = FakeFramework(results={("LoginTest", "validLogin"): ("passed", ""), ("LoginTest", "lockedUser"): ("passed", "")})
        self.assertEqual(self.check(fw)["changed_files"], ["src/test/java/LoginTest.java"])

    def test_changes_outside_test_folder_are_refused(self):
        Path(self.repo, "pom.xml").write_text("<project>new dependency</project>")
        with self.assertRaisesRegex(ValueError, "pom.xml"):
            self.check(FakeFramework())

    def test_code_must_compile(self):
        with self.assertRaisesRegex(ValueError, "does not compile"):
            self.check(FakeFramework(compiles=False))

    def test_tests_that_did_not_run_are_refused(self):
        fw = FakeFramework(results={("LoginTest", "validLogin"): ("passed", "")})
        with self.assertRaisesRegex(ValueError, "LoginTest.lockedUser"):
            self.check(fw)

    def test_failing_test_must_be_fixed_or_reported_as_bug(self):
        results = {("LoginTest", "validLogin"): ("passed", ""), ("LoginTest", "lockedUser"): ("failed", "expected Locked")}
        with self.assertRaisesRegex(ValueError, "expected Locked"):
            self.check(FakeFramework(results=results))
        reply = {**self.REPLY, "suspected_bugs": [{"test_id": "TC-2", "class": "LoginTest", "method": "lockedUser",
                                                   "reason": "locked user can still log in"}]}
        data = self.check(FakeFramework(results=results), reply)
        self.assertEqual(data["run_results"][1]["status"], "failed")


class AutomateFlowTest(EnvTest):
    def test_writes_tests_on_a_branch_and_commits_each_batch(self):
        repo = make_repo()
        cfg = base_cfg()
        cfg["automation"]["project_dir"] = repo
        store = RunStore.create(cfg["flow"]["runs_dir"], "US-1")
        store.save("01_story", {"id": "US-1", "title": "Login"})
        cases = [{"id": f"US-1-TC-00{n}", "summary": f"case {n}", "steps": ["s"], "expected_result": "ok"} for n in (1, 2, 3)]
        store.save("test_cases", cases)
        store.save("automation", {"US-1-TC-001": {"automate": "yes", "layer": "ui"},
                                  "US-1-TC-002": {"automate": "no"},
                                  "US-1-TC-003": {"automate": "yes", "layer": "ui"}})
        fw = FakeFramework(results={("LoginTest", "t001"): ("passed", ""), ("LoginTest", "t003"): ("passed", "")})
        seen = {}

        def fake_write(_self, role, task, step, previous=None, issues=None, validate=None, toolset=None):
            seen["toolset"] = toolset
            ids = [c["id"] for c in task["test_cases"]]
            Path(repo, "src/test/java/LoginTest.java").write_text(f"class LoginTest {{ /* {ids} */ }}")
            data = {"tests": [{"test_id": i, "class": "LoginTest", "method": "t" + i[-3:]} for i in ids]}
            validate(data)
            return data

        def fake_review(_self, stage, task, draft, step, previous_issues=None, toolset=None):
            seen["review_toolset"] = toolset
            return {"verdict": "approve", "issues": []}

        with mock.patch.object(orchestrator, "get_framework", lambda name: fw), \
             mock.patch.object(Agents, "write", fake_write), mock.patch.object(Agents, "review", fake_review):
            Orchestrator(cfg, store).automate()

        branch = gitrepo.git(repo, "rev-parse", "--abbrev-ref", "HEAD").strip()
        self.assertEqual(branch, "qa-agents/us-1")
        log = gitrepo.git(repo, "log", "--format=%s").splitlines()
        self.assertEqual(log[0], "Add automated tests for US-1: US-1-TC-001, US-1-TC-003")
        self.assertEqual(gitrepo.changed_files(repo), [])
        self.assertIn("Bash(mvn test:*)", seen["toolset"].allowed)
        self.assertNotIn("Write", seen["review_toolset"].tools)
        report = (store.dir / "automation_report.md").read_text()
        self.assertIn("`LoginTest.t001` | passed", report)
        self.assertEqual(store.state["status"], "automation_done")

    def test_needs_finished_design(self):
        cfg = base_cfg()
        store = RunStore.create(cfg["flow"]["runs_dir"], "US-1")
        with self.assertRaises(orchestrator.WorkflowError):
            Orchestrator(cfg, store).automate()


if __name__ == "__main__":
    unittest.main()
