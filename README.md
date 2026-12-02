# QA Agents — an end-to-end QA team of AI agents

A multi-agent QA system that works for any business or product: it learns the project from its
code, reads user stories from Jira or Azure DevOps, designs the testing, writes and runs real
automation code in your framework, and produces the reports. Every agent's work is checked by
fixed rules in code and by a reviewer agent, and the orchestrator approves each step.

| Step | Command | What you get |
|---|---|---|
| Learn the project | `run.py learn` | `knowledge/api_endpoints.md` from your OpenAPI / Swagger / Postman files; `knowledge/project_profile.md`: roles, modules, screens, APIs, statuses, rules; how tests are written in your automation project |
| Get the story | `run.py fetch --story SHOP-12` | the story from Jira / Azure DevOps (read only), or paste it by hand |
| Design the testing | `run.py design --story SHOP-12` | story analysis, gaps for the BA, test plan, test cases (Excel), automate-or-manual decisions, Gherkin |
| Automate | `run.py automate --story SHOP-12` | real UI and API test code (Selenium + Java, REST Assured + Java, or Playwright + TypeScript) on a git branch, built and run, suspected bugs |
| Report | `run.py report --story SHOP-12` | proof of testing, bug reports, UAT summary, quality KPIs |
| Monthly | `run.py monthly` | KPIs and trends, control chart, Pareto, process audit |

```
             Application code ─┐    Automation project ─┐
                               ▼                        ▼
  learn       API definitions (OpenAPI / Swagger / Postman, plain Python) ──► knowledge/api_endpoints.md
              Project learner (read only) ⇄ Reviewer ──► knowledge/project_profile.md
                                                         (both read by every agent below)
  fetch       Jira / Azure DevOps (read only) ──► stories/<ID>.md   (or paste it by hand)

  design      Orchestrator ──► Story analysis ⇄ Reviewer    requirements, risk, regression, gaps
                          ──► Test plan      ⇄ Reviewer    order, environments, entry/exit criteria
                          ──► Test cases     ⇄ Reviewer    per batch of requirements + regression
                          ──► Automation     ⇄ Reviewer    automate or manual, layer, Gherkin
                          ──► test_cases.xlsx  automation_scenarios.feature  story_analysis.md  gaps

  automate    Orchestrator ──► UI cases -> UI project, API cases -> API project (git branch qa-agents/<id> in each)
                          ──► Automation engineer (reads, writes test code, runs build + tests)
                              ⇄ fixed checks: coverage · only test folders · compiles · tests run
                              ⇄ Reviewer (read only)  ──► commit per batch ──► automation_report.md

              ── you: send the gaps to the BA/dev, run the manual cases, fill results.csv ──

  report      Orchestrator ──► Report rows ──► UAT summary
                          ──► pot.xlsx  bug_reports.md  uat_summary.md  quality.md
  monthly     all story runs + escaped defects ──► monthly_report.md  monthly.xlsx
```

Main agents run on Opus, reviewers on Sonnet, all through the Claude Code CLI with your Claude
login (no API key). The product is described in `workspace/config.md` (`project_context`) and in
`workspace/knowledge/` (written by `learn` and by you). To use it for another product, change
those; the code and the prompts stay the same.

**Approval gate.** The orchestrator approves a step only when its validator passes (fixed checks
in code, e.g. every requirement has test cases) **and** the reviewer finds no **major** issues.
If major issues are still open after `max_review_rounds`, the run pauses (`on_review_limit: stop`,
the default) and writes `approval_needed.md` with the open issues. You decide:
`python3 run.py approve` accepts the latest draft (the issues are kept as "Reviewer notes"),
`python3 run.py resume` gives the author `max_review_rounds` more rounds.
With `on_review_limit: continue` the latest draft is used without asking.

Quality practices built in: QA before QC (story review and gap log before development finishes),
risk-based testing, requirements traceability (ISO 9001, plan-do-check-act), error-proofing of
results and bug reports (Poka-Yoke), Pareto by module and root cause, root cause analysis
(5 Whys, fishbone categories), control chart of defects per build, Lean waste, and a monthly
internal process audit (ISO 19011).

## Rules this tool follows

- Tracker access is read only: `fetch` reads a story from Jira or Azure DevOps; nothing is ever
  written back. Test cases, bugs and evidence are entered into the tracker by hand from the
  generated files. Tracker tokens live only in the git-ignored `.env` file.
- Deliverables are in English. Unclear business rules become questions for the BA / product owner,
  the dev team or the documentation, never guesses.
- No credentials anywhere (config, docs, test cases, bug reports). Accounts are named by role,
  with "credentials: see team chat".
- Story files and system knowledge often describe company systems, so they are git-ignored and
  stay on your machine.

## Setup

The agents run through the **Claude Code CLI** with your Claude login. No API key is needed.

```bash
claude            # then type /login once and follow the steps
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp workspace/config.example.md workspace/config.md   # then describe your product in it
python3 run.py check     # tests the config, the Claude Code login and the stories folder
```

To read stories from Jira or Azure DevOps: set `tracker` in `workspace/config.md`, then
`cp .env.example .env` and add your token there (read-only scope is enough).

Recommended: let the agents learn the project with `python3 run.py learn`.

- **API definitions** (`learn.api_specs`: OpenAPI 3, Swagger 2 or Postman collection files or URLs)
  are read in plain Python, no tokens used, into `workspace/knowledge/api_endpoints.md`: every
  endpoint with method, path, auth, parameters, request fields with their rules (required, type,
  enum, min / max, length, pattern) and response codes. The test case writer then designs API
  cases against the real endpoints, and the reviewer flags invented ones.
- **Code** (`learn.app_dirs` and/or the projects in `automation.projects`): a read-only learner agent studies
  each folder (roles, modules, screens, APIs, data and statuses, business rules, integrations; for
  the automation project: framework, run command, base test, page objects, conventions), a
  reviewer checks the facts against the files, and the result is written to
  `workspace/knowledge/project_profile.md`. Read it and correct anything wrong.

You can also add your own short system-knowledge notes (screens, APIs, DB tables and status
codes) in `workspace/knowledge/*.md`. Every agent reads them.

```
workspace/
  config.md       your settings and product description (git-ignored)
  stories/        one <STORY-ID>.md per user story (git-ignored)
  knowledge/      system knowledge for the agents (git-ignored)
  runs/           one folder per story run (git-ignored)
  monthly/        monthly reports (git-ignored)
  escaped_defects.csv   defects found after release (git-ignored)
```

## Usage

| Command | What it does |
|---------|--------------|
| `python3 run.py learn` | Studies the application code and the automation project (read only) and writes `knowledge/project_profile.md` for every agent |
| `python3 run.py fetch --story SHOP-12` | Reads the story from Jira or Azure DevOps (`tracker` in `config.md`) into `stories/SHOP-12.md` |
| `python3 run.py design --story US-1234` | New run for `stories/US-1234.md`: story analysis, test plan, test cases, automation scenarios |
| `python3 run.py design --story US-1234 --file path/to/story.md` | Same, reading the story from another file |
| `python3 run.py automate --story US-1234 [--project api]` | Writes automation code for the cases chosen in design: UI cases in the UI project, API cases in the API project, each on a new branch; builds and runs it |
| `python3 run.py report --story US-1234` | Reads your `results.csv` and writes POT, bug reports, UAT summary, quality report |
| `python3 run.py resume --story US-1234` | Continues a stopped or failed run from its last checkpoint (on a paused review loop: gives the author more rounds) |
| `python3 run.py approve --story US-1234` | Accepts the draft a paused review loop is waiting on, then continues |
| `python3 run.py status --story US-1234` | Steps, review rounds, token usage, incident count |
| `python3 run.py monthly` | Monthly quality report for the current month (`--month 2026-11` for another) |

`--story` picks the latest run of that story; `--run <run-id>` picks a specific run; with neither,
the latest run is used. `--results <file>` reads results from another CSV.

### API test cases
A case checked through an API carries an `api` block, shown in the **API Request** column of
`test_cases.xlsx`: method and endpoint, auth (role or none), request parameters and body,
expected status code and response checks. For each endpoint in scope the writer covers the success
case, missing required fields, invalid types / formats / enum values, limits, 401, 403, 404 and
409 where they apply. A validator rejects API cases without a real method, a path, a numeric
status code or concrete response checks. These cases get layer `api` and are automated with
`restassured-java` or `playwright-ts`.

### After design
- `test_cases.xlsx` - sheet **Test Cases** has the usual test-case fields: Test ID, Summary, Module,
  System, Preconditions, Test Steps, Test Data, Expected Result (with UI / API / DB checks), Type
  (positive / negative / boundary), Priority. Enter or import them into your test management tool.
  Other sheets: Traceability, Gaps for BA-Dev, Exploratory Charters, and **Automation** (one row per
  case: automate yes/no, layer api/ui/db/mixed, automation priority, reason, Gherkin scenario).
- `automation_scenarios.feature` - every case chosen for automation as a Gherkin scenario, tagged
  with its test case ID, layer and priority (data-driven cases become a Scenario Outline with
  Examples). Cases kept manual are listed at the end with the reason. Implement the steps in any
  framework (Cucumber, Behave, Playwright, Selenium, REST Assured...).
- `story_analysis.md` - flow steps and systems touched, requirements with risk, regression areas,
  gaps, exploratory charters, test data. `test_plan.md` - the plan.
- `requirement_gaps.csv` - send the gaps to the BA/dev team, then record each answer and set
  `status` to `open`, `answered` or `closed`. Answers are kept if design runs again.

### Recording results (`runs/<run-id>/results.csv`)
Open it in Excel and save as CSV. For each test case:

| Column | What to write |
|---|---|
| `status` | Pass, Fail, Blocked, Skipped (empty = Not Run) |
| `actual_result` | what happened, in your own words (the report agent rewrites it) |
| `evidence` | screenshot file name(s) for the POT - required for Pass and Fail |
| `reference_numbers` | record / order / transaction / request IDs created in the test |
| `bug_id` | bug key in your tracker - required for Fail |
| `severity` | optional: critical, major, minor, trivial (otherwise the agent proposes one) |
| `root_cause` | required for Fail: requirements, code, environment, data, test, people |
| `bug_status` | when known: open, fixed, rejected, reopened (for rejection and reopen rates) |
| `build` | build / version tested (for the control chart per build) |
| `notes` | anything else; why a case is Blocked |

Error-proofing: with `strict_results: true` the report stops and lists every row that misses a
required field. You can edit the file and run `report` again; the report is regenerated.

### After report
- `pot.xlsx` - POT: one row per test case with result, actual result, screenshot reference,
  reference numbers, bug ID and build; plus Traceability and Summary sheets.
- `bug_reports.md` - one report per failed case with title, environment, preconditions, steps,
  expected, actual, evidence reference, severity and priority; critical bugs get a 5 Whys block.
- `uat_summary.md` - one page for the UAT / review meeting: what changed, how it was tested,
  results, exit criteria, open bugs, open questions, recommendation.
- `quality.md` - KPIs, Pareto by module and root cause, severity, traceability matrix.

## Automation scripts

`python3 run.py automate --story US-1234` turns the cases chosen for automation into real test code
in **your own automation projects** (`automation.projects` in `config.md`), for example a UI project
and an API project. Each case has a layer (ui, api, db, mixed) and goes to the one project that
takes that layer; `--project api` runs one project only. Each project gets its own branch, commits
and section in `automation_report.md`. Cases whose layer no project takes are listed in the report.

```yaml
automation:
  projects:
    ui:  {project_dir: /work/shop-ui-tests,  framework: selenium-java,    base_url: https://qa.example.com,     layers: [ui, mixed]}
    api: {project_dir: /work/shop-api-tests, framework: restassured-java, base_url: https://qa-api.example.com, layers: [api]}
```

Supported frameworks:

| `framework` | Stack | Agent may change | Build check | Test run |
|---|---|---|---|---|
| `selenium-java` | Selenium WebDriver + Java + TestNG + Maven (UI) | `src/test/` | `mvn test-compile` | `mvn test -Dtest=...` (Surefire reports) |
| `restassured-java` | REST Assured + Java + TestNG + Maven (API) | `src/test/` | `mvn test-compile` | `mvn test -Dtest=...` (Surefire reports) |
| `playwright-ts` | Playwright Test + TypeScript (UI and API) | `tests/`, `e2e/`, `pages/`, `fixtures/`, `test-data/` | `npx playwright test --list` | `npx playwright test <specs>` (JUnit reporter) |

Build and report output (`target/`, `test-results/`, ...) is ignored by the checks and never committed.

```
Orchestrator ──► route each case by layer: ui / mixed -> UI project, api -> API project
            ──► per project: git branch qa-agents/<story-id> (the working tree must be clean)
            ──► per batch of cases:
                  Writer (Opus, tools: read, write test files, the framework's build / test commands)
                    studies the project (base test, page objects, config, naming) and writes the tests
                  Fixed checks (run by the orchestrator, not the agent):
                    every case has a test or a reason  ·  only test folders changed  ·  code compiles
                    ·  the new tests run  ·  every failing test is reported as a suspected product bug
                  Reviewer (Sonnet, tools: read only) checks assertions, waits, reuse, conventions
                  Approved batch ──► git commit
            ──► automation_report.md: tests, last run, suspected bugs, cases not automated, files
```

- A failing test is never hidden: the agent either fixes its code or keeps the test and reports
  a **suspected bug** with the reason. Verify suspected bugs manually before raising them.
- The agent cannot change your build file, dependencies, CI or application code, and cannot run
  any command except the build and test commands of the framework.
- Review the result like any pull request, in each project: `git -C <project_dir> log -p qa-agents/<story-id>`.
  To throw it away: switch back to your branch and delete `qa-agents/<story-id>`.
- New framework: add one `Framework` entry in `qa_flow/frameworks.py` (editable and generated
  folders, build and run commands, JUnit XML report folder, how tests are named).

## Monthly quality report

```bash
python3 run.py monthly                  # current month
python3 run.py monthly --month 2026-11
```

Defects found after release (UAT or production) go in `workspace/escaped_defects.csv`
(created empty the first time) with `root_cause` and `five_whys` (`why1 > why2 > ... > root cause`,
see `templates/rca_5_whys.md`). The report (`workspace/monthly/<month>/`) contains KPIs with
last month's value (defect leakage, detection effectiveness, rejection and reopen rates,
requirements coverage, execution and pass rate, POT evidence), a control chart of defects per build,
Pareto by module and root cause, escaped defects and an automatic process audit. Use
`templates/monthly_audit_checklist.md` for the manual part of the audit.

## Run folder

```
workspace/runs/<YYYYMMDD-HHMMSS>-<STORY-ID>/
  story_analysis.md  test_plan.md  test_cases.xlsx  automation_scenarios.feature
  requirement_gaps.csv  results.csv  pot.xlsx  bug_reports.md  uat_summary.md  quality.md
  approval_needed.md  only while a review loop waits for your decision
  incidents.md      retries, fire-backs, review limits, approvals, failures
  state.json        checkpoint: step status, review round, token usage per model
  artifacts/        JSON output of every step
```

## Reliability

- **Checkpoints / failover**: every step and every review round is saved (atomic writes).
  After a crash, `Ctrl+C` or an error, `resume` continues from the exact point - finished
  steps and rounds are never paid for twice.
- **Retries**: temporary Claude Code errors and timeouts are retried with exponential backoff
  (`api_retries`).
- **Claude usage limit / not logged in**: the run stops with a clear message instead of retrying.
  Log in (`claude`, then /login) or wait for the limit to reset, then `resume`.
- **Fire-back**: if an agent's reply is not valid JSON or misses required content (a requirement
  without test cases, a case without expected result...), its reply is sent back with the problem
  to fix (`max_fire_back`).
- **Incidents**: one table per run in `incidents.md`; failures also write `last_error.txt`.

## Token savings

- Story intake, IDs, statistics, traceability, KPIs, POT, bug reports and Excel files are plain Python.
- Agents receive compact JSON and only what they need (the test plan gets scenario titles, not the
  full analysis; test cases are written per batch of requirements).
- A revision gets the input + its last output + reviewer issues, not the whole history.
- Each agent call runs `claude -p` with the agent's own system prompt and no tools, MCP servers,
  settings or CLAUDE.md. A step that must look at or change project files gets a **toolset**
  (`qa_flow/llm.py`): only the tools it needs, a working folder and an allow-list of commands
  (`read_only` = Read/Grep/Glob; `code_writer` = also Write/Edit and the listed commands), plus a
  turn limit. Anything not allowed is refused, so no free shell access. Repeated system prompts are cached by Claude Code.
- Only failed, blocked or annotated result rows go to the report agent.

## Editing

| To change | Edit |
|-----------|------|
| The product under test | `workspace/config.md` (`project_context`) and `workspace/knowledge/*.md` |
| What an agent does | `prompts/<agent>.md` |
| How cases are chosen for automation and written in Gherkin | `prompts/automation_scenarios.md` |
| Rules every agent follows | `prompts/project_rules.md` |
| What a reviewer checks | `prompts/review_<stage>.md` (shared rules: `reviewer_base.md`) |
| Models, batch sizes, rounds, retries | `workspace/config.md` |
| Step order / flow and validators | `qa_flow/orchestrator.py` |
| How the automation agent writes and fixes code | `prompts/automation_scripts.md`, `prompts/review_scripts.md` |
| Supported automation frameworks (build / run commands) | `qa_flow/frameworks.py` |
| Excel columns and style | `qa_flow/excel.py` |
| Markdown and Gherkin outputs (analysis, bug reports, UAT summary, .feature) | `qa_flow/render.py` |
| Results columns, root causes, bug statuses | `qa_flow/results.py` |
| KPIs and Pareto | `qa_flow/quality.py` |
| Traceability matrix and gaps | `qa_flow/traceability.py` |
| Monthly report and process audit | `qa_flow/monthly.py`, `prompts/monthly_summary.md` |
| Bug report, 5 Whys and audit templates | `templates/` |

If you change a prompt's JSON output format, update the matching `check_*` validator in
`orchestrator.py` and the rendering in `render.py` / `excel.py`.

## Tests

```bash
python3 -m unittest discover -s tests -t .
```

Covers configuration, story intake, automation scenarios (validator and Gherkin), results checks, risk, KPIs, Pareto, traceability, Excel output,
monthly report, Claude Code calls (mocked) and a full user-story design-to-report run with fake
agents, and Jira / Azure DevOps intake with mocked HTTP. No network, Claude login or tracker access is needed.
