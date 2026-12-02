"""Orchestrator: runs the agents in order for one user story, owns the review loops
and the checkpoints.

Design phase (`python3 run.py design --story STORY-ID`):
  01 story intake (your pasted story text, no tracker access) -> 02 story analysis (+review)
  -> 03 test plan (+review) -> 04 test cases (+review) -> 04 automation scenarios (+review)
  -> test_cases.xlsx (standard test-case fields + Automation sheet), automation_scenarios.feature (Gherkin),
  story_analysis.md, requirement gaps, results.csv; then pauses.
Report phase (`python3 run.py report`), after you ran the cases and filled results.csv:
  05 report rows -> 06 UAT summary
  -> pot.xlsx (proof of testing), bug_reports.md (ready to paste into your tracker), uat_summary.md, quality.md.

Every step is saved when it finishes, and every review round is saved too,
so `python3 run.py resume` continues from the exact point where a run stopped.
"""
import hashlib
from collections import Counter
from pathlib import Path

from . import render
from .agents import Agents
from . import apispec, gitrepo
from .frameworks import get_framework
from .excel import AUTOMATION_COLUMNS, POT_COLUMNS, TEST_CASE_COLUMNS, automation_row, simple_columns, rows_from_lists, test_case_row, write_workbook
from .intake import story_path, read_story
from .config import load_knowledge
from .llm import LLM, code_writer, read_only
from .quality import compute_quality
from .results import STATUS_ORDER, read_results, write_template
from .risk import check_risk, rate
from .traceability import (GAP_SHEET_COLUMNS, MATRIX_COLUMNS, build_matrix, collect_gaps, read_gaps,
                           write_gaps)

CASE_TYPES = ("positive", "negative", "boundary")
PRIORITIES = ("high", "medium", "low")
LAYERS = ("api", "ui", "db", "mixed")
GHERKIN_KEYWORDS = ("Given", "When", "Then", "And", "But")
REGRESSION = "REG"   # pseudo requirement that holds the regression test cases of impacted areas


class WorkflowError(Exception):
    pass


class ApprovalNeeded(WorkflowError):
    """A review loop hit its round limit with major issues open and flow.on_review_limit is 'stop'."""


def chunk(items: list, size: int) -> list:
    return [items[i:i + size] for i in range(0, len(items), max(1, int(size)))]


def check_keys(list_name: str, field: str, expected: list):
    """Validator: reply must contain a list covering every expected key (used for fire-back)."""
    def validate(data: dict) -> None:
        items = data.get(list_name)
        if not isinstance(items, list) or not items:
            raise ValueError(f"'{list_name}' must be a non-empty list")
        got = {item.get(field) for item in items if isinstance(item, dict)}
        missing = [k for k in expected if k not in got]
        if missing:
            raise ValueError(f"'{list_name}' is missing {field}: {', '.join(missing)}")
    return validate


def check_analysis(data: dict) -> None:
    reqs = data.get("requirements")
    if not isinstance(reqs, list) or not reqs:
        raise ValueError("'requirements' must be a non-empty list")
    ids = [r.get("id") for r in reqs]
    if len(set(ids)) != len(ids) or not all(ids) or REGRESSION in ids:
        raise ValueError(f"every requirement needs a unique 'id' (R1, R2...; '{REGRESSION}' is reserved)")
    for r in reqs:
        if not r.get("text") or not isinstance(r.get("scenarios"), list) or not r["scenarios"]:
            raise ValueError(f"requirement '{r['id']}' needs 'text' and at least one scenario")
        bad = [s.get("id") for s in r["scenarios"] if s.get("type") not in CASE_TYPES]
        if bad:
            raise ValueError(f"requirement '{r['id']}': scenario type must be one of {', '.join(CASE_TYPES)} ({bad})")
    for name in ("flow_steps", "systems", "regression_areas", "questions"):
        if not isinstance(data.get(name), list):
            raise ValueError(f"'{name}' must be a list (it can be empty)")
    check_risk(data)


def check_plan(ids: list):
    def validate(data: dict) -> None:
        for name in ("approach", "execution_order", "exit_criteria"):
            if name not in data:
                raise ValueError(f"missing '{name}'")
        missing = [k for k in ids if k not in data["execution_order"]]
        if missing:
            raise ValueError(f"'execution_order' is missing: {', '.join(missing)}")
    return validate


def check_cases(ids: list):
    def validate(data: dict) -> None:
        check_keys("test_cases", "requirement", ids)(data)
        for case in data["test_cases"]:
            name = case.get("summary", "?")
            for field in ("summary", "module", "system", "expected_result"):
                if not case.get(field):
                    raise ValueError(f"case '{name}' needs '{field}'")
            if not isinstance(case.get("steps"), list) or not case["steps"] or not all(case["steps"]):
                raise ValueError(f"case '{name}' needs 'steps' as a non-empty list of actions")
            if case.get("type") not in CASE_TYPES or case.get("priority") not in PRIORITIES:
                raise ValueError(f"case '{name}': type must be {'/'.join(CASE_TYPES)} and priority {'/'.join(PRIORITIES)}")
            if case.get("api") is not None:
                check_api_case(name, case["api"])
    return validate


HTTP_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS")


def check_api_case(name: str, api) -> None:
    """The API block of a test case: a real method, a path, a status code and concrete checks."""
    if not isinstance(api, dict):
        raise ValueError(f"case '{name}': 'api' must be an object")
    if str(api.get("method", "")).upper() not in HTTP_METHODS:
        raise ValueError(f"case '{name}': api.method must be one of {', '.join(HTTP_METHODS)}")
    endpoint = str(api.get("endpoint", ""))
    if not (endpoint.startswith("/") or endpoint.startswith("http")):
        raise ValueError(f"case '{name}': api.endpoint must be a path like /bookings/{{id}}")
    status = api.get("expected_status")
    if not isinstance(status, int) or not 100 <= status <= 599:
        raise ValueError(f"case '{name}': api.expected_status must be an HTTP status code number")
    checks = api.get("response_checks")
    if not isinstance(checks, list) or not checks or not all(isinstance(c, str) and c for c in checks):
        raise ValueError(f"case '{name}': api.response_checks must be a non-empty list of checks")


def check_automation(ids: list):
    """Validator for the automation agent: one decision per test case, valid Gherkin for automated ones."""
    def validate(data: dict) -> None:
        check_keys("decisions", "test_id", ids)(data)
        for d in data["decisions"]:
            name = d.get("test_id", "?")
            if d.get("automate") not in ("yes", "no") or not d.get("reason"):
                raise ValueError(f"decision '{name}' needs 'automate' (yes|no) and 'reason'")
            if d["automate"] == "no":
                continue
            if d.get("layer") not in LAYERS or d.get("priority") not in PRIORITIES:
                raise ValueError(f"decision '{name}': layer must be {'/'.join(LAYERS)} and priority {'/'.join(PRIORITIES)}")
            sc = d.get("scenario")
            if not isinstance(sc, dict) or not sc.get("name"):
                raise ValueError(f"decision '{name}' needs a 'scenario' with a 'name'")
            steps = sc.get("steps")
            if not isinstance(steps, list) or not steps or not all(isinstance(x, str) and x for x in steps):
                raise ValueError(f"scenario of '{name}' needs 'steps' as a non-empty list of Gherkin lines")
            first_words = [x.split(maxsplit=1)[0] for x in steps]
            bad = [x for x in steps if x.split(maxsplit=1)[0] not in GHERKIN_KEYWORDS]
            if bad:
                raise ValueError(f"scenario of '{name}': every step must start with {'/'.join(GHERKIN_KEYWORDS)} ({bad[0]!r})")
            for keyword in ("Given", "When", "Then"):
                if keyword not in first_words:
                    raise ValueError(f"scenario of '{name}' needs at least one '{keyword}' step")
            ex = sc.get("examples")
            if ex:
                headers, rows = ex.get("headers"), ex.get("rows")
                if not headers or not isinstance(rows, list) or not rows or any(len(r) != len(headers) for r in rows):
                    raise ValueError(f"scenario of '{name}': 'examples' needs headers and rows of the same length")
    return validate


def check_scripts(fw, project_dir: str, ids: list, timeout: int):
    """Fixed checks for the automation-scripts agent, run by the orchestrator (not by the agent).

    1. every test case is either automated (tests) or explained (not_automated);
    2. only files in the framework's editable folders were changed;
    3. the code compiles;
    4. the new tests run, and every failing test is reported by the agent as a suspected product bug.
    On success the run results and the changed files are added to the reply, so the reviewer
    and the report see them.
    """
    def validate(data: dict) -> None:
        tests, skipped = data.get("tests"), data.get("not_automated") or []
        if not isinstance(tests, list) or not isinstance(skipped, list):
            raise ValueError("'tests' and 'not_automated' must be lists")
        covered = {t.get("test_id") for t in tests + skipped if isinstance(t, dict)}
        missing = [i for i in ids if i not in covered]
        if missing:
            raise ValueError(f"no test and no not_automated reason for: {', '.join(missing)}")
        for t in tests:
            if not t.get("class") or not t.get("method"):
                raise ValueError(f"test of '{t.get('test_id')}' needs 'class' (short class name) and 'method'")
        if any(not s.get("reason") for s in skipped):
            raise ValueError("every not_automated item needs a 'reason'")
        bugs = {f"{b.get('class')}.{b.get('method')}": b for b in data.get("suspected_bugs") or []}
        if any(not b.get("reason") for b in bugs.values()):
            raise ValueError("every suspected bug needs a 'reason' (what the product did wrong)")

        changed = [f for f in gitrepo.changed_files(project_dir) if not fw.is_generated(f)]
        outside = [f for f in changed if not fw.is_editable(f)]
        if outside:
            raise ValueError(f"you changed files outside {', '.join(fw.editable)}: {', '.join(outside)}. "
                             "Undo those changes; only test code may be changed.")
        if tests and not changed:
            raise ValueError("no files were written. Write the test code into the project, then reply.")

        built = fw.compile(project_dir, timeout)
        if not built.ok:
            raise ValueError(f"the test code does not compile:\n{built.tail()}")
        if not tests:
            data.update(run_results=[], changed_files=changed)
            return

        run, results = fw.run_tests(project_dir, [t["class"] for t in tests], timeout)
        found = {r.key: r for r in results}
        match = lambda t: f"{fw.normalize(t['class'])}.{t['method']}"  # noqa: E731
        bugs = {f"{fw.normalize(b.get('class') or '')}.{b.get('method')}": b for b in data.get("suspected_bugs") or []}
        not_run = [f"{t['class']}.{t['method']}" for t in tests if match(t) not in found]
        if not_run:
            names = ", ".join(sorted(found)) or "none"
            raise ValueError(f"these tests did not run: {', '.join(not_run)}. Check the class and method "
                             f"names in your reply. Tests in the report: {names}\nRun output:\n{run.tail(30)}")
        failed = [found[match(t)] for t in tests if found[match(t)].status == "failed" and match(t) not in bugs]
        if failed:
            details = "\n".join(f"- {r.key}: {r.message}" for r in failed)
            raise ValueError("these tests failed:\n" + details + "\nIf the test code is wrong, fix it. "
                             "If the product does not behave as the expected result says, keep the test "
                             "and list it in 'suspected_bugs' with the reason.")
        data.update(run_results=[{"test": f"{t['class']}.{t['method']}", "status": found[match(t)].status,
                                  "message": found[match(t)].message} for t in tests], changed_files=changed)
    return validate


LEARN_LISTS = ("users_and_roles", "modules", "business_rules", "integrations", "statuses", "open_questions")


def check_profile(kind: str, max_chars: int):
    """Validator for the project learner: required sections, facts tied to files, short enough to
    be sent with every agent call."""
    def validate(data: dict) -> None:
        if not data.get("summary"):
            raise ValueError("'summary' is required")
        for name in LEARN_LISTS:
            if not isinstance(data.get(name), list):
                raise ValueError(f"'{name}' must be a list (it can be empty)")
        for m in data["modules"]:
            if not m.get("name") or not m.get("evidence"):
                raise ValueError("every module needs 'name' and 'evidence' (the files or folders it comes from)")
        if kind == "automation":
            auto = data.get("automation")
            if not isinstance(auto, dict) or not auto.get("conventions") or not auto.get("run_command"):
                raise ValueError("'automation' needs at least 'conventions' (list) and 'run_command'")
        size = len(render.profile_section("x", kind, data))
        if size > max_chars:
            raise ValueError(f"the profile is {size} characters; the limit is {max_chars}. Keep only what a "
                             "tester needs, merge small modules and shorten every line.")
    return validate


def requirements_with_regression(analysis: dict) -> list:
    """Story requirements (with calculated risk) plus one pseudo requirement for the regression areas."""
    reqs = [{**r, "risk": {**rate(r["risk_impact"], r["risk_likelihood"]), "reason": r.get("risk_reason", "")}}
            for r in analysis["requirements"]]
    areas = [a for a in analysis.get("regression_areas", []) if a.get("area")]
    if areas:
        reqs.append({"id": REGRESSION, "text": "Regression of impacted areas", "risk": None,
                     "scenarios": [{"id": f"G{n}", "title": f"{a['area']} still works ({a.get('reason', '')})",
                                    "type": "positive", "priority": "medium"} for n, a in enumerate(areas, 1)]})
    return reqs


class Orchestrator:
    def __init__(self, cfg: dict, store):
        self.cfg, self.store = cfg, store
        self.flow = cfg["flow"]
        self.agents = Agents(cfg, LLM(cfg, store))

    # ---- generic building blocks ----------------------------------------
    def _step(self, key: str, fn):
        """Run fn once. If the step finished in an earlier run, return its saved result."""
        if self.store.is_done(key):
            return self.store.load(key)
        print(f"-> {key}")
        self.store.set(current_step=key)
        self.store.update_step(key, status="running")
        result = fn()
        self.store.save(key, result)
        self.store.update_step(key, status="done")
        return result

    def _reviewed(self, key: str, role: str, stage: str, task_input, validate,
                  writer_tools=None, reviewer_tools=None):
        """Author (Opus) writes -> reviewer (Sonnet) checks -> orchestrator decides.

        The orchestrator approves a draft only when the validator passed (checked inside
        agents.write, with fire-back) and the reviewer found no major issues.
        When max_review_rounds is reached with major issues still open:
          - flow.on_review_limit = stop (default): the run pauses and waits for you.
            `run.py approve` accepts the latest draft (open issues become reviewer notes);
            `run.py resume` gives the author another max_review_rounds rounds.
          - flow.on_review_limit = continue: the latest draft is used, issues become reviewer notes.
        Saved after every author and reviewer call, so a restart resumes mid-loop.
        """
        if self.store.is_done(key):
            return self.store.load(key)
        self.store.set(current_step=key)
        saved = self.store.step(key)
        rnd, phase, issues = saved.get("round", 0), saved.get("phase", "write"), saved.get("issues", [])
        max_rounds = saved.get("max_rounds", self.flow["max_review_rounds"])
        draft = self.store.load(f"{key}.draft") if phase != "write" else None

        if phase == "waiting_approval":
            if saved.get("approved_by_user"):
                phase = "limit"
                self.store.incidents.log(key, "user_approval", f"{len(self._majors(issues))} major issue(s) open",
                                         "approved by the user; issues kept as reviewer notes")
            else:
                phase, max_rounds = "revise", rnd + self.flow["max_review_rounds"]
                self.store.incidents.log(key, "user_retry", "resumed without approval",
                                         f"author gets rounds {rnd + 1}-{max_rounds}")
            self.store.update_step(key, phase=phase, max_rounds=max_rounds)

        while phase not in ("approved", "limit"):
            if phase in ("write", "revise"):
                rnd += 1
                print(f"-> {key}: {role} round {rnd}")
                draft = self.agents.write(role, task_input, key, previous=draft if phase == "revise" else None,
                                          issues=issues, validate=validate, toolset=writer_tools)
                self.store.save(f"{key}.draft", draft)
                phase = "review"
                self.store.update_step(key, status="running", round=rnd, phase=phase, max_rounds=max_rounds)

            print(f"-> {key}: review round {rnd}")
            review = self.agents.review(stage, task_input, draft, key, previous_issues=issues, toolset=reviewer_tools)
            issues = review["issues"]
            majors = self._majors(issues)
            if not majors:
                phase = "approved"
            elif rnd < max_rounds:
                phase = "revise"
            elif self.flow["on_review_limit"] == "continue":
                phase = "limit"
                self.store.incidents.log(key, "review_limit", f"{len(majors)} major issue(s) open after {rnd} rounds",
                                         "continued with the latest version; issues kept as reviewer notes")
            else:
                self.store.update_step(key, phase="waiting_approval", issues=issues, approved_by_user=False)
                self.store.set(status="waiting_for_approval")
                self.store.write_text("approval_needed.md", render.approval_md(key, rnd, majors))
                self.store.incidents.log(key, "review_limit", f"{len(majors)} major issue(s) open after {rnd} rounds",
                                         "run paused for your decision (approve or resume)")
                raise ApprovalNeeded(key)
            self.store.update_step(key, phase=phase, issues=issues)

        self.store.save(key, draft)
        self.store.update_step(key, status="done")
        return draft

    @staticmethod
    def _majors(issues: list) -> list:
        return [i for i in issues if i["severity"] == "major"]

    def approve(self) -> str:
        """Mark the step that waits for approval as approved by you. Returns its key."""
        waiting = [k for k, step in self.store.state["steps"].items() if step.get("phase") == "waiting_approval"]
        if not waiting:
            raise WorkflowError("No step is waiting for approval in this run.")
        self.store.update_step(waiting[0], approved_by_user=True)
        return waiting[0]

    def _notes(self, prefix: str) -> list:
        """Major issues left open when a review loop hit its round limit."""
        return [i for k, step in self.store.state["steps"].items()
                if k.startswith(prefix) and step.get("phase") == "limit"
                for i in step.get("issues", []) if i["severity"] == "major"]

    # ---- design phase ------------------------------------------------------
    def design(self, story_id: str, story_file: str | None = None) -> None:
        self.store.set(phase="design", status="running", story=story_id)
        inputs = self.cfg["inputs"]
        path = Path(story_file) if story_file else story_path(inputs["stories_dir"], story_id)
        story = self._step("01_story", lambda: read_story(story_id, path, int(inputs["story_max_chars"]), self.store))
        print(f"   {story['id']}: {story['title']}")

        analysis = self._reviewed("02_analysis", "story_analysis", "analysis",
                                  {"story": {k: story[k] for k in ("id", "title", "text")}}, check_analysis)
        requirements = requirements_with_regression(analysis)
        plan = self._plan(story, analysis, requirements)
        cases = self._cases(story, plan, requirements)
        automation = self._automation(story, cases)

        gaps = write_gaps(self.store.dir / "requirement_gaps.csv", collect_gaps(story["id"], analysis.get("questions", [])))
        matrix = build_matrix(requirements, cases, gaps=gaps)
        self.store.write_text("story_analysis.md", render.story_analysis_md(story, analysis, requirements, gaps,
                                                                      self._notes("02_analysis")))
        self.store.write_text("test_plan.md", render.test_plan_md(story, plan, requirements, self._notes("03_test_plan")))
        write_workbook(self.store.dir / "test_cases.xlsx", [
            ("Test Cases", TEST_CASE_COLUMNS, [test_case_row(c) for c in cases], None),
            ("Traceability", MATRIX_COLUMNS, matrix, None),
            ("Gaps for BA-Dev", GAP_SHEET_COLUMNS, gaps, None),
            ("Exploratory Charters", simple_columns(["Charter"], 100),
             rows_from_lists([[c] for c in analysis.get("exploratory_charters", [])]), None),
            ("Automation", AUTOMATION_COLUMNS, [automation_row(c, automation[c["id"]]) for c in cases], None),
        ])
        self.store.write_text("automation_scenarios.feature", render.feature_file(story, cases, automation))
        notes = self._notes("04_cases") + self._notes("04_automation")
        if notes:
            self.store.write_text("reviewer_notes.md", render.notes_md(notes))
        write_template(self.store.dir / "results.csv", cases)  # never overwrites a file you already started
        self.store.set(status="waiting_for_results", current_step=None)
        d = self.store.dir
        automated = sum(1 for a in automation.values() if a["automate"] == "yes")
        print(f"\nDone: {len(cases)} test cases ({automated} to automate), {len(gaps)} gaps for the BA/dev team."
              f"\n  Test cases (enter into tracker): {d / 'test_cases.xlsx'}"
              f"\n  Automation scenarios (Gherkin): {d / 'automation_scenarios.feature'}"
              f"\n  Story analysis and gaps:         {d / 'story_analysis.md'}  (answers go in requirement_gaps.csv)"
              f"\n  Fill in after testing:        {d / 'results.csv'}"
              f"\n  Then run:                     python3 run.py report --run {d.name}")

    def _plan(self, story: dict, analysis: dict, requirements: list) -> dict:
        ids = [r["id"] for r in requirements]
        task = {"story": {"id": story["id"], "title": story["title"]}, "summary": analysis.get("summary", ""),
                "flow_steps": analysis.get("flow_steps", []), "systems": analysis.get("systems", []),
                "test_data_needed": analysis.get("test_data_needed", []),
                "requirements": [{"id": r["id"], "text": r["text"],
                                  "risk": r["risk"] and {"score": r["risk"]["score"], "level": r["risk"]["level"]},
                                  "scenarios": [f"{s.get('id')} {s.get('type')}/{s.get('priority')}: {s.get('title')}"
                                                for s in r.get("scenarios", [])]} for r in requirements]}
        plan = self._reviewed("03_test_plan", "test_plan", "test_plan", task, check_plan(ids))
        plan["execution_order"] = [i for i in plan["execution_order"] if i in ids]
        plan["execution_order"] += [i for i in ids if i not in plan["execution_order"]]
        return plan

    def _cases(self, story: dict, plan: dict, requirements: list) -> list:
        by_id = {r["id"]: r for r in requirements}
        focus = {p.get("id"): p.get("focus", "") for p in plan.get("requirement_plans", [])}
        shared = {k: plan[k] for k in ("approach", "systems_and_environments", "test_data_preparation") if k in plan}
        per_req = {}
        for i, batch in enumerate(chunk(plan["execution_order"], self.flow["cases_batch_size"]), 1):
            task = {"story": {"id": story["id"], "title": story["title"]}, "plan": shared,
                    "requirements": [{**{k: v for k, v in by_id[rid].items() if k not in ("risk_reason",)},
                                      "focus": focus.get(rid, "")} for rid in batch]}
            result = self._reviewed(f"04_cases_b{i:02d}", "test_cases", "test_cases", task, check_cases(batch))
            for case in result["test_cases"]:
                per_req.setdefault(case.get("requirement"), []).append(case)

        # IDs are given here, not by the agent: always unique and stable, in execution order.
        cases, n = [], 0
        for rid in plan["execution_order"]:
            for case in per_req.get(rid, []):
                n += 1
                cases.append({**case, "id": f"{story['id']}-TC-{n:03d}", "requirement": rid})
        self.store.save("test_cases", cases)
        self.store.save("requirements", requirements)
        return cases

    def _automation(self, story: dict, cases: list) -> dict:
        """Automation analyst decides per case: automate (with a Gherkin scenario) or keep manual."""
        fields = ("id", "summary", "module", "system", "preconditions", "steps", "test_data",
                  "expected_result", "type", "priority", "api")
        decisions = {}
        for i, batch in enumerate(chunk(cases, self.flow["automation_batch_size"]), 1):
            task = {"story": {"id": story["id"], "title": story["title"]},
                    "test_cases": [{k: c[k] for k in fields if c.get(k)} for c in batch]}
            ids = [c["id"] for c in batch]
            result = self._reviewed(f"04_automation_b{i:02d}", "automation_scenarios", "automation", task,
                                    check_automation(ids))
            decisions.update({d["test_id"]: d for d in result["decisions"] if d.get("test_id") in ids})
        self.store.save("automation", decisions)
        return decisions

    # ---- learn: understand the project from its code ---------------------------------
    def learn(self) -> Path:
        """Read the API definitions (plain Python) into knowledge/api_endpoints.md, then study the
        application code and the automation project (read only) and write knowledge/project_profile.md.
        Every agent reads both files with every call."""
        learn = self.cfg["learn"]
        knowledge = Path(self.cfg["inputs"]["knowledge_dir"])
        sources = [(str(d), "application") for d in learn["app_dirs"]]
        if learn["include_automation_project"]:
            sources += [(p["project_dir"], "automation") for p in self.cfg["automation"]["projects"].values()]
        if not sources and not learn["api_specs"]:
            raise WorkflowError("Nothing to learn from: set learn.api_specs, learn.app_dirs and/or "
                                "automation.projects in config.md.")
        self.store.set(phase="learn", status="running")

        if learn["api_specs"]:
            def read_apis():
                try:
                    apis = [apispec.parse(s) for s in learn["api_specs"]]
                except apispec.ApiSpecError as error:
                    raise WorkflowError(str(error)) from None
                knowledge.mkdir(parents=True, exist_ok=True)
                (knowledge / "api_endpoints.md").write_text(apispec.to_markdown(apis, learn["api_max_chars"]),
                                                            encoding="utf-8")
                return sum(len(a["endpoints"]) for a in apis)
            count = self._step("00_api_specs", read_apis)
            print(f"   {count} endpoint(s) written to {knowledge / 'api_endpoints.md'}")
            self.cfg["knowledge"] = load_knowledge(str(knowledge))   # the learner sees the endpoints too
            self.agents.knowledge = self.cfg["knowledge"]
        if not sources:
            self.store.set(status="done", current_step=None)
            return knowledge / "api_endpoints.md"
        missing = [d for d, _ in sources if not Path(d).is_dir()]
        if missing:
            raise WorkflowError(f"Folder not found: {', '.join(missing)}")
        sections = []
        for i, (folder, kind) in enumerate(sources, 1):
            task = {"kind": kind, "folder": folder,
                    "what_is_known": self.cfg.get("project_context", "")}
            tools = read_only(folder, max_turns=learn["max_turns"])
            profile = self._reviewed(f"00_learn_{i:02d}", "project_learner", "profile", task,
                                     check_profile(kind, learn["max_chars"]),
                                     writer_tools=tools, reviewer_tools=read_only(folder, max_turns=learn["review_max_turns"]))
            sections.append(render.profile_section(folder, kind, profile))

        path = knowledge / "project_profile.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(render.profile_md(sections, self._notes("00_learn")), encoding="utf-8")
        self.store.set(status="done", current_step=None)
        print(f"\nDone: {path}\nRead it and correct anything wrong; every agent reads this file with every call."
              f"\nYour own files in {path.parent} are not touched.")
        return path

    # ---- automation phase -----------------------------------------------------
    def automate(self, only: str | None = None) -> None:
        """Write automation code for the cases chosen in design, in your automation projects.

        Every chosen case goes to the project that takes its layer (automation.projects: for
        example ui -> the Selenium project, api -> the REST Assured project). `only` limits the
        run to one project. In each project the agent works on its own git branch, in batches.
        Each batch: the agent writes the code (it may read the project, write test files and run
        the build and test commands), the orchestrator runs the fixed checks (check_scripts), the
        reviewer reads the changes, and the approved batch is committed.
        """
        cases, decisions = self.store.load("test_cases"), self.store.load("automation")
        if cases is None or decisions is None:
            raise WorkflowError("This run has no automation decisions yet. Finish the design phase first (resume).")
        auto = self.cfg["automation"]
        projects = auto["projects"]
        if not projects:
            raise WorkflowError("Set automation.projects in workspace/config.md (your UI and / or API automation projects).")
        only = only or self.store.state.get("automate_only")
        if only and only not in projects:
            raise WorkflowError(f"No automation project called '{only}'. Projects: {', '.join(projects)}")
        story = self.store.load("01_story")
        self.store.set(phase="automate", status="running", automate_only=only)

        chosen = [c for c in cases if decisions.get(c["id"], {}).get("automate") == "yes"]
        layer_owner = {layer: name for name, p in projects.items() for layer in p["layers"]}
        routed = {name: [] for name in projects}
        unrouted = []
        for c in chosen:
            layer = decisions[c["id"]].get("layer")
            if layer in layer_owner:
                routed[layer_owner[layer]].append(c)
            else:
                unrouted.append({"test_id": c["id"], "reason": f"no automation project takes layer '{layer}'"})
        if not chosen:
            print("No test case was chosen for automation in this run.")

        results = []
        for name, project in projects.items():
            if only and name != only:
                continue
            if not routed[name]:
                print(f"   {name}: no {'/'.join(project['layers'])} cases to automate")
                continue
            results.append(self._automate_project(story, name, project, routed[name], decisions))

        self.store.save("automation_scripts", results)
        self.store.write_text("automation_report.md", render.automation_report_md(
            story, results, unrouted, self._notes("07_")))
        self.store.set(status="automation_done", current_step=None)
        print("\nDone:")
        for r in results:
            tests = sum(len(b["tests"]) for b in r["batches"])
            bugs = sum(len(b.get("suspected_bugs") or []) for b in r["batches"])
            print(f"  {r['name']}: {tests} test(s), {bugs} suspected bug(s) on branch '{r['branch']}' in {r['project_dir']}"
                  f"\n    review: git -C {r['project_dir']} log -p {r['branch']}")
        if unrouted:
            print(f"  {len(unrouted)} case(s) have a layer no project takes (see the report).")
        print(f"  Report: {self.store.dir / 'automation_report.md'}")

    def _automate_project(self, story: dict, name: str, project: dict, cases: list, decisions: dict) -> dict:
        auto, folder = self.cfg["automation"], project["project_dir"]
        fw = get_framework(project["framework"])
        branch = self._step(f"07_{name}_branch", lambda: gitrepo.prepare_branch(
            folder, f"{auto['branch_prefix']}{story['id'].lower()}"))
        gitrepo.prepare_branch(folder, branch)   # on resume: make sure we are still on it

        fields = ("id", "summary", "preconditions", "steps", "test_data", "expected_result", "api")
        writer = code_writer(folder, list(fw.agent_commands), max_turns=auto["max_turns"])
        reviewer = read_only(folder, max_turns=auto["review_max_turns"])
        batches = []
        for i, batch in enumerate(chunk(cases, auto["batch_size"]), 1):
            ids = [c["id"] for c in batch]
            task = {"story": {"id": story["id"], "title": story["title"]},
                    "framework": fw.description, "framework_notes": fw.agent_guide,
                    "base_url": project["base_url"],
                    "editable_folders": list(fw.editable), "commands_you_may_run": list(fw.agent_commands),
                    "test_cases": [{**{k: c[k] for k in fields if c.get(k)},
                                    "layer": decisions[c["id"]].get("layer"),
                                    "scenario": decisions[c["id"]].get("scenario")} for c in batch]}
            key = f"07_{name}_scripts_b{i:02d}"
            result = self._reviewed(key, "automation_scripts", "scripts", task,
                                    check_scripts(fw, folder, ids, auto["command_timeout"]),
                                    writer_tools=writer, reviewer_tools=reviewer)
            self._step(f"{key}_commit", lambda: self._commit(fw, folder, story, ids))
            batches.append(result)
        return {"name": name, "project_dir": folder, "framework": fw.name, "branch": branch, "batches": batches}

    @staticmethod
    def _commit(fw, project: str, story: dict, ids: list) -> str:
        """Commit only the test code the agent wrote; build and report output is left alone."""
        files = [f for f in gitrepo.changed_files(project) if fw.is_editable(f) and not fw.is_generated(f)]
        if not files:
            return ""
        gitrepo.git(project, "add", "-A", "--", *files)
        gitrepo.git(project, "commit", "-q", "-m", f"Add automated tests for {story['id']}: {', '.join(ids)}")
        return gitrepo.git(project, "rev-parse", "HEAD").strip()

    # ---- report phase ------------------------------------------------------
    def report(self, results_path: str | None = None) -> None:
        cases = self.store.load("test_cases")
        if cases is None:
            raise WorkflowError("This run has no test cases yet. Finish the design phase first (resume).")
        self.store.set(phase="report", status="running", current_step="report")
        story = self.store.load("01_story")
        requirements = self.store.load("requirements") or []
        analysis = self.store.load("02_analysis") or {}
        plan = self.store.load("03_test_plan") or {}
        path = Path(results_path) if results_path else self.store.dir / "results.csv"
        results = read_results(path, cases, self.store.incidents, strict=self.flow["strict_results"])
        gaps_path = self.store.dir / "requirement_gaps.csv"
        gaps = read_gaps(gaps_path)

        # the report is rebuilt when the results or the gap answers change
        digest = hashlib.sha256(path.read_bytes() + (gaps_path.read_bytes() if gaps_path.exists() else b"")).hexdigest()
        if self.store.state.get("results_hash") not in (None, digest):
            self.store.incidents.log("report", "data", "results or gap answers changed since the last report",
                                     "report steps restarted")
            for prefix in ("05_", "06_"):
                self.store.reset_steps(prefix)
        self.store.set(phase="report", status="running", results_hash=digest, results_file=str(path))

        rows = [{**{k: c.get(k, "") for k in ("id", "requirement", "summary", "module", "system", "priority",
                                                "type", "expected_result")}, **results[c["id"]]} for c in cases]

        # Only rows with something to rewrite go to the agent; plain passes are formatted in Python.
        needs_text = [r for r in rows if r["status"] in ("Fail", "Blocked") or r["actual_result"] or r["notes"]]
        polished = {}
        for i, batch in enumerate(chunk(needs_text, self.flow["report_batch_size"]), 1):
            key = f"05_report_rows_b{i:02d}"
            task = {"rows": [{k: r[k] for k in ("id", "summary", "module", "system", "status", "expected_result",
                                                "actual_result", "severity", "notes") if r.get(k)} for r in batch]}
            out = self._step(key, lambda: self.agents.write("report_rows", task, key,
                                                            validate=check_keys("rows", "id", [r["id"] for r in batch])))
            polished.update({r["id"]: r for r in out["rows"]})

        for row in rows:
            extra = polished.get(row["id"], {})
            row["actual_result"] = extra.get("actual_result") or row["actual_result"] or (
                "Works as expected." if row["status"] == "Pass" else "")
            row["severity"] = row["severity"] or (extra.get("severity", "") if row["status"] == "Fail" else "")
            row["defect_title"] = extra.get("defect_title", "")
            row["recommendation"] = extra.get("recommendation", "")

        stats = compute_stats(rows)
        matrix = build_matrix(requirements, cases, results, gaps)
        quality = compute_quality(rows, [r["id"] for r in requirements], gaps, matrix)
        open_bugs = [{k: r[k] for k in ("bug_id", "defect_title", "severity", "module", "bug_status")}
                     for r in rows if r["status"] == "Fail" and r.get("bug_status") not in ("fixed", "rejected")]
        open_questions = [{k: g[k] for k in ("gap_id", "requirement", "question", "confirm_with")}
                          for g in gaps if g["status"] == "open"]
        summary = self._step("06_uat_summary", lambda: self.agents.write("uat_summary", {
            "story": {"id": story["id"], "title": story["title"]},
            "what_changed": {"summary": analysis.get("summary", ""), "flow_steps": analysis.get("flow_steps", []),
                             "systems": analysis.get("systems", []),
                             "requirements": [{"id": r["id"], "text": r["text"]} for r in requirements]},
            "how_tested": {"approach": plan.get("approach", ""), "systems": plan.get("systems_and_environments", []),
                           "cases_by_type": dict(Counter(c.get("type") for c in cases)),
                           "regression_cases": sum(1 for c in cases if c["requirement"] == REGRESSION)},
            "stats": stats, "exit_criteria": plan.get("exit_criteria", []),
            "open_bugs": open_bugs, "open_questions": open_questions,
        }, "06_uat_summary"))

        d = self.store.dir
        self.store.save("report_data", {"run_id": d.name, "story": story["id"], "rows": rows, "stats": stats,
                                        "quality": quality, "gaps": gaps, "matrix": matrix, "summary": summary})
        write_workbook(d / "pot.xlsx", [
            (f"POT {story['id']}", POT_COLUMNS, rows, "status"),
            ("Traceability", MATRIX_COLUMNS, matrix, None),
            ("Summary", simple_columns(["Item", "Value"], 40),
             rows_from_lists([["User story", f"{story['id']} - {story['title']}"], ["Environment", self.cfg["test_environment"]],
                              ["Test cases", stats["total"]], ["Executed", stats["executed"]],
                              ["Pass rate", stats["pass_rate"]]]
                             + [[s, n] for s, n in stats["by_status"].items()]), None),
        ])
        self.store.write_text("bug_reports.md", render.bug_reports_md(rows, cases, self.cfg["test_environment"]))
        self.store.write_text("uat_summary.md", render.uat_summary_md(story, summary, stats, open_bugs, open_questions))
        self.store.write_text("quality.md", render.quality_md(story, stats, quality, matrix, rows))
        self.store.set(status="done", current_step=None)
        print(f"\nReport ready for {story['id']}:"
              f"\n  POT (proof of testing): {d / 'pot.xlsx'}"
              f"\n  Bug reports for tracker: {d / 'bug_reports.md'}"
              f"\n  UAT meeting summary:    {d / 'uat_summary.md'}"
              f"\n  Quality (KPIs, Pareto): {d / 'quality.md'}")


def compute_stats(rows: list) -> dict:
    by_status = {s: 0 for s in STATUS_ORDER}
    per_requirement = {}
    for row in rows:
        by_status[row["status"]] += 1
        req = per_requirement.setdefault(row["requirement"], {s: 0 for s in STATUS_ORDER})
        req[row["status"]] += 1
    executed = len(rows) - by_status["Not Run"]
    return {
        "total": len(rows),
        "executed": executed,
        "by_status": by_status,
        "pass_rate": f"{100 * by_status['Pass'] / executed:.1f}%" if executed else "n/a",
        "failed_by_severity": {sev: sum(1 for r in rows if r["status"] == "Fail" and r.get("severity") == sev)
                               for sev in ("critical", "major", "minor", "trivial")},
        "per_requirement": per_requirement,
    }
