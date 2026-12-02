"""Orchestrator approval gate: what happens when a review loop reaches max_review_rounds."""
import unittest
from unittest import mock

from tests.helpers import base_cfg
from qa_flow.agents import Agents
from qa_flow.orchestrator import ApprovalNeeded, Orchestrator, WorkflowError
from qa_flow.store import RunStore

MAJOR = {"severity": "major", "where": "R1", "problem": "missing negative case", "fix": "add one"}


class ReviewLoop:
    """Fake author and reviewer. The reviewer reports a major issue until round `clean_from`."""

    def __init__(self, clean_from=None):
        self.clean_from, self.rounds = clean_from, 0

    def write(self, role, task, step, previous=None, issues=None, validate=None, toolset=None):
        self.rounds += 1
        return {"version": self.rounds}

    def review(self, stage, task, draft, step, previous_issues=None, toolset=None):
        clean = self.clean_from is not None and draft["version"] >= self.clean_from
        return {"issues": [] if clean else [MAJOR]}


class ApprovalGateTest(unittest.TestCase):
    def make(self, loop, on_limit="stop"):
        cfg = base_cfg()   # max_review_rounds = 2
        cfg["flow"]["on_review_limit"] = on_limit
        store = RunStore.create(cfg["flow"]["runs_dir"], "US-1")
        patches = [mock.patch.object(Agents, "write", loop.write), mock.patch.object(Agents, "review", loop.review)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        return Orchestrator(cfg, store), store

    def run_step(self, orch):
        return orch._reviewed("02_analysis", "story_analysis", "analysis", {"story": {}}, None)

    def test_clean_review_is_approved(self):
        orch, store = self.make(ReviewLoop(clean_from=1))
        self.assertEqual(self.run_step(orch), {"version": 1})
        self.assertTrue(store.is_done("02_analysis"))

    def test_limit_pauses_the_run(self):
        loop = ReviewLoop()
        orch, store = self.make(loop)
        with self.assertRaises(ApprovalNeeded):
            self.run_step(orch)
        self.assertEqual(loop.rounds, 2)
        self.assertFalse(store.is_done("02_analysis"))
        self.assertEqual(store.state["status"], "waiting_for_approval")
        self.assertIn("missing negative case", (store.dir / "approval_needed.md").read_text())

    def test_approve_accepts_latest_draft(self):
        loop = ReviewLoop()
        orch, store = self.make(loop)
        with self.assertRaises(ApprovalNeeded):
            self.run_step(orch)
        self.assertEqual(orch.approve(), "02_analysis")
        self.assertEqual(self.run_step(orch), {"version": 2})
        self.assertEqual(loop.rounds, 2)   # no extra paid calls
        self.assertEqual(orch._notes("02_analysis"), [MAJOR])

    def test_resume_without_approval_gives_more_rounds(self):
        loop = ReviewLoop(clean_from=3)
        orch, store = self.make(loop)
        with self.assertRaises(ApprovalNeeded):
            self.run_step(orch)
        self.assertEqual(self.run_step(orch), {"version": 3})
        self.assertTrue(store.is_done("02_analysis"))

    def test_continue_mode_uses_latest_draft(self):
        orch, store = self.make(ReviewLoop(), on_limit="continue")
        self.assertEqual(self.run_step(orch), {"version": 2})
        self.assertEqual(orch._notes("02_analysis"), [MAJOR])

    def test_approve_without_waiting_step_fails(self):
        orch, _ = self.make(ReviewLoop())
        with self.assertRaises(WorkflowError):
            orch.approve()


if __name__ == "__main__":
    unittest.main()
