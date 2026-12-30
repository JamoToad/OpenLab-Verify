from contextlib import redirect_stdout, redirect_stderr
from datetime import datetime, timezone, timedelta
import io
import json
from pathlib import Path
import tempfile
import unittest

from openlab_verify.cli import main
from openlab_verify import Ledger


class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "demo.db"

    def run_cli(self, *args):
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            result = main(["--db", str(self.db), *args])
        return result, stdout.getvalue(), stderr.getvalue()

    def test_no_database_on_read(self):
        rc, _, err = self.run_cli("verify")
        self.assertEqual(rc, 1)
        self.assertIn("does not exist", err)
        self.assertFalse(self.db.exists())

    def test_freeze_verify_report_via_json(self):
        now = datetime.now(timezone.utc)
        record = {"event_id": "test", "model_id": "baseline", "probability": .6,
                  "deadline": (now+timedelta(hours=1)).isoformat(),
                  "features": [{"name": "fixture", "available_at": now.isoformat(), "sha256": "a"*64}]}
        path = Path(self.tmp.name)/"prediction.json"
        path.write_text(json.dumps(record))
        rc, out, err = self.run_cli("freeze", "--json", str(path))
        self.assertEqual(rc, 0, err)
        self.assertIn("entry_hash", json.loads(out))
        rc, out, err = self.run_cli("verify")
        self.assertEqual(rc, 0, err)
        self.assertEqual(json.loads(out)["predictions"], 1)
        rc, out, err = self.run_cli("report")
        self.assertEqual(rc, 0, err)
        self.assertEqual(json.loads(out)["models"]["baseline"]["unresolved"], 1)
        rc, _, err = self.run_cli("freeze", "--json", str(path))
        self.assertEqual(rc, 1)
        self.assertIn("already exists", err)

    def test_empty_existing_file_not_initialized_by_verify(self):
        self.db.touch()
        rc, _, err = self.run_cli("verify")
        self.assertEqual(rc, 1)
        self.assertIn("not an initialized", err)
        self.assertEqual(self.db.stat().st_size, 0)

    def test_settle_and_checkpoint_via_cli(self):
        now = datetime.now(timezone.utc)
        frozen_at = now - timedelta(hours=2)
        deadline = now - timedelta(hours=1)
        with Ledger(self.db, clock=lambda: frozen_at) as ledger:
            ledger.freeze(event_id="test", model_id="v1", probability=.75, deadline=deadline,
                          features=[{"name": "fixture", "available_at": frozen_at, "sha256": "a"*64}])
            checkpoint = ledger.verify()["checkpoint"]
        settlement = {"event_id": "test", "outcome": 1, "receipts": [
            {"origin": origin, "observed_at": now.isoformat(), "sha256": sha*64, "outcome": 1}
            for origin, sha in [("A", "b"), ("B", "c")]]}
        path = Path(self.tmp.name)/"outcome.json"
        path.write_text(json.dumps(settlement))
        checkpoint_path = Path(self.tmp.name)/"checkpoint.json"
        checkpoint_path.write_text(json.dumps(checkpoint))
        rc, _, err = self.run_cli("settle", "--json", str(path))
        self.assertEqual(rc, 0, err)
        rc, out, err = self.run_cli("verify", "--checkpoint", str(checkpoint_path))
        self.assertEqual(rc, 0, err)
        self.assertEqual(json.loads(out)["resolved_events"], 1)

    def test_invalid_json_is_error(self):
        path = Path(self.tmp.name)/"bad.json"
        path.write_text("{")
        rc, _, err = self.run_cli("freeze", "--json", str(path))
        self.assertEqual(rc, 1)
        self.assertIn("openlab-verify:", err)


if __name__ == "__main__":
    unittest.main()
