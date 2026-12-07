import unittest

from classify import classify


class ClassifyTests(unittest.TestCase):
    def setUp(self):
        self.old = {
            "tree": {
                "app/global.css": "a",
                "app/api/order.ts": "a",
                "app/page.tsx": "old",
                "prisma/schema.prisma": "a",
            }
        }
        self.new = {
            "tree": dict(self.old["tree"]),
            "migrations": [["m", "h"]],
            "approvals": {},
        }
        self.pre = {"pending": [], "blockers": [], "exitCode": 0}

    def mode(self):
        return classify(self.old, self.new, self.pre)[0]

    def test_fast_presentation(self):
        self.new["tree"]["app/global.css"] = "b"
        self.assertEqual(self.mode(), "FAST")

    def test_api_change_is_protected(self):
        self.new["tree"]["app/api/order.ts"] = "b"
        self.assertEqual(self.mode(), "PROTECTED")

    def test_schema_change_without_migration_is_blocked(self):
        self.new["tree"]["prisma/schema.prisma"] = "b"
        self.assertEqual(self.mode(), "BLOCKED")

    def test_initial_release_is_protected(self):
        self.old = None
        self.assertEqual(self.mode(), "PROTECTED")

    def test_pending_without_approval_is_blocked(self):
        self.pre.update(pending=["m"], exitCode=2)
        self.assertEqual(self.mode(), "BLOCKED")

    def test_pending_with_exact_approval_is_protected(self):
        self.pre.update(pending=["m"], exitCode=2)
        self.new["approvals"] = {"m": {"sha256": "h", "classification": "compatible", "reviewed": True}}
        self.assertEqual(self.mode(), "PROTECTED")

    def test_restricted_approval_is_protected(self):
        self.pre.update(pending=["m"], exitCode=2)
        self.new["approvals"] = {"m": {"sha256": "h", "classification": "restricted", "reviewed": True}}
        self.assertEqual(self.mode(), "PROTECTED")

    def test_hash_mismatch_is_blocked(self):
        self.pre.update(pending=["m"], exitCode=2)
        self.new["approvals"] = {"m": {"sha256": "x", "classification": "compatible", "reviewed": True}}
        self.assertEqual(self.mode(), "BLOCKED")

    def test_history_conflict_is_blocked(self):
        self.pre["blockers"] = ["x"]
        self.assertEqual(self.mode(), "BLOCKED")

    def test_exact_reviewed_code_is_fast(self):
        self.new["tree"]["app/page.tsx"] = "new"
        self.new["applicationReview"] = [{"path": "app/page.tsx", "before": "old", "after": "new"}]
        self.assertEqual(self.mode(), "FAST")

    def test_review_mismatch_is_protected(self):
        self.new["tree"]["app/page.tsx"] = "new"
        self.new["applicationReview"] = [{"path": "app/page.tsx", "before": "old", "after": "different"}]
        self.assertEqual(self.mode(), "PROTECTED")


class GenericAppFixtureTests(unittest.TestCase):
    """A generic app with no Prisma: schema lives in migrations/, and the
    reviewable code lives under src/ instead of app/."""

    CONFIG = {
        "schema_paths": ["migrations/", "schema.sql"],
        "safe_paths": ["docs/"],
        "safe_files": ["README.md"],
        "safe_asset_prefixes": ["public/"],
        "safe_extensions": [".css", ".png"],
        "reviewable_paths": ["src/"],
        "excluded_paths": ["src/api/"],
        "review_path": "deploy/cd/application-review.json",
    }

    def setUp(self):
        self.old = {"tree": {"src/server.py": "old", "migrations/0001.sql": "a", "docs/guide.md": "a"}}
        self.new = {"tree": dict(self.old["tree"]), "migrations": [["m", "h"]], "approvals": {}}
        self.pre = {"pending": [], "blockers": [], "exitCode": 0}

    def mode(self):
        return classify(self.old, self.new, self.pre, self.CONFIG)[0]

    def test_docs_change_is_fast(self):
        self.new["tree"]["docs/guide.md"] = "b"
        self.assertEqual(self.mode(), "FAST")

    def test_schema_change_without_migration_is_blocked(self):
        self.new["tree"]["migrations/0001.sql"] = "b"
        self.assertEqual(self.mode(), "BLOCKED")

    def test_exact_reviewed_src_change_is_fast(self):
        self.new["tree"]["src/server.py"] = "new"
        self.new["applicationReview"] = [{"path": "src/server.py", "before": "old", "after": "new"}]
        self.assertEqual(self.mode(), "FAST")

    def test_api_change_is_protected(self):
        self.new["tree"]["src/api/routes.py"] = "x"
        self.assertEqual(self.mode(), "PROTECTED")


if __name__ == "__main__":
    unittest.main()
