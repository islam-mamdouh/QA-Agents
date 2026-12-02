#!/usr/bin/env python3
"""QA Agents - multi-agent QA system - command line.

One run = one user story in workspace/stories/<STORY-ID>.md: paste the story text into it, or let
`fetch` read it from Jira or Azure DevOps (read only; nothing is written back to the tracker).

  python3 run.py check                               test config and the Claude Code login
  python3 run.py learn                               study the app code / automation project (read only) and
                                                     write workspace/knowledge/project_profile.md
  python3 run.py fetch --story STORY-ID              read the story from Jira / Azure DevOps into stories/
  python3 run.py design --story STORY-ID [--file F]  story analysis -> test plan -> test cases
  python3 run.py resume [--run ID | --story ID]      continue a stopped run from its last checkpoint
  python3 run.py approve [--run ID | --story ID]     accept the draft a paused review loop is waiting on, then continue
  python3 run.py automate [--run ID | --story ID] [--project NAME]
                                                     write and run automation code for the cases chosen in
                                                     design: UI cases in the UI project, API cases in the API
                                                     project (automation.projects), each on a new branch
  python3 run.py report [--run ID | --story ID] [--results FILE]
                                                     results -> POT, bug reports, UAT summary, quality
  python3 run.py status [--run ID | --story ID]      show steps, review rounds, tokens and incidents
  python3 run.py monthly [--month YYYY-MM]           monthly quality report: KPIs and trend, defect
                                                     leakage, control chart per build, Pareto, audit

Without --run or --story, the latest run is used. Everything lives in workspace/.
"""
import argparse
import os
import sys
import traceback
from pathlib import Path

from qa_flow import gitrepo
from qa_flow.config import ConfigError, load_config
from qa_flow.frameworks import get_framework
from qa_flow.intake import IntakeError, story_path
from qa_flow.llm import LLM
from qa_flow.orchestrator import ApprovalNeeded, Orchestrator, WorkflowError
from qa_flow.store import RunStore
from qa_flow.trackers import TrackerError, fetch_story, story_markdown


def cmd_check(cfg: dict) -> None:
    def check(name, fn):
        try:
            result = fn()
            print(f"  OK    {name}" + (f": {result}" if isinstance(result, str) else ""))
        except Exception as error:  # noqa: BLE001 - report any problem
            print(f"  FAIL  {name}: {str(error)[:200]}")

    # One tiny real call per model through Claude Code, using your Claude login.
    # Its usage and incidents are kept in a separate "_checks" folder, not in a real run.
    llm = LLM(cfg, RunStore(Path(cfg["flow"]["runs_dir"]) / "_checks"))
    for role in ("main", "reviewer"):
        model = cfg["models"][role]
        check(f"Claude Code, {role} model ({model})",
              lambda: llm.ask_json(model, 'Reply with ONLY this JSON: {"ok":true}', "ping", "check"))

    def stories():
        folder = Path(cfg["inputs"]["stories_dir"])
        if not folder.is_dir():
            raise FileNotFoundError(f"{folder} does not exist; create it and add one <STORY-ID>.md per story")
        return f"{len([f for f in folder.glob('*.md') if f.name.lower() != 'readme.md'])} story file(s) in {folder}"
    check("Stories folder", stories)
    check("System knowledge", lambda: f"{len(cfg['knowledge'])} characters loaded from {cfg['inputs']['knowledge_dir']}"
          if cfg["knowledge"] else "none (optional: add *.md files to the knowledge folder)")

    def tracker():
        kind = cfg["tracker"].get("type")
        if not kind:
            return "none (stories are pasted by hand)"
        names = {"jira": ["JIRA_API_TOKEN"] + (["JIRA_EMAIL"] if cfg["tracker"].get("deployment", "cloud") == "cloud" else []),
                 "azure_devops": ["AZURE_DEVOPS_PAT"]}.get(kind)
        if names is None:
            raise ValueError(f"unknown tracker.type '{kind}' (jira or azure_devops)")
        missing = [n for n in names if not os.environ.get(n)]
        if missing:
            raise ValueError(f"{', '.join(missing)} not set in .env")
        return f"{kind}, token found (not tested; run fetch to test it)"
    check("Tracker", tracker)

    def automation_project(name, project):
        def check_it():
            fw = get_framework(project["framework"])
            folder = project["project_dir"]
            branch = gitrepo.git(folder, "rev-parse", "--abbrev-ref", "HEAD").strip()
            dirty = [f for f in gitrepo.changed_files(folder) if not fw.is_generated(f)]
            state = f"{len(dirty)} uncommitted change(s): commit them before automate" if dirty else "clean"
            return f"{fw.name} at {folder} (layers {', '.join(project['layers'])}), branch {branch}, {state}"
        return check_it
    projects = cfg["automation"]["projects"]
    if not projects:
        check("Automation projects", lambda: "none (optional: set automation.projects for run.py automate)")
    for name, project in projects.items():
        check(f"Automation project '{name}'", automation_project(name, project))
    check("Learn sources", lambda: ", ".join(cfg["learn"]["app_dirs"] + cfg["learn"]["api_specs"])
          or "none (optional: set learn.app_dirs and / or learn.api_specs)")


def learn_store(runs_dir: str) -> RunStore:
    """learn runs live in runs/_learn/ (not counted as story runs). An unfinished one is continued."""
    folder = Path(runs_dir) / "_learn"
    try:
        latest = RunStore.open(folder)
        if latest.state.get("status") != "done":
            return latest
    except FileNotFoundError:
        pass
    return RunStore.create(folder, "learn")


def run_safely(store: RunStore, work, again: str) -> int:
    """Run one command with the same pause / stop / failure handling as the story commands."""
    try:
        work()
        return 0
    except ApprovalNeeded as waiting:
        print(f"\nPaused at {waiting}. Read: {store.dir / 'approval_needed.md'}"
              f"\n  Accept the latest draft: python3 run.py approve --run {store.dir.relative_to(store.dir.parent.parent)}"
              f"\n  Or give more rounds:    {again}")
        return 3
    except KeyboardInterrupt:
        store.set(status="stopped")
        print(f"\nStopped. Continue with: {again}")
        return 130
    except Exception as error:  # noqa: BLE001
        step = store.state.get("current_step") or store.state.get("phase")
        store.set(status="failed", last_error=f"{type(error).__name__}: {error}")
        store.incidents.log(step, "failure", f"{type(error).__name__}: {error}", "run stopped; fix and run again")
        (store.dir / "last_error.txt").write_text(traceback.format_exc(), encoding="utf-8")
        print(f"\nFailed at {step}: {error}\nDetails: {store.dir / 'last_error.txt'}\nFix the cause, then: {again}")
        return 1


def cmd_fetch(cfg: dict, story_id: str | None) -> int:
    if not story_id:
        print("fetch needs --story, e.g. python3 run.py fetch --story SHOP-123")
        return 2
    try:
        path = story_path(cfg["inputs"]["stories_dir"], story_id)
        story = fetch_story(cfg["tracker"], story_id)
    except (IntakeError, TrackerError) as error:
        print(error)
        return 2
    path.parent.mkdir(parents=True, exist_ok=True)
    existed = path.exists()
    path.write_text(story_markdown(story), encoding="utf-8")
    print(f"{'Updated' if existed else 'Saved'} {path}: {story['title']}"
          f"\nCheck it, add anything missing (business rules from chat or meetings), then run:"
          f"\n  python3 run.py design --story {story_id}")
    return 0


def cmd_status(store: RunStore) -> None:
    s = store.state
    print(f"Run {s['run_id']}  story={s.get('story')}  phase={s['phase']}  status={s['status']}  "
          f"current step={s.get('current_step')}")
    if s.get("last_error"):
        print(f"Last error: {s['last_error']}")
    for key, step in s["steps"].items():
        extra = f" round={step['round']} {step.get('phase')}" if "round" in step else ""
        print(f"  {key:<24} {step.get('status'):<8}{extra}")
    for model, u in s["usage"].items():
        print(f"  {model}: calls={u.get('calls', 0)} input={u.get('input', 0)} cache_write={u.get('cache_write', 0)} "
              f"cache_read={u.get('cache_read', 0)} output={u.get('output', 0)} "
              f"(API-equivalent cost ${u.get('cost_usd', 0)}, not billed on a subscription)")
    print(f"  incidents: {store.incidents.count()} (see {store.incidents.path})")


def cmd_monthly(cfg: dict, month: str | None) -> int:
    from qa_flow.monthly import build_monthly
    try:
        out = build_monthly(cfg, month)
    except ValueError as error:
        print(f"Monthly report error: {error}")
        return 2
    if not out["runs"]:
        print(f"No finished story reports in {out['month']}.")
    print(f"Monthly report {out['month']} ({out['runs']} story runs): {out['report']}\nExcel: {out['excel']}")
    print(f"Add defects found after release (with root cause and 5 Whys) to: {out['escaped_file']}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["check", "learn", "fetch", "design", "resume", "approve", "automate", "report", "status", "monthly"])
    parser.add_argument("--story", help="user story id, e.g. US-1234 (design: required; other commands: its latest run)")
    parser.add_argument("--file", help="design only: story text file; default: workspace/stories/<STORY-ID>.md")
    parser.add_argument("--run", help="run id (folder name in workspace/runs/); default: latest")
    parser.add_argument("--project", help="automate only: one automation project by name (e.g. ui or api); default: all")
    parser.add_argument("--month", help="monthly only: YYYY-MM; default: the current month")
    parser.add_argument("--results", help="report only: results file; default: runs/<id>/results.csv")
    args = parser.parse_args()

    try:
        cfg = load_config()
    except ConfigError as error:
        print(f"Config error: {error}")
        return 2

    if args.command == "check":
        cmd_check(cfg)
        return 0
    if args.command == "monthly":
        return cmd_monthly(cfg, args.month)

    if args.command == "fetch":
        return cmd_fetch(cfg, args.story)

    runs_dir = cfg["flow"]["runs_dir"]
    if args.command == "learn":
        store = learn_store(runs_dir)
        print(f"Run {store.dir}")
        return run_safely(store, lambda: Orchestrator(cfg, store).learn(), "python3 run.py learn")
    try:
        if args.command == "design":
            if not args.story:
                print("design needs --story, e.g. python3 run.py design --story US-1234")
                return 2
            path = Path(args.file) if args.file else story_path(cfg["inputs"]["stories_dir"], args.story)
            if not path.exists():
                print(f"Story file not found: {path}\nCopy the user story text into it, then run again.")
                return 2
            store = RunStore.create(runs_dir, args.story)
        else:
            store = RunStore.open(runs_dir, args.run, args.story)
    except (FileNotFoundError, IntakeError) as error:
        print(error)
        return 2
    if args.command == "status":
        cmd_status(store)
        return 0

    print(f"Run {store.dir.name}")
    orchestrator = Orchestrator(cfg, store)
    if args.command == "approve":
        try:
            step = orchestrator.approve()
        except WorkflowError as error:
            print(error)
            return 2
        print(f"{step} approved. Continuing the run.")
    try:
        if args.command == "design":
            store.set(story_file=args.file)
            orchestrator.design(args.story, args.file)
        elif args.command == "report":
            orchestrator.report(args.results)
        elif args.command == "automate":
            orchestrator.automate(args.project)
        else:  # resume / approve: continue whatever phase was running
            if store.state["phase"] == "learn":
                orchestrator.learn()
            elif store.state["phase"] == "automate":
                orchestrator.automate()
            elif store.state["phase"] == "report":
                orchestrator.report(store.state.get("results_file"))
            elif store.state["status"] == "waiting_for_results":
                print("Design is finished. Run the test cases, fill in results.csv, then run: "
                      f"python3 run.py report --run {store.dir.name}")
            else:
                orchestrator.design(store.state["story"], store.state.get("story_file"))
        return 0
    except ApprovalNeeded as waiting:
        print(f"\nPaused at {waiting}: the reviewer still has major issues after the last review round."
              f"\n  Read: {store.dir / 'approval_needed.md'}"
              f"\n  Accept the latest draft:  python3 run.py approve --run {store.dir.name}"
              f"\n  Give the author more rounds: python3 run.py resume --run {store.dir.name}")
        return 3
    except KeyboardInterrupt:
        store.set(status="stopped")
        print(f"\nStopped. Continue with: python3 run.py resume --run {store.dir.name}")
        return 130
    except Exception as error:  # noqa: BLE001 - every failure becomes an incident + resume hint
        step = store.state.get("current_step") or store.state["phase"]
        store.set(status="failed", last_error=f"{type(error).__name__}: {error}")
        store.incidents.log(step, "failure", f"{type(error).__name__}: {error}", "run stopped; fix and resume")
        (store.dir / "last_error.txt").write_text(traceback.format_exc(), encoding="utf-8")
        print(f"\nFailed at {step}. Details: {store.dir / 'last_error.txt'}"
              f"\nFix the cause, then: python3 run.py resume --run {store.dir.name}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
