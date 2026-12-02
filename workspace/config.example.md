# QA Agents — configuration

Copy this file to `config.md` in the same folder and edit the YAML block below.
`config.md` is git-ignored. No credentials may be written here: agents run through your Claude
Code login, and the tracker token for `run.py fetch` goes in the git-ignored `.env` file
(`JIRA_EMAIL` + `JIRA_API_TOKEN`, or `AZURE_DEVOPS_PAT`).

Relative paths are relative to this folder (`workspace/`).

```yaml
# Agents run through the Claude Code CLI with your Claude login (subscription), no API key.
# Log in once: run `claude`, then /login. Check with: python3 run.py check
claude_code:
  command: claude               # path to the Claude Code CLI if it is not on PATH
  timeout_seconds: 900          # max time for one agent call

models:
  main: claude-opus-5-5         # story analysis, test plan, test cases, report rows, UAT summary
  reviewer: claude-sonnet-5-5   # all reviewers
  max_tokens: 16000             # max output tokens per call

inputs:
  stories_dir: stories          # one file per user story: stories/<STORY-ID>.md
  knowledge_dir: knowledge      # *.md system knowledge given to every agent (git-ignored, keep it short)
  story_max_chars: 30000        # longer story text is trimmed (an incident is logged)

# Optional: `python3 run.py learn` studies code folders (read only) and writes
# knowledge/project_profile.md, so every agent knows the real modules, screens, APIs, rules and
# (for the automation project) how tests are written there.
learn:
  app_dirs: []                  # application source code folders, e.g. [/Users/me/work/shop-app]
  api_specs: []                 # OpenAPI / Swagger / Postman files or URLs, e.g. [https://api.example.com/v3/api-docs]
  api_max_chars: 15000          # size limit of knowledge/api_endpoints.md
  include_automation_project: true   # also study the automation projects
  max_turns: 80                 # tool turns for the learner in one call
  review_max_turns: 30
  max_chars: 12000              # size limit of each folder's profile (it is sent with every call)

# Optional: read stories with `python3 run.py fetch --story <ID>` (read only, nothing is written back).
# Leave `type` empty to paste stories by hand.
tracker:
  type: ""                      # jira | azure_devops | "" (paste by hand)
  # Jira
  base_url: ""                  # e.g. https://your-team.atlassian.net
  deployment: cloud             # cloud (JIRA_EMAIL + JIRA_API_TOKEN) | server (JIRA_API_TOKEN as Bearer)
  acceptance_criteria_field: "" # custom field id if your Jira has one, e.g. customfield_10035
  # Azure DevOps (base_url defaults to https://dev.azure.com)
  organization: ""
  project: ""
  include_comments: true

# Automation scripts (`python3 run.py automate`): the agent writes test code into your own
# automation projects, on a new git branch, then builds and runs it. Optional.
# Each case chosen for automation has a layer (ui, api, db, mixed) and goes to the one project that
# takes that layer. Run one project only with: python3 run.py automate --story <ID> --project api
automation:
  projects:
    ui:
      project_dir: ""           # e.g. /Users/me/work/shop-ui-tests (a git repository, committed)
      framework: selenium-java  # selenium-java | restassured-java | playwright-ts
      base_url: ""              # e.g. https://qa.example.com
      layers: [ui, mixed]       # default for selenium-java
    api:
      project_dir: ""           # e.g. /Users/me/work/shop-api-tests
      framework: restassured-java
      base_url: ""              # e.g. https://qa-api.example.com
      layers: [api]             # default for restassured-java
  # Delete a project you do not have. With only one project you can also write:
  #   project_dir: /path   framework: playwright-ts   (it takes every layer its framework can test)
  batch_size: 5                 # test cases per agent call
  max_turns: 60                 # tool turns the writer may use in one call
  review_max_turns: 25          # tool turns the reviewer may use in one call
  command_timeout: 1800         # seconds for one build or test run
  branch_prefix: qa-agents/     # the agent works on qa-agents/<story-id> in each project

# Shown in bug reports and the POT. Name only; never put credentials here.
test_environment: QA environment

flow:
  max_review_rounds: 3        # reviewer loop exit: no major issues, or this many rounds
  on_review_limit: stop       # major issues still open after the last round: stop = wait for
                              # `run.py approve` or `run.py resume`; continue = use the latest draft
  max_fire_back: 2            # times an agent is asked to fix an unusable reply
  api_retries: 4              # retries for temporary Claude Code errors
  cases_batch_size: 4         # story requirements per test-case-writing call
  automation_batch_size: 15   # test cases per automation-scenario call
  report_batch_size: 40       # result rows per report call
  runs_dir: runs
  strict_results: true        # error-proofing: executed cases need evidence; Fail needs actual_result, bug_id, root_cause

# Describe the system under test in a few lines. It is given to every agent with every call,
# so keep it brief. Put details (screens, APIs, DB tables, status codes) in knowledge/*.md.
# Replace this example with your own product.
project_context: |
  Example: an HR self-service web and mobile app. Employees submit leave and expense requests,
  managers approve or reject them, and HR manages balances and policies. Integrates with the
  payroll system and sends email and push notifications.
  Users: employees, managers, HR admins. Wrong balances, wrong approvals, wrong payroll data
  and access to other people's data are business critical.
```
