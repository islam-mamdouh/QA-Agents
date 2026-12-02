"""Loads workspace/config.md (a YAML block inside markdown) and fills ${ENV_VAR} values.

No credentials are needed in config.md: agents run through the Claude Code login, and tracker
tokens (only needed for `run.py fetch`) come from environment variables or the git-ignored .env.
"""
import os
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
FOLDER = ROOT / "workspace"   # config.md, stories/, knowledge/, runs/ for the system under test

FLOW_DEFAULTS = {
    "max_review_rounds": 3,
    "on_review_limit": "stop",   # stop: wait for your approval | continue: use the latest draft
    "max_fire_back": 2,
    "api_retries": 4,
    "cases_batch_size": 4,       # story requirements per test-case-writing call
    "automation_batch_size": 15, # test cases per automation-scenario call
    "report_batch_size": 40,
    "runs_dir": "runs",
    "strict_results": True,
}
INPUT_DEFAULTS = {
    "stories_dir": "stories",      # one text file per user story: stories/<STORY-ID>.md
    "knowledge_dir": "knowledge",  # *.md system knowledge given to every agent (keep it short)
    "story_max_chars": 30000,
}


AUTOMATION_DEFAULTS = {
    "projects": {},                  # name -> {project_dir, framework, base_url, layers}; see normalize_projects
    "project_dir": "",               # short form for one project (older configs)
    "framework": "selenium-java",    # short form: framework of that one project
    "base_url": "",                  # the application under test (default for every project)
    "batch_size": 5,                 # test cases per agent call
    "max_turns": 60,                 # tool turns for the writer in one call
    "review_max_turns": 25,          # tool turns for the reviewer in one call
    "command_timeout": 1800,         # seconds for one build or test run
    "branch_prefix": "qa-agents/",   # the agent works on <prefix><story-id>
}


LAYERS = ("ui", "api", "db", "mixed")
DEFAULT_LAYERS = {"selenium-java": ["ui", "mixed"], "restassured-java": ["api"], "playwright-ts": ["ui", "api", "mixed"]}


def normalize_projects(auto: dict, to_path=lambda p: p) -> dict:
    """automation.projects as {name: {project_dir, framework, base_url, layers}}.

    Each test case chosen for automation has a layer (ui, api, db, mixed) and goes to the one
    project that takes that layer. The short form (automation.project_dir + framework) becomes
    one project called "default" that takes every layer its framework can test.
    """
    projects = dict(auto.get("projects") or {})
    if not projects and auto.get("project_dir"):
        projects = {"default": {"project_dir": auto["project_dir"], "framework": auto.get("framework")}}
    owner, out = {}, {}
    for name, p in projects.items():
        p = dict(p or {})
        if not p.get("project_dir"):
            raise ConfigError(f"automation.projects.{name}.project_dir is empty")
        framework = p.get("framework") or "selenium-java"
        layers = list(p.get("layers") or DEFAULT_LAYERS.get(framework, list(LAYERS)))
        wrong = [x for x in layers if x not in LAYERS]
        if wrong:
            raise ConfigError(f"automation.projects.{name}.layers: unknown {', '.join(wrong)} (use {', '.join(LAYERS)})")
        for layer in layers:
            if layer in owner:
                raise ConfigError(f"layer '{layer}' is in two automation projects ({owner[layer]} and {name}); "
                                  "give each layer to one project")
            owner[layer] = name
        out[name] = {"project_dir": to_path(p["project_dir"]), "framework": framework,
                     "base_url": p.get("base_url") or auto.get("base_url", ""), "layers": layers}
    return out


LEARN_DEFAULTS = {
    "app_dirs": [],                      # application source code folders to study (read only)
    "api_specs": [],                     # OpenAPI / Swagger / Postman files or URLs (parsed in Python, no LLM)
    "api_max_chars": 15000,              # size limit of knowledge/api_endpoints.md
    "include_automation_project": True,  # also study every automation project (conventions for `automate`)
    "max_turns": 80,                     # tool turns for the learner in one call
    "review_max_turns": 30,
    "max_chars": 12000,                  # profile size limit per folder (it is sent with every agent call)
}


class ConfigError(Exception):
    pass


def _load_dotenv(path: Path) -> None:
    """Read KEY=VALUE lines from .env without overriding real environment variables."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def _expand_env(value):
    if isinstance(value, dict):
        return {k: _expand_env(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_expand_env(v) for v in value]
    if isinstance(value, str):
        return re.sub(r"\$\{(\w+)\}", lambda m: os.environ.get(m.group(1), ""), value)
    return value


def _in_folder(value: str) -> str:
    """Relative paths in config.md are relative to workspace/."""
    path = Path(value).expanduser()
    return str(path if path.is_absolute() else (FOLDER / path).resolve())


def load_knowledge(folder: str) -> str:
    """All *.md files in the knowledge folder (except README.md), joined, in name order."""
    path = Path(folder)
    if not path.is_dir():
        return ""
    parts = [f.read_text(encoding="utf-8").strip() for f in sorted(path.glob("*.md"))
             if f.name.lower() != "readme.md"]
    return "\n\n".join(p for p in parts if p)


def load_config() -> dict:
    path = FOLDER / "config.md"
    if not path.exists():
        raise ConfigError(f"{path} not found. Copy {FOLDER / 'config.example.md'} to config.md and fill it in.")
    _load_dotenv(FOLDER / ".env")
    _load_dotenv(ROOT / ".env")

    text = path.read_text(encoding="utf-8")
    match = re.search(r"```ya?ml\s*\n(.*?)\n```", text, re.S)
    if not match:
        raise ConfigError(f"No ```yaml block found in {path}")
    cfg = _expand_env(yaml.safe_load(match.group(1)) or {})
    if "models" not in cfg:
        raise ConfigError(f"Missing section 'models' in {path}")

    cfg["claude_code"] = {"command": "claude", "timeout_seconds": 900, **(cfg.get("claude_code") or {})}
    cfg["flow"] = {**FLOW_DEFAULTS, **(cfg.get("flow") or {})}
    cfg["flow"]["runs_dir"] = _in_folder(cfg["flow"]["runs_dir"])
    if cfg["flow"]["on_review_limit"] not in ("stop", "continue"):
        raise ConfigError("flow.on_review_limit must be 'stop' or 'continue'")
    cfg["inputs"] = {**INPUT_DEFAULTS, **(cfg.get("inputs") or {})}
    for key in ("stories_dir", "knowledge_dir"):
        cfg["inputs"][key] = _in_folder(cfg["inputs"][key])
    cfg["automation"] = {**AUTOMATION_DEFAULTS, **(cfg.get("automation") or {})}
    cfg["automation"]["projects"] = normalize_projects(cfg["automation"], _in_folder)
    cfg["tracker"] = cfg.get("tracker") or {}
    cfg["learn"] = {**LEARN_DEFAULTS, **(cfg.get("learn") or {})}
    cfg["learn"]["app_dirs"] = [_in_folder(d) for d in cfg["learn"]["app_dirs"] or []]
    cfg["learn"]["api_specs"] = [s if re.match(r"^https?://", str(s)) else _in_folder(s)
                                 for s in cfg["learn"]["api_specs"] or []]
    cfg["test_environment"] = str(cfg.get("test_environment") or "QA environment").strip()
    cfg["project_context"] = (cfg.get("project_context") or "").strip()
    cfg["knowledge"] = load_knowledge(cfg["inputs"]["knowledge_dir"])
    return cfg


def require(cfg: dict, dotted: str):
    """Return a config value or raise a clear error if it is empty."""
    node = cfg
    for part in dotted.split("."):
        node = node.get(part) if isinstance(node, dict) else None
    if node in (None, ""):
        raise ConfigError(f"'{dotted}' is empty in workspace/config.md")
    return node
