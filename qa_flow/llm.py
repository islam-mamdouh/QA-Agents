"""Claude through the Claude Code harness (your Claude login / subscription, no API key).

Every agent call runs `claude -p` in headless mode:
  - your agent prompt replaces Claude Code's default system prompt (--system-prompt)
  - by default all tools, MCP servers and settings are switched off: the agent only reads and writes text
  - an agent that must look at or change files gets a Toolset: the tools it may use, the folder it
    works in and the commands it may run (see read_only / code_writer)
  - the input is sent on stdin, the reply comes back as JSON (--output-format json)
On top of that: retries, JSON parsing and fire-back.
"""
import json
import os
import re
import subprocess

from .retry import RetryableError, retry


class Toolset:
    """What an agent may do besides reading and writing text, and where.

    tools      built-in Claude Code tools the agent can see (Read, Grep, Glob, Write, Edit, Bash)
    allowed    permission rules that run without asking, e.g. "Bash(npx playwright test:*)";
               anything not allowed is refused, because nobody is there to approve it
    cwd        the folder the agent works in (the project under test)
    max_turns  limit on tool-use turns in one call, so a stuck agent cannot loop forever
    """

    def __init__(self, cwd, tools, allowed=None, max_turns: int = 30, mcp_config=None):
        self.cwd = str(cwd)
        self.tools = list(tools)
        self.allowed = list(allowed if allowed is not None else tools)
        self.max_turns = int(max_turns)
        self.mcp_config = str(mcp_config) if mcp_config else None

    def args(self) -> list:
        out = ["--tools", ",".join(self.tools),
               "--max-turns", str(self.max_turns)]
        if self.mcp_config:
            out += ["--mcp-config", self.mcp_config]
        return out + ["--allowedTools", *self.allowed]   # variadic: keep it last


def read_only(cwd, max_turns: int = 30) -> Toolset:
    """Look at a project: read, search and list files. Nothing can be changed or run."""
    return Toolset(cwd, ["Read", "Grep", "Glob"], max_turns=max_turns)


def code_writer(cwd, commands: list, max_turns: int = 40) -> Toolset:
    """Write code in a project and run only the given commands (e.g. "npx playwright test")."""
    return Toolset(cwd, ["Read", "Grep", "Glob", "Write", "Edit", "Bash"],
                   ["Read", "Grep", "Glob", "Write", "Edit", *[f"Bash({c}:*)" for c in commands]],
                   max_turns=max_turns)


class AgentOutputError(Exception):
    """The agent could not give a usable reply, even after fire-back."""


class ClaudeCodeError(Exception):
    """A problem that a retry will not fix (login, usage limit, missing CLI)."""


def parse_json(text: str):
    """Take the JSON object out of a reply (tolerates ```json fences and text around it)."""
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("no JSON object found in the reply")
    try:
        return json.loads(text[start:end + 1])
    except json.JSONDecodeError as error:
        raise ValueError(f"invalid JSON: {error}") from None


def _child_env(max_tokens: int) -> dict:
    env = dict(os.environ)
    env.pop("ANTHROPIC_API_KEY", None)   # make sure your Claude login is used, not an API key
    env.pop("CLAUDECODE", None)          # allow running from inside a Claude Code session
    env["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] = str(max_tokens)
    return env


class LLM:
    def __init__(self, cfg: dict, store):
        cc = cfg.get("claude_code") or {}
        self.command = cc.get("command", "claude")
        self.timeout = int(cc.get("timeout_seconds", 900))
        self.env = _child_env(int(cfg["models"].get("max_tokens", 16000)))
        self.retries = cfg["flow"]["api_retries"]
        self.fire_back = cfg["flow"]["max_fire_back"]
        self.store = store

    def _call(self, model: str, system: str, prompt: str, toolset: Toolset | None = None) -> str:
        cmd = [self.command, "-p",
               "--model", model,
               "--system-prompt", system,
               "--output-format", "json",
               "--strict-mcp-config",          # only the MCP servers a toolset names
               "--setting-sources", "",        # ignore user/project settings, hooks, CLAUDE.md
               "--no-session-persistence"]     # do not save these calls as sessions
        cmd += toolset.args() if toolset else ["--tools", ""]   # no toolset: pure text in, text out
        try:
            proc = subprocess.run(cmd, input=prompt, capture_output=True, text=True, encoding="utf-8",
                                  timeout=self.timeout, env=self.env, cwd=toolset.cwd if toolset else None)
        except FileNotFoundError:
            raise ClaudeCodeError(f"'{self.command}' not found. Install Claude Code or set claude_code.command in the project's config.md")
        except subprocess.TimeoutExpired:
            raise RetryableError(f"Claude Code call took longer than {self.timeout}s")

        try:
            out = json.loads(proc.stdout)
        except json.JSONDecodeError:
            raise RetryableError(f"Claude Code exit {proc.returncode}: {(proc.stderr or proc.stdout)[:200]}")

        if out.get("usage"):
            self.store.add_usage(model, out["usage"], out.get("total_cost_usd", 0))
        if out.get("subtype") == "error_max_turns":
            raise AgentOutputError(f"The agent used all {toolset.max_turns if toolset else '?'} tool turns "
                                   "without finishing. Make the task smaller or raise the turn limit, then resume.")
        if out.get("is_error"):
            message, status = str(out.get("result", "")), out.get("api_error_status")
            low = message.lower()
            if "usage limit" in low or "limit reached" in low or "limit will reset" in low:
                raise ClaudeCodeError(f"Claude usage limit reached: {message}. Resume after it resets.")
            if "log in" in low or "login" in low or "authentication" in low or status in (401, 403):
                raise ClaudeCodeError(f"Claude Code is not logged in: {message}. Run `claude` and /login.")
            raise RetryableError(f"Claude Code error {status or ''}: {message[:200]}")
        if out.get("stop_reason") == "max_tokens":
            raise AgentOutputError("Reply was cut at max_tokens. Lower the batch size in config.md (flow) "
                                   "or raise models.max_tokens, then resume.")
        return out.get("result", "")

    def ask_json(self, model: str, system: str, user: str, step: str, validate=None,
                 toolset: Toolset | None = None) -> dict:
        """Send one request and return the parsed JSON reply.

        Fire-back: if the reply is not valid JSON or fails `validate`, the agent gets the task
        again together with its own reply and the problem, and is asked to correct it.
        """
        prompt = user
        for attempt in range(self.fire_back + 1):
            text = retry(lambda: self._call(model, system, prompt, toolset),
                         step=step, incidents=self.store.incidents, attempts=self.retries)
            try:
                data = parse_json(text)
                if validate:
                    validate(data)
                return data
            except ValueError as problem:
                if attempt == self.fire_back:
                    raise AgentOutputError(f"{step}: unusable reply after {attempt + 1} tries: {problem}")
                self.store.incidents.log(step, "fire_back", str(problem), "sent back to the agent to fix")
                prompt = (f"{user}\n\n## Your previous reply\n{text}\n\n## Problem\n"
                          f"Your previous reply could not be used: {problem}. "
                          "Reply again with ONLY the complete corrected JSON object.")
