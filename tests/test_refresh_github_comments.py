import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "plugin" / "skills" / "quasar" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import collect_pr_context as cpc


class TestRefreshGithubComments(unittest.TestCase):
    def test_refresh_pulls_new_comments_and_replies_while_preserving_staged_findings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sess_path = Path(tmp) / "active_session.json"
            head_root = Path(tmp) / "head"
            head_root.mkdir()
            (head_root / "lib").mkdir()
            (head_root / "lib" / "foo.dart").write_text("void main() {\n  print('hi');\n}\n", encoding="utf-8")

            initial_session = {
                "sessionId": "flutter-packages-pr-999",
                "analysisStatus": "ready",
                "repoDir": tmp,
                "headSnapshotRoot": str(head_root),
                "baseSnapshotRoot": str(head_root),
                "pr": {
                    "owner": "flutter",
                    "repo": "packages",
                    "number": 999,
                    "title": "Test PR",
                    "author": "alice",
                    "headSha": "abc1234",
                },
                "cliffsNotes": {"tldr": "Existing TLDR"},
                "chapters": [{"id": "c1", "title": "Ch1", "stops": [{"id": "s1", "read": True}]}],
                "existingComments": [
                    {
                        "id": "gh-inline-100",
                        "type": "inline_comment",
                        "author": "bob",
                        "path": "lib/foo.dart",
                        "line": 2,
                        "body": "Existing review comment",
                        "replies": [],
                    }
                ],
                "threads": [
                    {
                        "id": "ai-staged-1",
                        "kind": "ai_candidate",
                        "status": "staged",
                        "stagedForGithub": True,
                        "path": "lib/foo.dart",
                        "startLine": 1,
                        "endLine": 1,
                        "title": "My staged finding",
                        "draftComment": "Keep me!",
                        "messages": [],
                    },
                    {
                        "id": "gh-inline-100",
                        "kind": "github_existing",
                        "status": "existing",
                        "path": "lib/foo.dart",
                        "startLine": 2,
                        "endLine": 2,
                        "title": "Existing review comment",
                        "triageStatus": "recommended_fix",
                        "messages": [
                            {"author": "@bob (GitHub)", "body": "Existing review comment", "timestamp": "2026-12-01T00:00:00Z"},
                            {"author": "Quasar Triage", "body": "LLM triage note", "timestamp": "2026-12-01T00:01:00Z", "isTriageNote": True},
                        ],
                    },
                ],
            }
            sess_path.write_text(json.dumps(initial_session), encoding="utf-8")

            live_comments = [
                {
                    "id": "gh-inline-100",
                    "type": "inline_comment",
                    "author": "bob",
                    "path": "lib/foo.dart",
                    "line": 2,
                    "body": "Existing review comment",
                    "created_at": "2026-12-01T00:00:00Z",
                    "replies": [
                        {
                            "id": "gh-inline-101",
                            "author": "carol",
                            "body": "I agree with Bob here!",
                            "created_at": "2026-12-02T10:00:00Z",
                        }
                    ],
                },
                {
                    "id": "gh-inline-200",
                    "type": "inline_comment",
                    "author": "dave",
                    "path": "lib/foo.dart",
                    "line": 1,
                    "body": "Brand new comment from Dave after auto-review finished",
                    "created_at": "2026-12-02T11:00:00Z",
                    "replies": [],
                },
                {
                    "id": "gh-issue-300",
                    "type": "issue_comment",
                    "author": "dave",
                    "created_at": "2026-12-02T11:05:00Z",
                    "body": "Top-level LGTM once nits addressed",
                },
                {
                    "id": "gh-review-400",
                    "type": "review",
                    "author": "erin",
                    "state": "CHANGES_REQUESTED",
                    "created_at": "2026-12-02T11:10:00Z",
                    "body": "Please add a migration note before landing.",
                },
                {
                    "id": "gh-issue-500",
                    "type": "issue_comment",
                    "author": "fluttergithubbot",
                    "created_at": "2026-12-02T11:12:00Z",
                    "body": "Automated tree status check",
                },
            ]

            with mock.patch.object(cpc, "fetch_github_pr_comments", return_value=(live_comments, 3, 2)), \
                 mock.patch.object(cpc, "archive_review_session"):
                res = cpc.refresh_github_comments_for_session(str(sess_path))

            self.assertTrue(res["ok"])
            self.assertEqual(res["addedThreads"], 1)
            self.assertEqual(res["addedReplies"], 1)
            self.assertGreaterEqual(res["addedTopLevel"], 2)
            self.assertEqual(res["totalGithubThreads"], 4)

            updated = json.loads(sess_path.read_text(encoding="utf-8"))
            by_id = {t["id"]: t for t in updated["threads"]}

            # 1. Existing staged AI comment & tour progress preserved untouched
            self.assertEqual(by_id["ai-staged-1"]["status"], "staged")
            self.assertTrue(updated["chapters"][0]["stops"][0]["read"])

            # 2. New reply inserted before existing Quasar triage note
            msgs_100 = by_id["gh-inline-100"]["messages"]
            self.assertEqual(len(msgs_100), 3)
            self.assertIn("I agree with Bob", msgs_100[1]["body"])
            self.assertTrue(msgs_100[2].get("isTriageNote"))
            self.assertEqual(by_id["gh-inline-100"]["triageStatus"], "recommended_fix")

            # 3. Brand new inline comment from Dave added as github_existing
            self.assertIn("gh-inline-200", by_id)
            self.assertEqual(by_id["gh-inline-200"]["kind"], "github_existing")
            self.assertEqual(by_id["gh-inline-200"]["author"], "dave")
            self.assertTrue(by_id["gh-inline-200"].get("addedViaRefresh"))

            # 4. Top-level human PR comment & review body added as untriaged (while CI bot spam is filtered)
            self.assertIn("gh-issue-300", by_id)
            self.assertTrue(by_id["gh-issue-300"].get("isTopLevel"))
            self.assertTrue(by_id["gh-issue-300"].get("needsAiTriage"))
            self.assertEqual(by_id["gh-issue-300"]["triageStatus"], "untriaged")
            self.assertEqual(by_id["gh-issue-300"]["whatIsDone"], "")
            self.assertEqual(by_id["gh-issue-300"]["path"], "TOP_LEVEL_PR_COMMENTS.md")
            self.assertIn("gh-review-400", by_id)
            self.assertTrue(by_id["gh-review-400"].get("needsAiTriage"))
            self.assertEqual(by_id["gh-review-400"]["triageStatus"], "untriaged")
            self.assertIn("Changes Requested", by_id["gh-review-400"]["title"])
            self.assertNotIn("gh-issue-500", by_id)

            # 5. Applying AI triage updates ONLY targeted GitHub threads and clears needsAiTriage
            import publish_review_session as prs
            triaged_sess, triaged_n = prs.apply_triage_only(
                updated,
                {
                    "existingCommentAssessments": [
                        {
                            "id": "gh-review-400",
                            "triageStatus": "recommended_fix",
                            "triageBadge": "🛠️ Should Fix",
                            "triageLabel": "Migration note missing",
                            "triageSummary": "No migration note in CHANGELOG yet.",
                            "whatIsDone": "Code changes landed.",
                            "whatIsNotDone": "Migration note not added.",
                            "whatShouldBeDone": "Add migration note to CHANGELOG.md.",
                            "recommendedForFix": True,
                        }
                    ]
                },
            )
            self.assertEqual(triaged_n, 1)
            t_by_id = {t["id"]: t for t in triaged_sess["threads"]}
            self.assertFalse(t_by_id["gh-review-400"].get("needsAiTriage", False))
            self.assertEqual(t_by_id["gh-review-400"]["triageStatus"], "recommended_fix")
            self.assertEqual(t_by_id["ai-staged-1"]["status"], "staged")
            self.assertTrue(t_by_id["gh-issue-300"].get("needsAiTriage"))

            # 6. Re-running refresh is idempotent (0 new threads/replies)
            with mock.patch.object(cpc, "fetch_github_pr_comments", return_value=(live_comments, 3, 2)), \
                 mock.patch.object(cpc, "archive_review_session"):
                res2 = cpc.refresh_github_comments_for_session(str(sess_path))
            self.assertEqual(res2["addedThreads"], 0)
            self.assertEqual(res2["addedReplies"], 0)
            self.assertEqual(res2["addedTopLevel"], 0)


if __name__ == "__main__":
    unittest.main()
