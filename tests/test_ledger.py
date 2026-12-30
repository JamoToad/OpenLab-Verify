from datetime import datetime, timezone, timedelta
from hashlib import sha256
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest

from openlab_verify import Ledger, LedgerError, IntegrityError

START = datetime(2030, 1, 1, 12, tzinfo=timezone.utc)
END = START + timedelta(hours=1)


def digest(s):
    return sha256(s.encode()).hexdigest()


def features(at=START):
    return [{"name": "temperature_reading", "available_at": at, "sha256": digest("synthetic sensor snapshot")}]


def receipts(y=1, at=END):
    return [{"origin": name, "sha256": digest(name + str(y)), "observed_at": at, "outcome": y}
            for name in ("sensor_a", "sensor_b")]


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "verify.db"
        self.now = START
        self.ledger = Ledger(self.path, clock=lambda: self.now)
        self.addCleanup(self.ledger.close)

    def freeze(self, event="event1", model="v1", p=.7, **kwargs):
        return self.ledger.freeze(event_id=event, model_id=model, probability=p,
                                  deadline=kwargs.get("deadline", END),
                                  features=kwargs.get("features", features()))

    def settle(self, event="event1", y=1, r=None):
        return self.ledger.settle(event_id=event, outcome=y, receipts=r if r is not None else receipts(y))

    def test_empty_and_checkpoint(self):
        state = self.ledger.verify()
        self.assertEqual(state["entries"], 0)
        self.freeze()
        self.assertTrue(self.ledger.verify(checkpoint=state["checkpoint"])["valid"])

    def test_freeze_reopen(self):
        checkpoint = self.freeze()
        with Ledger(self.path) as reopened:
            self.assertEqual(reopened.verify()["checkpoint"]["entry_hash"], checkpoint["entry_hash"])

    def test_duplicate_forecast_refused(self):
        self.freeze()
        with self.assertRaises(LedgerError):
            self.freeze(p=.8)

    def test_deadline_exact_and_after_refused(self):
        for when in (END, END + timedelta(seconds=1)):
            self.now = when
            with self.assertRaises(LedgerError):
                self.freeze()

    def test_deadline_disagreement(self):
        self.freeze()
        with self.assertRaises(LedgerError):
            self.freeze(model="v2", deadline=END+timedelta(hours=1))

    def test_naive_timestamp_and_non_utc_normalization(self):
        with self.assertRaises(LedgerError):
            self.freeze(deadline=END.replace(tzinfo=None))
        shifted = END.astimezone(timezone(timedelta(hours=-5)))
        self.freeze(deadline=shifted.isoformat())
        self.assertTrue(self.ledger.verify()["valid"])

    def test_invalid_probabilities(self):
        for value in (True, -1, 1.01, float("nan"), float("inf"), "0.5", None, 10**999):
            with self.subTest(value=repr(value)[:30]), self.assertRaises(LedgerError):
                self.freeze(p=value)
        self.assertEqual(self.ledger.verify()["entries"], 0)

    def test_future_feature_refused(self):
        with self.assertRaises(LedgerError):
            self.freeze(features=features(START + timedelta(seconds=1)))

    def test_missing_or_extra_feature_fields(self):
        for value in ([], [{"name": "x", "available_at": START}], [{**features()[0], "extra": 1}]):
            with self.subTest(value=value), self.assertRaises(LedgerError):
                self.freeze(features=value)

    def test_duplicate_features_case_insensitive(self):
        item = features()[0]
        with self.assertRaises(LedgerError):
            self.freeze(features=[item, {**item, "name": item["name"].upper()}])

    def test_invalid_digest(self):
        with self.assertRaises(LedgerError):
            self.freeze(features=[{**features()[0], "sha256": "fake"}])

    def test_unknown_outcome_and_early_settlement(self):
        with self.assertRaises(LedgerError):
            self.settle()
        self.freeze()
        with self.assertRaises(LedgerError):
            self.settle()

    def test_binary_outcome_only(self):
        self.freeze()
        self.now = END
        for value in (True, 1.0, -1, 2, "1"):
            with self.subTest(value=value), self.assertRaises(LedgerError):
                self.ledger.settle(event_id="event1", outcome=value, receipts=receipts())

    def test_single_source_rejected(self):
        self.freeze()
        self.now = END
        with self.assertRaises(LedgerError):
            self.settle(r=receipts()[:1])

    def test_same_origin_rejected_casefold(self):
        self.freeze()
        self.now = END
        a, b = receipts()
        b["origin"] = a["origin"].upper()
        with self.assertRaises(LedgerError):
            self.settle(r=[a, b])

    def test_same_digest_rejected(self):
        self.freeze()
        self.now = END
        a, b = receipts()
        b["sha256"] = a["sha256"]
        with self.assertRaises(LedgerError):
            self.settle(r=[a, b])

    def test_conflicting_outcomes_rejected(self):
        self.freeze()
        self.now = END
        a, b = receipts()
        b["outcome"] = 0
        with self.assertRaises(LedgerError):
            self.settle(r=[a, b])

    def test_outcome_receipt_time(self):
        self.freeze()
        self.now = END
        for t in (START, END + timedelta(seconds=1)):
            with self.subTest(time=t), self.assertRaises(LedgerError):
                self.settle(r=receipts(at=t))

    def test_outcome_immutable(self):
        self.freeze()
        self.now = END
        self.settle()
        with self.assertRaises(LedgerError):
            self.settle(y=0)
        self.assertEqual(self.ledger.verify()["resolved_events"], 1)

    def test_sql_update_delete_and_replace_blocked(self):
        self.freeze()
        for sql in ("UPDATE entries SET payload='{}'", "DELETE FROM entries",
                    "INSERT OR REPLACE INTO entries SELECT * FROM entries"):
            with self.subTest(sql=sql), self.assertRaises(sqlite3.IntegrityError):
                self.ledger.db.execute(sql)
        self.assertTrue(self.ledger.verify()["valid"])

    def test_removed_trigger_detected(self):
        self.freeze()
        self.ledger.db.execute("DROP TRIGGER no_entry_update")
        with self.assertRaises(IntegrityError):
            self.ledger.verify()

    def test_replaced_trigger_detected(self):
        self.freeze()
        self.ledger.db.execute("DROP TRIGGER no_entry_update")
        self.ledger.db.execute("CREATE TRIGGER no_entry_update BEFORE UPDATE ON entries BEGIN SELECT 1; END")
        with self.assertRaises(IntegrityError):
            self.ledger.verify()

    def test_altered_payload_detected_even_if_trigger_restored(self):
        self.freeze()
        db = self.ledger.db
        sql = db.execute("SELECT sql FROM sqlite_master WHERE name='no_entry_update'").fetchone()[0]
        db.execute("DROP TRIGGER no_entry_update")
        db.execute("UPDATE entries SET payload='{}'")
        db.execute(sql)
        with self.assertRaises(IntegrityError):
            self.ledger.verify()

    def test_truncated_tail_detected_with_checkpoint(self):
        self.freeze()
        self.freeze(model="v2")
        checkpoint = self.ledger.verify()["checkpoint"]
        db = self.ledger.db
        sql = db.execute("SELECT sql FROM sqlite_master WHERE name='no_entry_delete'").fetchone()[0]
        db.execute("DROP TRIGGER no_entry_delete")
        db.execute("DELETE FROM entries WHERE seq=2")
        db.execute(sql)
        self.assertTrue(self.ledger.verify()["valid"])  # Unanchored prefix is internally valid.
        with self.assertRaises(IntegrityError):
            self.ledger.verify(checkpoint=checkpoint)

    def test_checkpoint_prefix_survives_append(self):
        self.freeze()
        checkpoint = self.ledger.verify()["checkpoint"]
        self.freeze(model="v2")
        self.assertTrue(self.ledger.verify(checkpoint=checkpoint)["valid"])
        with self.assertRaises(IntegrityError):
            self.ledger.verify(checkpoint={**checkpoint, "entry_hash": "f"*64})

    def test_backward_clock_rejected(self):
        self.freeze()
        self.now = START - timedelta(seconds=1)
        with self.assertRaises(LedgerError):
            self.freeze(model="v2", features=features(self.now))

    def test_foreign_database_refused(self):
        other = Path(self.tmp.name) / "foreign.db"
        with sqlite3.connect(other) as db:
            db.execute("CREATE TABLE unrelated(x)")
        with self.assertRaises(LedgerError):
            Ledger(other)

    def test_new_writer_concurrency_same_prediction(self):
        results = []
        barrier = threading.Barrier(2)
        mutex = threading.Lock()
        def write():
            try:
                with Ledger(self.path, clock=lambda: START) as ledger:
                    barrier.wait(timeout=5)
                    ledger.freeze(event_id="concurrent", model_id="v1", probability=.4,
                                  deadline=END, features=features())
                value = "success"
            except LedgerError:
                value = "duplicate"
            except Exception as exc:
                value = repr(exc)
            with mutex:
                results.append(value)
        threads = [threading.Thread(target=write) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=8)
        self.assertCountEqual(results, ["success", "duplicate"])
        self.assertEqual(self.ledger.verify()["predictions"], 1)

    def test_unresolved_not_scored(self):
        self.freeze()
        model = self.ledger.report()["models"]["v1"]
        self.assertEqual((model["frozen"], model["settled"], model["unresolved"]), (1, 0, 1))
        self.assertIsNone(model["brier"])
        self.assertIsNone(model["log_loss"])

    def test_brier_log_loss_and_calibration(self):
        self.freeze(p=.8)
        self.freeze(event="event2", p=.1)
        self.freeze(event="event3", p=.5)
        self.now = END
        self.settle(y=1)
        self.settle(event="event2", y=0)
        result = self.ledger.report(bins=5)["models"]["v1"]
        self.assertAlmostEqual(result["brier"], (.2**2 + .1**2)/2)
        self.assertAlmostEqual(result["log_loss"], (-__import__("math").log(.8)-__import__("math").log(.9))/2)
        self.assertAlmostEqual(result["coverage"], 2/3)
        self.assertEqual(sum(b["count"] for b in result["calibration"]), 2)

    def test_edge_probabilities_finite(self):
        self.freeze(p=0)
        self.freeze(event="event2", p=1)
        self.now = END
        self.settle(y=0)
        self.settle(event="event2", y=0)
        result = self.ledger.report()["models"]["v1"]
        self.assertEqual(result["brier"], .5)
        self.assertGreater(result["log_loss"], 10)
        self.assertEqual(result["calibration"][-1]["count"], 1)

    def test_paired_comparison_excludes_unmatched(self):
        self.freeze(p=.3)
        self.freeze(model="v2", p=.8)
        self.freeze(event="event2", p=.1)
        self.freeze(event="event3", model="v2", p=.99)
        self.now = END
        self.settle()
        self.settle(event="event2", y=1)
        self.settle(event="event3", y=1)
        result = self.ledger.compare("v1", "v2")
        self.assertEqual(result["paired_events"], 1)
        self.assertEqual((result["a_settled"], result["b_settled"]), (2, 2))
        self.assertAlmostEqual(result["b_minus_a"]["brier"], .2**2 - .7**2)

    def test_empty_pair_null_metrics(self):
        self.freeze()
        self.assertIsNone(self.ledger.compare("v1", "v2")["b_minus_a"]["log_loss"])

    def test_bad_bin_count(self):
        for value in (True, 1, 101, 4.5):
            with self.assertRaises(LedgerError):
                self.ledger.report(bins=value)


if __name__ == "__main__":
    unittest.main()
