import hashlib
import json
import pathlib
import tempfile
import unittest
from unittest.mock import patch

import controller as c
from config import load_config


class ApprovalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = pathlib.Path(self.tmp.name)
        # Generic single-writer statement, from config — not a project name.
        self.cfg = load_config(
            overrides={
                "app_slug": "my-app",
                "image_repo": "ghcr.io/example/my-app",
                "writers": [{"name": "app", "service": "app", "container": "my-app", "stop": True}],
                "single_writer_statement": "MY_APP_IS_ONLY_PRODUCTION_WRITER",
            }
        )
        (self.state / "single-writer-confirmed").write_text("MY_APP_IS_ONLY_PRODUCTION_WRITER\n")
        (self.state / "single-writer-confirmed").chmod(0o600)
        self.sql = b'CREATE TABLE "Example" (id integer);'
        self.manifest = {
            "migrations": [["m", hashlib.sha256(self.sql).hexdigest()]],
            "approvals": {"m": {"rollbackCompatible": True, "rollbackFrom": "old", "classification": "compatible"}},
        }
        self.pre = {"pending": ["m"]}
        self.marker = {"commit": "new", "migrator": "fake"}
        self.p = patch.object(c, "STATE", self.state)
        self.p.start()
        self.addCleanup(self.p.stop)
        self.q = patch.object(c, "private_file", lambda p: None)
        self.q.start()
        self.addCleanup(self.q.stop)
        self.r = patch.object(c, "CFG", self.cfg)
        self.r.start()
        self.addCleanup(self.r.stop)

    def run_gate(self):
        with patch.object(c, "docker", return_value=self.sql):
            c.approved_migrations(self.manifest, self.pre, self.marker, {"commit": "old"}, "oldid")

    def test_ok(self):
        self.run_gate()

    def test_wrong_rollback(self):
        self.manifest["approvals"]["m"]["rollbackFrom"] = "wrong"
        self.assertRaises(c.Block, self.run_gate)

    def test_writer_file_missing(self):
        (self.state / "single-writer-confirmed").unlink()
        self.assertRaises(c.Block, self.run_gate)

    def test_writer_statement_mismatch(self):
        (self.state / "single-writer-confirmed").write_text("SOMEONE_ELSE_WRITES_TOO\n")
        self.assertRaises(c.Block, self.run_gate)

    def test_unstoppable_writer_blocks_migrations(self):
        self.cfg.writers = [{"name": "worker", "service": "worker", "container": "my-worker", "stop": False}]
        self.assertRaises(c.Block, self.run_gate)

    def test_hash(self):
        self.manifest["migrations"][0][1] = "wrong"
        self.assertRaises(c.Block, self.run_gate)

    def test_restricted_needs_separate_approval(self):
        self.sql = b'DROP TABLE "Example";'
        self.manifest["migrations"][0][1] = hashlib.sha256(self.sql).hexdigest()
        self.assertRaises(c.Block, self.run_gate)

    def test_restricted_exact_approval(self):
        self.sql = b'DROP TABLE "Example";'
        h = hashlib.sha256(self.sql).hexdigest()
        self.manifest["migrations"][0][1] = h
        (self.state / "restricted-approval.json").write_text(
            json.dumps({"commit": "new", "previousImage": "oldid", "restricted": [["m", h]]})
        )
        self.run_gate()

    def test_key(self):
        self.assertTrue(c.validkey("AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="))
        self.assertFalse(c.validkey("bad"))


if __name__ == "__main__":
    unittest.main()
