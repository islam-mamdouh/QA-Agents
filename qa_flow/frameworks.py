"""Framework adapters: how to build and run the tests of one kind of automation project.

The automation step does not know any framework. It asks the adapter:
  - which folders the agent may change (everything else is protected),
  - which commands build the code and run chosen test classes,
  - which commands the agent itself may run while it works,
  - where the JUnit XML results are written.

Supported: selenium-java (Selenium + Java + TestNG + Maven), restassured-java (REST Assured + Java +
TestNG + Maven, API tests) and playwright-ts (Playwright + TypeScript, UI and API tests).
To support another framework, add one Framework below.
"""
import os
import shutil
import subprocess
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field, replace
from pathlib import Path


@dataclass(frozen=True)
class Framework:
    name: str
    description: str                 # shown to the agent
    editable: tuple                  # path prefixes the agent may create or change
    compile_cmd: tuple               # build the test code; exit code 0 = it compiles
    run_cmd: tuple                   # run tests; "{tests}" is replaced by the chosen tests (see test_separator)
    test_separator: str              # joins several tests inside one argument; "" = one argument per test
    results_dir: str                 # JUnit XML reports written by run_cmd
    agent_commands: tuple = field(default=())   # command prefixes the agent may run itself
    test_naming: str = "java_class"  # java_class: "com.shop.LoginTest" -> "LoginTest"; file: "tests/a.spec.ts" -> "a.spec.ts"
    env: tuple = field(default=())   # extra environment variables for compile and run, as (name, value) pairs
    agent_guide: str = ""            # framework-specific notes for the agent (what "class" and "method" mean)
    generated: tuple = field(default=())   # build / report output folders: ignored by the checks, never committed

    def normalize(self, test_class: str) -> str:
        """The name used to match the agent's test with the JUnit report."""
        if self.test_naming == "file":
            return test_class.replace("\\", "/").rsplit("/", 1)[-1]
        return test_class.rsplit(".", 1)[-1]

    def compile(self, project_dir: str, timeout: int) -> "CommandResult":
        return run_command(list(self.compile_cmd), project_dir, timeout, dict(self.env))

    def run_tests(self, project_dir: str, test_classes: list, timeout: int) -> tuple:
        """Run the given test classes. Returns (CommandResult, list of TestResult)."""
        reports = Path(project_dir) / self.results_dir
        shutil.rmtree(reports, ignore_errors=True)   # never read results of an earlier run
        tests = sorted(set(test_classes))
        cmd = []
        for part in self.run_cmd:
            if part == "{tests}" and not self.test_separator:
                cmd += tests
            else:
                cmd.append(part.replace("{tests}", self.test_separator.join(tests)))
        result = run_command(cmd, project_dir, timeout, dict(self.env))
        return result, read_junit_reports(reports, self.normalize)

    def is_editable(self, path: str) -> bool:
        return any(path == p.rstrip("/") or path.startswith(p) for p in self.editable)

    def is_generated(self, path: str) -> bool:
        return any(path == p.rstrip("/") or path.startswith(p) for p in self.generated)


FRAMEWORKS = {
    "selenium-java": Framework(
        name="selenium-java",
        description="Selenium WebDriver with Java, TestNG and Maven (standard Maven layout).",
        editable=("src/test/",),
        compile_cmd=("mvn", "-q", "-B", "test-compile"),
        run_cmd=("mvn", "-q", "-B", "test", "-Dtest={tests}", "-Dsurefire.failIfNoSpecifiedTests=false"),
        test_separator=",",
        results_dir="target/surefire-reports",
        generated=("target/", "test-output/", "allure-results/", "logs/"),
        agent_commands=("mvn -q -B test-compile", "mvn -q -B test", "mvn -q test-compile", "mvn -q test",
                        "mvn test-compile", "mvn test"),
        agent_guide="In your reply, `class` is the short test class name (no package) and `method` the test method name.",
    ),
    "playwright-ts": Framework(
        name="playwright-ts",
        description="Playwright Test with TypeScript (@playwright/test, playwright.config.ts).",
        editable=("tests/", "e2e/", "pages/", "fixtures/", "test-data/"),
        compile_cmd=("npx", "playwright", "test", "--list"),
        run_cmd=("npx", "playwright", "test", "{tests}", "--reporter=line,junit"),
        test_separator="",
        results_dir="test-results-junit",
        generated=("test-results/", "test-results-junit/", "playwright-report/", "blob-report/", "allure-results/"),
        agent_commands=("npx playwright test",),
        test_naming="file",
        env=(("PLAYWRIGHT_JUNIT_OUTPUT_NAME", "test-results-junit/results.xml"),),
        agent_guide=("In your reply, `class` is the spec file path from the project root (e.g. tests/login.spec.ts) "
                     "and `method` the full test title as Playwright reports it: describe titles and the test "
                     "title joined with ' › ' (e.g. 'Login › valid login'). Keep page objects in the project's "
                     "existing folder. Run only your spec files, e.g. `npx playwright test tests/login.spec.ts`."),
    ),
}


# API tests in a Java project: same Maven build and Surefire reports as Selenium, different guidance.
FRAMEWORKS["restassured-java"] = replace(
    FRAMEWORKS["selenium-java"], name="restassured-java",
    description="REST Assured with Java, TestNG and Maven (API tests, standard Maven layout).",
    agent_guide=("In your reply, `class` is the short test class name (no package) and `method` the test method "
                 "name. Check every API test case completely: status code, the response fields and values in the "
                 "expected result, and the error message for negative cases. Reuse the project's request "
                 "specification / base URI / auth setup; never hard-code tokens. Prefer JSON schema or POJO "
                 "checks when the project already uses them. Create test data through the API in the test "
                 "and clean it up afterwards when the API allows it, so tests do not depend on each other."),
)


def get_framework(name: str) -> Framework:
    if name not in FRAMEWORKS:
        raise ValueError(f"Unknown automation framework '{name}'. Supported: {', '.join(FRAMEWORKS)}")
    return FRAMEWORKS[name]


@dataclass
class CommandResult:
    returncode: int
    output: str

    @property
    def ok(self) -> bool:
        return self.returncode == 0

    def tail(self, lines: int = 60) -> str:
        return "\n".join(self.output.strip().splitlines()[-lines:])


def run_command(cmd: list, cwd: str, timeout: int, env: dict | None = None) -> CommandResult:
    try:
        proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout,
                              env={**os.environ, **env} if env else None)
    except FileNotFoundError:
        return CommandResult(127, f"Command not found: {cmd[0]}. Install it or add it to PATH.")
    except subprocess.TimeoutExpired:
        return CommandResult(124, f"Command took longer than {timeout}s: {' '.join(cmd)}")
    return CommandResult(proc.returncode, (proc.stdout or "") + (proc.stderr or ""))


@dataclass
class TestResult:
    test_class: str     # normalized class name, e.g. LoginTest or login.spec.ts
    method: str
    status: str         # passed | failed | skipped
    message: str = ""

    @property
    def key(self) -> str:
        return f"{self.test_class}.{self.method}"


def _java_class(name: str) -> str:
    return name.rsplit(".", 1)[-1]


def read_junit_reports(folder: Path, normalize=_java_class) -> list:
    """Read every JUnit XML report (Surefire, Playwright junit reporter, ...) in a folder."""
    results = []
    for xml in sorted(Path(folder).glob("*.xml")):
        try:
            root = ET.parse(xml).getroot()
        except ET.ParseError:
            continue
        for case in root.iter("testcase"):
            short = normalize(case.get("classname") or "")
            problem = case.find("failure")
            if problem is None:
                problem = case.find("error")
            if problem is not None:
                text = (problem.get("message") or problem.text or "").strip()
                results.append(TestResult(short, case.get("name", ""), "failed", text[:800]))
            elif case.find("skipped") is not None:
                results.append(TestResult(short, case.get("name", ""), "skipped"))
            else:
                results.append(TestResult(short, case.get("name", ""), "passed"))
    return results
