"""Story intake from Jira and Azure DevOps. HTTP is mocked; no network or real tokens."""
import io
import json
import os
import unittest
import urllib.error
from unittest import mock

from qa_flow import trackers
from qa_flow.trackers import TrackerError, adf_to_text, fetch_story, html_to_text, story_markdown

ADF = {"type": "doc", "content": [
    {"type": "heading", "attrs": {"level": 3}, "content": [{"type": "text", "text": "Goal"}]},
    {"type": "paragraph", "content": [{"type": "text", "text": "Customer can "}, {"type": "text", "text": "pay by card."}]},
    {"type": "bulletList", "content": [
        {"type": "listItem", "content": [{"type": "paragraph", "content": [{"type": "text", "text": "Visa"}]}]},
        {"type": "listItem", "content": [{"type": "paragraph", "content": [{"type": "text", "text": "Mastercard"}]}]}]}]}

JIRA_ISSUE = {"key": "SHOP-12", "fields": {
    "summary": "Pay by card", "description": ADF,
    "issuetype": {"name": "Story"}, "status": {"name": "To Do"}, "priority": {"name": "High"},
    "labels": ["checkout"], "components": [{"name": "Payments"}],
    "attachment": [{"filename": "flow.png"}],
    "issuelinks": [{"type": {"outward": "blocks"}, "outwardIssue": {"key": "SHOP-13", "fields": {"summary": "Refunds"}}}],
    "subtasks": [], "customfield_10035": {"type": "doc", "content": [
        {"type": "paragraph", "content": [{"type": "text", "text": "Declined card shows an error"}]}]},
    "comment": {"comments": [{"author": {"displayName": "Mona BA"}, "created": "2026-12-01T10:00:00",
                              "body": {"type": "doc", "content": [{"type": "paragraph", "content": [
                                  {"type": "text", "text": "Amex is out of scope"}]}]}}]}}}

ADO_ITEM = {"id": 4521, "fields": {
    "System.Title": "Export invoices", "System.WorkItemType": "User Story", "System.State": "New",
    "Microsoft.VSTS.Common.Priority": 2, "System.Tags": "billing",
    "System.Description": "<div>Finance can export invoices.</div><ul><li>CSV</li><li>PDF</li></ul>",
    "Microsoft.VSTS.Common.AcceptanceCriteria": "<p>Only <b>paid</b> invoices&nbsp;are exported</p>"},
    "relations": [{"rel": "AttachedFile", "url": "x", "attributes": {"name": "mockup.pdf"}}]}
ADO_COMMENTS = {"comments": [{"createdBy": {"displayName": "Ali"}, "createdDate": "2026-12-02T08:00:00Z",
                              "text": "<p>Date range is required</p>"}]}


def fake_urlopen(responses: dict, seen: list):
    def urlopen(request, timeout=0):
        seen.append(request)
        for part, body in responses.items():
            if part in request.full_url:
                return io.BytesIO(json.dumps(body).encode())
        raise AssertionError(f"unexpected URL {request.full_url}")
    return urlopen


class ConversionTest(unittest.TestCase):
    def test_adf_to_text(self):
        text = adf_to_text(ADF)
        self.assertIn("### Goal", text)
        self.assertIn("Customer can pay by card.", text)
        self.assertIn("- Visa\n- Mastercard", text)

    def test_html_to_text(self):
        text = html_to_text(ADO_ITEM["fields"]["System.Description"])
        self.assertIn("Finance can export invoices.", text)
        self.assertIn("- CSV", text)
        self.assertEqual(html_to_text("<p>Only <b>paid</b> invoices&nbsp;are exported</p>"), "Only paid invoices are exported")


class JiraTest(unittest.TestCase):
    CFG = {"type": "jira", "base_url": "https://team.atlassian.net/", "acceptance_criteria_field": "customfield_10035"}

    def test_cloud_story_becomes_story_file(self):
        seen = []
        env = {"JIRA_EMAIL": "me@example.com", "JIRA_API_TOKEN": "secret-token"}
        with mock.patch.dict(os.environ, env), \
             mock.patch.object(trackers.urllib.request, "urlopen", fake_urlopen({"/issue/SHOP-12": JIRA_ISSUE}, seen)):
            story = fetch_story(self.CFG, "SHOP-12")
        self.assertIn("/rest/api/3/issue/SHOP-12", seen[0].full_url)
        self.assertTrue(seen[0].get_header("Authorization").startswith("Basic "))
        md = story_markdown(story)
        self.assertTrue(md.startswith("# SHOP-12 Pay by card"))
        for part in ("Type: Story | Status: To Do | Priority: High", "## Acceptance Criteria\nDeclined card shows an error",
                     "- blocks SHOP-13 Refunds", "- flow.png", "Mona BA (2026-12-01): Amex is out of scope",
                     "Source: https://team.atlassian.net/browse/SHOP-12"):
            self.assertIn(part, md)
        self.assertNotIn("secret-token", md)

    def test_server_uses_bearer_token_and_api_v2(self):
        seen = []
        issue = {"key": "SHOP-1", "fields": {"summary": "s", "description": "plain *wiki* text"}}
        with mock.patch.dict(os.environ, {"JIRA_API_TOKEN": "pat"}, clear=True), \
             mock.patch.object(trackers.urllib.request, "urlopen", fake_urlopen({"/issue/SHOP-1": issue}, seen)):
            story = fetch_story({**self.CFG, "deployment": "server"}, "SHOP-1")
        self.assertIn("/rest/api/2/", seen[0].full_url)
        self.assertEqual(seen[0].get_header("Authorization"), "Bearer pat")
        self.assertEqual(story["description"], "plain *wiki* text")

    def test_missing_token_is_a_clear_error(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(TrackerError, "JIRA_EMAIL"):
                fetch_story(self.CFG, "SHOP-12")

    def test_http_errors_are_explained(self):
        def denied(request, timeout=0):
            raise urllib.error.HTTPError(request.full_url, 404, "Not Found", {}, None)
        with mock.patch.dict(os.environ, {"JIRA_EMAIL": "a", "JIRA_API_TOKEN": "b"}), \
             mock.patch.object(trackers.urllib.request, "urlopen", denied):
            with self.assertRaisesRegex(TrackerError, "404"):
                fetch_story(self.CFG, "SHOP-404")


class AzureDevOpsTest(unittest.TestCase):
    CFG = {"type": "azure_devops", "organization": "acme", "project": "Billing"}

    def test_work_item_becomes_story_file(self):
        seen = []
        responses = {"/workitems/4521?": ADO_ITEM, "/workItems/4521/comments": ADO_COMMENTS}
        with mock.patch.dict(os.environ, {"AZURE_DEVOPS_PAT": "pat"}), \
             mock.patch.object(trackers.urllib.request, "urlopen", fake_urlopen(responses, seen)):
            md = story_markdown(fetch_story(self.CFG, "4521"))
        self.assertTrue(seen[0].full_url.startswith("https://dev.azure.com/acme/Billing/_apis/wit/workitems/4521"))
        for part in ("# 4521 Export invoices", "Type: User Story", "## Acceptance Criteria\nOnly paid invoices are exported",
                     "- mockup.pdf", "Ali (2026-12-02): Date range is required"):
            self.assertIn(part, md)

    def test_ids_must_be_numbers(self):
        with mock.patch.dict(os.environ, {"AZURE_DEVOPS_PAT": "pat"}):
            with self.assertRaises(TrackerError):
                fetch_story(self.CFG, "US-12")

    def test_unknown_tracker(self):
        with self.assertRaisesRegex(TrackerError, "tracker.type"):
            fetch_story({"type": ""}, "X-1")


if __name__ == "__main__":
    unittest.main()
