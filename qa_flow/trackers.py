"""Read a user story from Jira or Azure DevOps and save it as workspace/stories/<STORY-ID>.md.

Read only: nothing is ever written back to the tracker. Plain Python (no LLM, no extra
packages). The story file has the same shape as a story you paste by hand, so the rest of the
workflow does not know or care where it came from.

Credentials come only from environment variables (or a git-ignored .env file), never from
config.md:
  Jira Cloud:       JIRA_EMAIL + JIRA_API_TOKEN
  Jira Server / DC: JIRA_API_TOKEN (personal access token, sent as Bearer)
  Azure DevOps:     AZURE_DEVOPS_PAT
"""
import base64
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser


class TrackerError(Exception):
    pass


# ---- text conversion ----------------------------------------------------------
def adf_to_text(node, depth: int = 0) -> str:
    """Atlassian Document Format (Jira Cloud rich text) -> plain markdown-like text."""
    if node is None:
        return ""
    if isinstance(node, str):
        return node
    if isinstance(node, list):
        return "".join(adf_to_text(n, depth) for n in node)
    kind, content = node.get("type"), node.get("content", [])
    attrs = node.get("attrs") or {}
    inner = lambda: adf_to_text(content, depth)  # noqa: E731
    if kind == "text":
        return node.get("text", "")
    if kind == "hardBreak":
        return "\n"
    if kind in ("mention", "emoji"):
        return attrs.get("text") or attrs.get("shortName") or ""
    if kind in ("inlineCard", "blockCard"):
        return attrs.get("url", "")
    if kind == "heading":
        return "#" * int(attrs.get("level", 3)) + " " + inner().strip() + "\n\n"
    if kind in ("bulletList", "orderedList"):
        items = [n for n in content if n.get("type") == "listItem"]
        lines = []
        for i, item in enumerate(items, 1):
            mark = f"{i}." if kind == "orderedList" else "-"
            text = adf_to_text(item.get("content", []), depth + 1).strip()
            lines.append("  " * depth + f"{mark} {text}")
        return "\n".join(lines) + ("\n\n" if depth == 0 else "\n")
    if kind == "codeBlock":
        return "```\n" + inner() + "\n```\n\n"
    if kind == "tableRow":
        return "| " + " | ".join(adf_to_text(c.get("content", []), depth).strip() for c in content) + " |\n"
    if kind == "table":
        return inner() + "\n"
    if kind == "blockquote":
        return "".join("> " + line + "\n" for line in inner().strip().splitlines()) + "\n"
    if kind in ("paragraph", "panel"):
        return inner().strip() + "\n\n"
    if kind == "rule":
        return "---\n\n"
    return inner()


class _HTMLText(HTMLParser):
    BLOCK = {"p", "div", "br", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "table"}

    def __init__(self):
        super().__init__()
        self.parts, self.list_depth = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in ("ul", "ol"):
            self.list_depth += 1
        elif tag == "li":
            self.parts.append("\n" + "  " * max(0, self.list_depth - 1) + "- ")
        elif tag in ("td", "th"):
            self.parts.append(" | ")
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("ul", "ol"):
            self.list_depth -= 1
            self.parts.append("\n")
        elif tag in ("p", "div", "tr") or tag.startswith("h"):
            self.parts.append("\n")

    def handle_data(self, data):
        self.parts.append(data)


def html_to_text(html: str) -> str:
    """Azure DevOps rich text (HTML) -> plain text with list markers."""
    if not html:
        return ""
    parser = _HTMLText()
    parser.feed(html)
    text = "".join(parser.parts).replace("\xa0", " ")
    text = re.sub(r"[ \t]+\n", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


# ---- HTTP -------------------------------------------------------------------------
def _get_json(url: str, headers: dict, what: str) -> dict:
    request = urllib.request.Request(url, headers={"Accept": "application/json", **headers})
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        hints = {401: "the token or e-mail is wrong or expired",
                 403: "your account has no access to it",
                 404: "it does not exist, or your account cannot see it"}
        raise TrackerError(f"Could not read {what}: HTTP {error.code} ({hints.get(error.code, error.reason)})") from None
    except urllib.error.URLError as error:
        raise TrackerError(f"Could not reach the tracker for {what}: {error.reason}") from None


def _env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise TrackerError(f"Environment variable {name} is not set. Put it in the .env file (git-ignored), "
                           "never in config.md.")
    return value


def _basic(user: str, secret: str) -> str:
    return "Basic " + base64.b64encode(f"{user}:{secret}".encode()).decode()


# ---- Jira -------------------------------------------------------------------------
def fetch_jira(cfg: dict, key: str) -> dict:
    base = (cfg.get("base_url") or "").rstrip("/")
    if not base:
        raise TrackerError("Set tracker.base_url in workspace/config.md, e.g. https://your-team.atlassian.net")
    cloud = cfg.get("deployment", "cloud") == "cloud"
    version = "3" if cloud else "2"
    headers = {"Authorization": _basic(_env("JIRA_EMAIL"), _env("JIRA_API_TOKEN")) if cloud
               else "Bearer " + _env("JIRA_API_TOKEN")}
    ac_field = cfg.get("acceptance_criteria_field") or ""
    fields = ["summary", "description", "issuetype", "status", "priority", "labels", "components",
              "attachment", "issuelinks", "subtasks", "comment"] + ([ac_field] if ac_field else [])
    url = f"{base}/rest/api/{version}/issue/{urllib.parse.quote(key)}?fields={','.join(fields)}"
    data = _get_json(url, headers, f"Jira issue {key}")
    f = data.get("fields") or {}
    text = adf_to_text if cloud else (lambda v: v or "")
    name = lambda v: (v or {}).get("name", "")  # noqa: E731

    links = []
    for link in f.get("issuelinks") or []:
        other = link.get("outwardIssue") or link.get("inwardIssue") or {}
        relation = (link.get("type") or {}).get("outward" if "outwardIssue" in link else "inward", "relates to")
        links.append(f"{relation} {other.get('key', '')} {(other.get('fields') or {}).get('summary', '')}".strip())
    comments = [{"author": (c.get("author") or {}).get("displayName", ""), "date": (c.get("created") or "")[:10],
                 "text": text(c.get("body")).strip()}
                for c in ((f.get("comment") or {}).get("comments") or [])]
    return {
        "id": data.get("key", key), "title": f.get("summary", ""),
        "meta": {"Type": name(f.get("issuetype")), "Status": name(f.get("status")),
                 "Priority": name(f.get("priority")), "Labels": ", ".join(f.get("labels") or []),
                 "Components": ", ".join(name(c) for c in f.get("components") or [])},
        "description": text(f.get("description")).strip(),
        "acceptance_criteria": text(f.get(ac_field)).strip() if ac_field else "",
        "links": links,
        "subtasks": [f"{s.get('key')} {(s.get('fields') or {}).get('summary', '')}" for s in f.get("subtasks") or []],
        "comments": comments,
        "attachments": [a.get("filename", "") for a in f.get("attachment") or []],
        "url": f"{base}/browse/{data.get('key', key)}",
    }


# ---- Azure DevOps ----------------------------------------------------------------
def fetch_azure_devops(cfg: dict, work_item_id: str) -> dict:
    if not cfg.get("organization") or not cfg.get("project"):
        raise TrackerError("Set tracker.organization and tracker.project in workspace/config.md")
    if not str(work_item_id).isdigit():
        raise TrackerError(f"Azure DevOps work item ids are numbers, got '{work_item_id}'")
    base = (cfg.get("base_url") or "https://dev.azure.com").rstrip("/")
    root = f"{base}/{urllib.parse.quote(cfg['organization'])}/{urllib.parse.quote(cfg['project'])}/_apis/wit"
    headers = {"Authorization": _basic("", _env("AZURE_DEVOPS_PAT"))}
    data = _get_json(f"{root}/workitems/{work_item_id}?$expand=relations&api-version=7.1", headers,
                     f"Azure DevOps work item {work_item_id}")
    f = data.get("fields") or {}
    comments = []
    if cfg.get("include_comments", True):
        raw = _get_json(f"{root}/workItems/{work_item_id}/comments?api-version=7.1-preview.4", headers,
                        f"comments of work item {work_item_id}")
        comments = [{"author": (c.get("createdBy") or {}).get("displayName", ""),
                     "date": (c.get("createdDate") or "")[:10], "text": html_to_text(c.get("text", ""))}
                    for c in raw.get("comments") or []]
    relations = data.get("relations") or []
    return {
        "id": str(work_item_id), "title": f.get("System.Title", ""),
        "meta": {"Type": f.get("System.WorkItemType", ""), "Status": f.get("System.State", ""),
                 "Priority": str(f.get("Microsoft.VSTS.Common.Priority", "")), "Labels": f.get("System.Tags", ""),
                 "Components": f.get("System.AreaPath", "")},
        "description": html_to_text(f.get("System.Description", "")),
        "acceptance_criteria": html_to_text(f.get("Microsoft.VSTS.Common.AcceptanceCriteria", "")),
        "links": [f"{(r.get('attributes') or {}).get('name', r.get('rel', ''))} {r.get('url', '').rsplit('/', 1)[-1]}"
                  for r in relations if r.get("rel") != "AttachedFile"],
        "subtasks": [],
        "comments": comments,
        "attachments": [(r.get("attributes") or {}).get("name", "") for r in relations if r.get("rel") == "AttachedFile"],
        "url": f"{base}/{cfg['organization']}/{cfg['project']}/_workitems/edit/{work_item_id}",
    }


TRACKERS = {"jira": fetch_jira, "azure_devops": fetch_azure_devops}


def fetch_story(tracker_cfg: dict, story_id: str) -> dict:
    kind = (tracker_cfg or {}).get("type", "")
    if kind not in TRACKERS:
        raise TrackerError("Set tracker.type in workspace/config.md to 'jira' or 'azure_devops' to fetch stories.")
    return TRACKERS[kind](tracker_cfg, story_id)


def story_markdown(story: dict) -> str:
    """The story file, in the same shape as a story pasted by hand."""
    out = [f"# {story['id']} {story['title']}".strip(), ""]
    meta = [f"{k}: {v}" for k, v in story["meta"].items() if v]
    if meta:
        out += [" | ".join(meta), ""]
    out += [f"Source: {story['url']}", ""]
    for heading, key in (("Description", "description"), ("Acceptance Criteria", "acceptance_criteria")):
        if story.get(key):
            out += [f"## {heading}", story[key], ""]
    for heading, key in (("Linked items", "links"), ("Sub-tasks", "subtasks"), ("Attachments (names only)", "attachments")):
        if story.get(key):
            out += [f"## {heading}", *[f"- {x}" for x in story[key]], ""]
    if story.get("comments"):
        out += ["## Comments", *[f"- {c['author']} ({c['date']}): {c['text']}" for c in story["comments"]], ""]
    return "\n".join(out).strip() + "\n"
