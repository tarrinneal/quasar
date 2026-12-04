import sys
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "plugin" / "skills" / "quasar" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import publish_review_session as prs


class TestIncrementalResolvedFindings(unittest.TestCase):
    def test_resolved_staged_finding_is_unstaged_and_flagged_resolved_in_delta(self) -> None:
        prior_staged = {
            "id": "finding-1",
            "kind": "ai_candidate",
            "status": "staged",
            "stagedForGithub": True,
            "path": "lib/foo.dart",
            "startLine": 42,
            "endLine": 45,
            "title": "Missing null guard",
            "whyItMatters": "Can throw NPE.",
        }
        prior_reemitted = {
            "id": "finding-2",
            "kind": "user_staged",
            "status": "staged",
            "stagedForGithub": True,
            "path": "lib/bar.dart",
            "startLine": 10,
            "endLine": 10,
            "title": "Handle empty list",
            "whyItMatters": "Crashes on empty input.",
        }
        prior_untouched_resolved = {
            "id": "finding-3",
            "kind": "ai_candidate",
            "status": "staged",
            "stagedForGithub": True,
            "path": "lib/baz.dart",
            "startLine": 20,
            "endLine": 22,
            "title": "Caller passes stale flag",
            "whyItMatters": "Stale state.",
        }
        prior_candidate = {
            "id": "finding-4",
            "kind": "ai_candidate",
            "status": "candidate",
            "stagedForGithub": False,
            "path": "lib/foo.dart",
            "startLine": 80,
            "endLine": 82,
            "title": "Minor nit",
            "whyItMatters": "Style.",
        }

        inc_base = {
            "previousHeadSha": "1111111aaaaaaa",
            "newHeadSha": "2222222bbbbbbb",
            "deltaFiles": ["lib/foo.dart", "lib/bar.dart"],
            "unchangedFiles": ["lib/baz.dart"],
            "carriedUntouchedThreads": [prior_untouched_resolved],
            "priorTouchedThreads": [prior_staged, prior_reemitted, prior_candidate],
            "carriedChapters": [],
        }

        # Simulate LLM marking all 4 resolved (even re-emitting finding-2 in findings)
        merged = {
            "pr": {"headSha": "2222222bbbbbbb"},
            "cliffsNotes": {},
            "chapters": [],
            "threads": [dict(prior_reemitted)],
        }
        payload = {
            "priorFindingUpdates": [
                {"id": "finding-1", "action": "resolved", "resolutionNote": "Added null check at L42"},
                {"id": "finding-2", "action": "fixed", "resolutionNote": "Handled empty list"},
                {"id": "finding-3", "action": "resolved", "resolutionNote": "Fixed in caller"},
                {"id": "finding-4", "action": "resolved", "resolutionNote": "Cleaned up"},
            ]
        }

        out = prs.apply_incremental_merge(merged, payload, inc_base)
        by_id = {t["id"]: t for t in out["threads"]}

        for fid in ("finding-1", "finding-2", "finding-3"):
            t = by_id[fid]
            self.assertEqual(t["status"], "candidate", f"{fid} must not remain staged")
            self.assertFalse(t.get("stagedForGithub"), f"{fid} must clear stagedForGithub")
            self.assertTrue(t.get("unstagedByUser"), f"{fid} must set unstagedByUser to prevent auto-restaging")
            self.assertTrue(t.get("resolvedInDelta"), f"{fid} must set resolvedInDelta")
            self.assertTrue(t["title"].startswith("[✅ Resolved in 2222222?]"))

        # Unstaged candidate becomes dismissed when resolved
        self.assertEqual(by_id["finding-4"]["status"], "dismissed")
        self.assertFalse(by_id["finding-4"].get("stagedForGithub"))
        self.assertTrue(by_id["finding-4"].get("resolvedInDelta"))

    def test_top_level_prior_findings_are_included_in_recheck_when_delta_changes(self) -> None:
        import tempfile
        import collect_pr_context as cpc

        with tempfile.TemporaryDirectory() as tmp:
            old_head = Path(tmp) / "old_head"
            new_head = Path(tmp) / "new_head"
            old_base = Path(tmp) / "old_base"
            new_base = Path(tmp) / "new_base"
            for d in (old_head, new_head, old_base, new_base):
                d.mkdir()
            (old_head / "lib.dart").write_text("void a() {}\n", encoding="utf-8")
            (new_head / "lib.dart").write_text("void a() {}\nvoid b() {}\n", encoding="utf-8")
            (new_head / "SKILL.md").write_text("updated skill\n", encoding="utf-8")

            prior_sess = {
                "pr": {"headSha": "oldsha1", "baseSha": "basesha1"},
                "headSnapshotRoot": str(old_head),
                "baseSnapshotRoot": str(old_base),
                "chapters": [],
                "threads": [
                    {
                        "id": "top-level-review",
                        "kind": "ai_candidate",
                        "status": "staged",
                        "isTopLevel": True,
                        "path": "TOP_LEVEL_PR_COMMENTS.md",
                        "title": "Combined summary",
                    },
                    {
                        "id": "finding-top-1",
                        "kind": "ai_candidate",
                        "status": "staged",
                        "isTopLevel": True,
                        "path": "TOP_LEVEL_PR_COMMENTS.md",
                        "targetFile": "SKILL.md",
                        "title": "Update SKILL.md",
                        "draftComment": "Please update SKILL.md",
                    },
                ],
            }
            new_files = [
                {"path": "lib.dart", "status": "modified", "additions": 1, "deletions": 0},
                {"path": "SKILL.md", "status": "added", "additions": 1, "deletions": 0},
            ]
            inc = cpc.build_incremental_delta_package(
                prior_sess=prior_sess,
                metadata={"headSha": "newsha2", "baseSha": "basesha1"},
                files_list=new_files,
                base_root=str(new_base),
                head_root=str(new_head),
                repo_dir=tmp,
                owner="flutter",
                repo="packages",
            )
            recheck_ids = [f["id"] for f in inc["priorFindingsToRecheck"]]
            untouched_ids = [t["id"] for t in inc["carriedUntouchedThreads"]]
            self.assertIn("finding-top-1", recheck_ids)
            self.assertNotIn("finding-top-1", untouched_ids)
            self.assertIn("top-level-review", untouched_ids)
            self.assertNotIn("top-level-review", recheck_ids)


if __name__ == "__main__":
    unittest.main()
