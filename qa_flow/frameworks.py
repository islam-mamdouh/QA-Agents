"""Framework adapters: how to build and run the tests of one kind of automation project.

The automation step does not know any framework. It asks the adapter:
  - which folders the agent may change (everything else is protected),
  - which commands build the code and run chosen test classes,
  - which commands the agent itself may run while it works,
  - where the JUnit XML results are written.

To support a new framework (for example Playwright with TypeScript), add one Framework below.
"""
import shutil
import subprocess
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class Framework:
    name: str
    description: str                 # shown to the agent
    editable: tuple                  # path prefixes the agent may create or change
    compile_cmd: tuple               # build the test code; exit code 0 = it compiles
    run_cmd: tuple                   # run tests; "{tests}" is replaced by the chosen test classes
    test_separator: str              # how several test classes are joined in run_cmd
    results_dir: str                 # JUnit XML reports written by run_cmd
    agent_commands: tuple = field(default=())   # command prefixes the agent may run itself

    def compile(self, project_dir: str, timeout: int) -> "CommandResult":
        return run_command(list(self.compile_cmd), project_dir, timeout)

    def run_tests(self, project_dir: str, test_classes: list, timeout: int) -> tuple:
        """Run the given test classes. Returns (CommandResult, list of TestResult)."""
        reports = Path(project_dir) / self.results_dir
        shutil.rmtree(reports, ignore_errors=True)   # never read results of an earlier run
        tests = self.test_separator.join(sorted(set(test_classes)))
        cmd = [part.replace("{tests}", tests) for part in self.run_cmd]
        result = run_command(cmd, project_dir, timeout)
        return result, read_junit_reports(reports)

    def is_editable(self, path: str) -> bool:
        return any(path == p.rstrip("/") or path.startswith(p) for p in self.editable)


FRAMEWORKS = {
    "selenium-java": Framework(
        name="selenium-java",
        description="Selenium WebDriver with Java, TestNG and Maven (standard Maven layout).",
        editable=("src/test/",),
        compile_cmd=("mvn", "-q", "-B", "test-compile"),
        run_cmd=("mvn", "-q", "-B", "test", "-Dtest={tests}", "-Dsurefire.failIfNoSpecifiedTests=false"),
        test_separator=",",
        results_dir="target/surefire-reports",
        agent_commands=("mvn -q -B test-compile", "mvn -q -B test", "mvn -q test-compile", "mvn -q test",
                        "mvn test-compile", "mvn test"),
    ),
}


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


def run_command(cmd: list, cwd: str, timeout: int) -> CommandResult:
    try:
        proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        return CommandResult(127, f"Command not found: {cmd[0]}. Install it or add it to PATH.")
    except subprocess.TimeoutExpired:
        return CommandResult(124, f"Command took longer than {timeout}s: {' '.join(cmd)}")
    return CommandResult(proc.returncode, (proc.stdout or "") + (proc.stderr or ""))


@dataclass
class TestResult:
    test_class: str     # short class name, e.g. LoginTest
    method: str
    status: str         # passed | failed | skipped
    message: str = ""

    @property
    def key(self) -> str:
        return f"{self.test_class}.{self.method}"


def read_junit_reports(folder: Path) -> list:
    """Read every JUnit XML report (Surefire, Playwright junit reporter, ...) in a folder."""
    results = []
    for xml in sorted(Path(folder).glob("*.xml")):
        try:
            root = ET.parse(xml).getroot()
        except ET.ParseError:
            continue
        for case in root.iter("testcase"):
            short = (case.get("classname") or "").rsplit(".", 1)[-1]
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
