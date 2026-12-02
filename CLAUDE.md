# Instructions for Claude Code

This project is a Python 3 multi-agent QA system (learn the project, fetch stories, design tests,
write and run automation code, report) that works for any business or product.
One story run = one user story. See README.md for the full picture.
The product under test is described in `workspace/config.md` (`project_context`) and
`workspace/knowledge/*.md`; settings, story files and runs also live in `workspace/`.

## Hard rules
- Tracker access is read only. `python3 run.py fetch` reads a story from Jira or Azure DevOps
  into `workspace/stories/<STORY-ID>.md` (qa_flow/trackers.py). Never add code that writes to a
  tracker (issues, comments, test cases, status changes); test cases, bugs and evidence are
  entered into the tracker by hand from the generated files. Tracker tokens come only from
  environment variables / `.env`, never from config.md, code or logs.
- Keep the code and prompts business-neutral: product-specific knowledge belongs only in
  `workspace/config.md` and `workspace/knowledge/`, never in code, prompts or templates.
- Never store passwords or credentials in code, config, docs, prompts, test cases or outputs;
  refer to "team chat" instead. Never print, log or commit `config.md`, `.env`, `stories/` or
  `knowledge/` (company documents and internal system details).
- Everything in the repository and every deliverable (test cases, bug reports, POT, UAT summaries,
  code, comments, prompts, docs, commit messages) is in English.

## Running it
- Activate the venv first: `source .venv/bin/activate`.
- New story: make sure `workspace/stories/<STORY-ID>.md` exists, then
  `python3 run.py design --story <STORY-ID>`.
- Other commands: `python3 run.py check | resume | report | status [--story <STORY-ID> | --run <id>]`.
- `design` and `report` can take several minutes; run them in the background and report progress
  from their output.
- After a failure: read `workspace/runs/<id>/incidents.md` and `last_error.txt`, explain the cause,
  fix it if it is in config or code, then run `python3 run.py resume --run <id>`.
  Never delete a run folder or `state.json` to "fix" a run: that throws away paid work.
- If a run pauses with `approval_needed.md`, show the user the open issues and let them decide:
  `python3 run.py approve --run <id>` (accept the latest draft) or `python3 run.py resume --run <id>`
  (more review rounds). Never approve on the user's behalf.
- `design` also writes `automation_scenarios.feature` (Gherkin for the cases worth automating) and
  an Automation sheet in `test_cases.xlsx`.
- After `design` finishes, stop and tell the user to: send the gaps in `requirement_gaps.csv` to the
  BA/dev team, enter `test_cases.xlsx` into the test management tool, run the cases and fill
  `results.csv` (evidence for every executed case; actual_result, bug_id and root_cause for every Fail).
  Run `report` only when the user says the results are ready.
- Project knowledge: `python3 run.py learn` (needs `learn.api_specs`, `learn.app_dirs` and/or
  `automation.projects`). It writes `workspace/knowledge/api_endpoints.md` (from API
  definitions, no LLM) and `workspace/knowledge/project_profile.md`; ask the user to read and correct them.
  An unfinished learn run is continued by running `learn` again.
- Automation code: `python3 run.py automate --story <STORY-ID> [--project <name>]` (needs
  `automation.projects` in config.md, for example `ui` and `api`, each a git repository with a
  clean working tree). Cases are routed to projects by layer. It can take a long time; run it in the
  background. Never merge or delete the `qa-agents/<story-id>` branch for the user; tell them to
  review it and to verify every suspected bug in `automation_report.md` manually.
- Monthly report: `python3 run.py monthly [--month YYYY-MM]`. Defects found after release go in
  `workspace/escaped_defects.csv` with a root cause and a 5 Whys analysis.

## Code rules
- Run the tests after every code change: `python3 -m unittest discover -s tests -t .`
  Add or update a test for every behaviour you change.
- Keep the code simple and readable; prefer editing a prompt file over adding code.
- When changing an agent's JSON output format, update its validator in `qa_flow/orchestrator.py`
  and its rendering in `qa_flow/render.py` / `qa_flow/excel.py`.
