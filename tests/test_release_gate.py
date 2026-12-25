import unittest
from tempfile import TemporaryDirectory
from unittest.mock import Mock

from backend.studio.release import approved_commit, candidate_archive


class ReleaseGateTests(unittest.TestCase):
    def test_only_live_approval_for_same_commit_and_revision_releases(self):
        record = {"mode": "live", "status": "approved", "commit_sha": "a", "decision": {"reviewer": "QA"}}
        review = {"downstream_ready": True, "current": record}
        self.assertEqual(approved_commit(review, "a"), record["decision"])
        self.assertIsNone(approved_commit(review, "b"))
        self.assertIsNone(approved_commit(dict(review, downstream_ready=False), "a"))
        for patch in ({"mode": "demo"}, {"status": "changes_requested"}):
            self.assertIsNone(approved_commit(dict(review, current=record | patch), "a"))

    def test_candidate_is_reused_and_new_commit_requires_verified_worktree(self):
        workspace = Mock()
        workspace.guard = None
        workspace.git.side_effect = lambda command, *_: "first" if command == "rev-parse" else ""
        workspace.archive.return_value = b"candidate bytes"
        report = {"commit_sha": "first", "exe": {"sha256": "exe-hash"}}
        with TemporaryDirectory() as directory:
            self.assertEqual(candidate_archive(directory, workspace, report), b"candidate bytes")
            workspace.archive.return_value = b"different bytes"
            self.assertEqual(candidate_archive(directory, workspace, report), b"candidate bytes")
            workspace.archive.assert_called_once_with(exe=report["exe"])
            with self.assertRaises(ValueError):
                candidate_archive(directory, workspace, dict(report, commit_sha="second"))
