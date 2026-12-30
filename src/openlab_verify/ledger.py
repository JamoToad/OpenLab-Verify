"""Append-only forecast and outcome records in a local SQLite database.

No network calls and no model training. The caller remains responsible for the
accuracy of source identities, feature availability claims and event deadlines.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import re
import sqlite3
from typing import Callable, Iterable

GENESIS = "0" * 64
SCHEMA_VERSION = 1
EPSILON = 1e-15


class LedgerError(ValueError):
    """Invalid input or a disallowed transition."""


class IntegrityError(LedgerError):
    """Stored history did not pass verification."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _time(value) -> str:
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise LedgerError("Invalid ISO 8601 timestamp") from exc
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise LedgerError("An explicit timezone is required")
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _identifier(value, field: str) -> str:
    if (not isinstance(value, str) or not value or value != value.strip()
            or len(value) > 200 or any(ord(c) < 32 or ord(c) == 127 for c in value)):
        raise LedgerError(f"{field} must be a nonempty, trimmed identifier (max 200 characters)")
    return value


def _digest(value) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise LedgerError("Expected lowercase SHA-256 hex digest")
    return value


def _probability(value) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise LedgerError("Probability must be a number from 0 to 1")
    if not 0 <= value <= 1 or not math.isfinite(value):
        raise LedgerError("Probability must be finite and between 0 and 1")
    return float(value)


def _binary(value) -> int:
    if type(value) is not int or value not in (0, 1):
        raise LedgerError("Outcome must be integer 0 or 1")
    return value


def _fields(record, keys: set[str], name: str) -> None:
    if not isinstance(record, dict) or set(record) != keys:
        raise LedgerError(f"{name} requires exactly these fields: {', '.join(sorted(keys))}")


def _canonical(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                      allow_nan=False)


def _hash(value) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _features(items, at: str) -> list[dict]:
    if not isinstance(items, (list, tuple)) or not items:
        raise LedgerError("Declare at least one feature evidence record")
    result = []
    seen = set()
    for item in items:
        _fields(item, {"name", "available_at", "sha256"}, "Feature")
        name = _identifier(item["name"], "feature name")
        if name.casefold() in seen:
            raise LedgerError("Duplicate feature evidence name")
        seen.add(name.casefold())
        time = _time(item["available_at"])
        if time > at:
            raise LedgerError("Feature evidence was not available at prediction time")
        result.append({"name": name, "available_at": time, "sha256": _digest(item["sha256"])})
    return sorted(result, key=lambda x: x["name"])


def _receipts(items, outcome: int, deadline: str, at: str) -> list[dict]:
    if not isinstance(items, (list, tuple)) or len(items) < 2:
        raise LedgerError("At least two independent source receipts are required")
    origins, digests, result = set(), set(), []
    for item in items:
        _fields(item, {"origin", "observed_at", "sha256", "outcome"}, "Receipt")
        origin = _identifier(item["origin"], "origin").casefold()
        sha = _digest(item["sha256"])
        observed = _time(item["observed_at"])
        if not deadline <= observed <= at:
            raise LedgerError("Receipt must be observed between the deadline and recording time")
        if _binary(item["outcome"]) != outcome:
            raise LedgerError("Source receipts disagree with the declared outcome")
        if origin in origins or sha in digests:
            raise LedgerError("Repeated source or evidence digest is not independent corroboration")
        origins.add(origin)
        digests.add(sha)
        result.append({"origin": origin, "observed_at": observed, "sha256": sha, "outcome": outcome})
    return sorted(result, key=lambda x: x["origin"])


_SCHEMA = """
CREATE TABLE IF NOT EXISTS entries (
    seq INTEGER PRIMARY KEY CHECK (seq > 0),
    kind TEXT NOT NULL CHECK (kind IN ('prediction', 'outcome')),
    event_id TEXT NOT NULL,
    model_id TEXT,
    recorded_at TEXT NOT NULL,
    payload TEXT NOT NULL,
    prev_hash TEXT NOT NULL,
    entry_hash TEXT NOT NULL UNIQUE,
    CHECK ((kind = 'prediction' AND model_id IS NOT NULL)
        OR (kind = 'outcome' AND model_id IS NULL))
);
CREATE UNIQUE INDEX IF NOT EXISTS one_prediction
    ON entries(event_id, model_id) WHERE kind = 'prediction';
CREATE UNIQUE INDEX IF NOT EXISTS one_outcome
    ON entries(event_id) WHERE kind = 'outcome';
CREATE TRIGGER IF NOT EXISTS no_entry_update BEFORE UPDATE ON entries
BEGIN SELECT RAISE(ABORT, 'ledger entries are append-only'); END;
CREATE TRIGGER IF NOT EXISTS no_entry_delete BEFORE DELETE ON entries
BEGIN SELECT RAISE(ABORT, 'ledger entries are append-only'); END;
"""


class Ledger:
    """SQLite ledger. Use one connection per thread/process; no network required.

    `clock` is injectable for deterministic testing, not a trusted timestamp
    authority. Keep independent head checkpoints for stronger tamper evidence.
    """

    def __init__(self, path: str | Path, *, clock: Callable[[], datetime] = _now,
                 create: bool = True):
        self.clock = clock
        if not create and not Path(path).is_file():
            raise LedgerError("Ledger file does not exist")
        target = str(path) if create else Path(path).resolve().as_uri() + "?mode=rw"
        self.db = sqlite3.connect(target, timeout=10, isolation_level=None, uri=not create)
        self.db.row_factory = sqlite3.Row
        try:
            self.db.execute("PRAGMA busy_timeout=10000")
            # REPLACE also fires the delete trigger with recursive triggers on.
            self.db.execute("PRAGMA recursive_triggers=ON")
            version = self.db.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0, SCHEMA_VERSION):
                raise LedgerError("Unsupported ledger schema version")
            if version == 0:
                if not create:
                    raise LedgerError("File is not an initialized OpenLab Verify ledger")
                tables = self.db.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                ).fetchall()
                if tables:
                    raise LedgerError("Refusing to initialize a nonempty, unrecognized database")
                self.db.executescript("BEGIN IMMEDIATE;\n" + _SCHEMA +
                                      f"\nPRAGMA user_version={SCHEMA_VERSION};\nCOMMIT;")
            self._check_schema()
        except BaseException:
            self.db.close()
            raise

    def close(self):
        self.db.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def _check_schema(self):
        if self.db.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
            raise IntegrityError("Ledger schema version changed")
        expected = {("table", "entries"), ("index", "one_prediction"),
                    ("index", "one_outcome"), ("trigger", "no_entry_update"),
                    ("trigger", "no_entry_delete")}
        actual = {(row[0], row[1]) for row in self.db.execute(
            "SELECT type,name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'")}
        if not expected <= actual:
            raise IntegrityError("Ledger schema or append-only safeguards missing")
        # Verify definitions, not just object names.
        expected_db = sqlite3.connect(":memory:")
        try:
            expected_db.executescript(_SCHEMA)
            expected_sql = dict(expected_db.execute(
                "SELECT name,sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"))
            actual_sql = dict(self.db.execute(
                "SELECT name,sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"))
            if any(actual_sql.get(name) != sql for name, sql in expected_sql.items()):
                raise IntegrityError("Ledger schema definitions changed")
        finally:
            expected_db.close()

    @contextmanager
    def _transaction(self, *, write=False):
        self.db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        try:
            yield
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise

    @staticmethod
    def _body(seq, kind, event_id, model_id, recorded_at, payload, prev_hash):
        return {"schema": SCHEMA_VERSION, "seq": seq, "kind": kind,
                "event_id": event_id, "model_id": model_id,
                "recorded_at": recorded_at, "payload": payload, "prev_hash": prev_hash}

    def _append(self, kind, event_id, model_id, at, payload, rows):
        prev_hash = rows[-1]["entry_hash"] if rows else GENESIS
        if rows and at < rows[-1]["recorded_at"]:
            raise LedgerError("Clock went backwards; refusing to append")
        seq = len(rows) + 1
        digest = _hash(self._body(seq, kind, event_id, model_id, at, payload, prev_hash))
        self.db.execute("INSERT INTO entries VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        (seq, kind, event_id, model_id, at, _canonical(payload), prev_hash, digest))
        return {"seq": seq, "entry_hash": digest, "recorded_at": at}

    def _read_verified(self):
        self._check_schema()
        rows = []
        events = {}
        predictions = set()
        resolved = set()
        previous = GENESIS
        last_time = None
        for row in self.db.execute("SELECT * FROM entries ORDER BY seq"):
            item = dict(row)
            try:
                payload = json.loads(item["payload"])
                seq, kind, event, model, at = (item[k] for k in
                    ("seq", "kind", "event_id", "model_id", "recorded_at"))
                if seq != len(rows) + 1 or item["prev_hash"] != previous:
                    raise LedgerError("Missing, reordered or disconnected entry")
                if _time(at) != at or (last_time is not None and at < last_time):
                    raise LedgerError("Noncanonical or backwards recording timestamp")
                _identifier(event, "event_id")
                digest = _hash(self._body(seq, kind, event, model, at, payload, previous))
                if digest != item["entry_hash"] or _canonical(payload) != item["payload"]:
                    raise LedgerError("Entry content or hash changed")
                if kind == "prediction":
                    _identifier(model, "model_id")
                    _fields(payload, {"deadline", "probability", "features"}, "Prediction")
                    deadline = _time(payload["deadline"])
                    if deadline != payload["deadline"] or at >= deadline:
                        raise LedgerError("Prediction was not frozen before deadline")
                    if event in resolved or (event, model) in predictions:
                        raise LedgerError("Duplicate or post-outcome prediction")
                    if event in events and events[event] != deadline:
                        raise LedgerError("Event deadline changed")
                    if _features(payload["features"], at) != payload["features"]:
                        raise LedgerError("Noncanonical feature evidence")
                    _probability(payload["probability"])
                    events[event] = deadline
                    predictions.add((event, model))
                elif kind == "outcome":
                    _fields(payload, {"outcome", "receipts"}, "Outcome")
                    if model is not None or event not in events or event in resolved:
                        raise LedgerError("Unknown, duplicate or model-specific outcome")
                    outcome = _binary(payload["outcome"])
                    if at < events[event] or _receipts(
                            payload["receipts"], outcome, events[event], at) != payload["receipts"]:
                        raise LedgerError("Invalid outcome evidence")
                    resolved.add(event)
                else:
                    raise LedgerError("Unknown entry type")
            except (ValueError, TypeError, KeyError, OverflowError) as exc:
                raise IntegrityError(f"Entry {item['seq']} failed integrity check: {exc}") from exc
            item["payload"] = payload
            rows.append(item)
            previous, last_time = digest, at
        return rows, events, predictions, resolved

    def freeze(self, *, event_id: str, model_id: str, probability: float,
               deadline, features: list[dict]) -> dict:
        """Freeze exactly one forecast per event and versioned model identifier."""
        event_id = _identifier(event_id, "event_id")
        model_id = _identifier(model_id, "model_id")
        probability = _probability(probability)
        deadline = _time(deadline)
        with self._transaction(write=True):
            rows, events, predictions, resolved = self._read_verified()
            at = _time(self.clock())
            if at >= deadline:
                raise LedgerError("The prediction deadline has passed")
            if event_id in resolved or (event_id, model_id) in predictions:
                raise LedgerError("Prediction already exists or event is resolved")
            if event_id in events and events[event_id] != deadline:
                raise LedgerError("Cannot change an existing event deadline")
            payload = {"deadline": deadline, "probability": probability,
                       "features": _features(features, at)}
            return self._append("prediction", event_id, model_id, at, payload, rows)

    def settle(self, *, event_id: str, outcome: int, receipts: list[dict]) -> dict:
        """Record a binary result after its deadline and corroborate declared receipts."""
        event_id = _identifier(event_id, "event_id")
        outcome = _binary(outcome)
        with self._transaction(write=True):
            rows, events, _, resolved = self._read_verified()
            at = _time(self.clock())
            if event_id not in events:
                raise LedgerError("No frozen prediction exists for this event")
            if event_id in resolved:
                raise LedgerError("Event already resolved; history cannot be overwritten")
            deadline = events[event_id]
            if at < deadline:
                raise LedgerError("Cannot resolve an event before its deadline")
            payload = {"outcome": outcome, "receipts": _receipts(receipts, outcome, deadline, at)}
            return self._append("outcome", event_id, None, at, payload, rows)

    def verify(self, *, checkpoint: dict | None = None) -> dict:
        """Replay every entry. Optionally verify an independently retained prefix."""
        with self._transaction():
            rows, events, predictions, resolved = self._read_verified()
            if checkpoint is not None:
                _fields(checkpoint, {"seq", "entry_hash"}, "Checkpoint")
                seq = checkpoint["seq"]
                sha = _digest(checkpoint["entry_hash"])
                if type(seq) is not int or not 0 <= seq <= len(rows):
                    raise IntegrityError("Checkpoint sequence not present")
                expected = rows[seq-1]["entry_hash"] if seq else GENESIS
                if expected != sha:
                    raise IntegrityError("Independent checkpoint mismatch")
            return {"valid": True, "entries": len(rows), "events": len(events),
                    "predictions": len(predictions), "resolved_events": len(resolved),
                    "checkpoint": {"seq": len(rows),
                                   "entry_hash": rows[-1]["entry_hash"] if rows else GENESIS}}

    def report(self, *, bins: int = 10) -> dict:
        """Compute scores only for frozen forecasts with a recorded outcome."""
        if type(bins) is not int or not 2 <= bins <= 100:
            raise LedgerError("bins must be an integer from 2 to 100")
        with self._transaction():
            rows, _, _, _ = self._read_verified()
            outcomes = {r["event_id"]: r["payload"]["outcome"] for r in rows if r["kind"] == "outcome"}
            models = {}
            for r in rows:
                if r["kind"] == "prediction":
                    models.setdefault(r["model_id"], {})[r["event_id"]] = r["payload"]["probability"]
            reports = {}
            for name, forecasts in sorted(models.items()):
                pairs = [(p, outcomes[e]) for e, p in forecasts.items() if e in outcomes]
                buckets = [[] for _ in range(bins)]
                for p, y in pairs:
                    buckets[min(bins - 1, int(p * bins))].append((p, y))
                reports[name] = {"frozen": len(forecasts), "settled": len(pairs),
                                 "unresolved": len(forecasts) - len(pairs),
                                 "coverage": len(pairs) / len(forecasts),
                                 **_metrics(pairs), "calibration": [
                    {"lower": i / bins, "upper": (i+1) / bins, "count": len(bucket),
                     "mean_probability": _mean(p for p, _ in bucket),
                     "observed_rate": _mean(y for _, y in bucket)}
                    for i, bucket in enumerate(buckets)]}
            return {"models": reports, "log_loss_clip": EPSILON,
                    "notes": "Scores are descriptive, not evidence of significance. Empty metrics are null."}

    def compare(self, model_a: str, model_b: str) -> dict:
        """Compare two models on the exact same settled event IDs."""
        model_a = _identifier(model_a, "model_a")
        model_b = _identifier(model_b, "model_b")
        if model_a == model_b:
            raise LedgerError("Choose two different model identifiers")
        with self._transaction():
            rows, _, _, _ = self._read_verified()
            outcomes = {r["event_id"]: r["payload"]["outcome"] for r in rows if r["kind"] == "outcome"}
            forecasts = {model: {r["event_id"]: r["payload"]["probability"] for r in rows
                                if r["kind"] == "prediction" and r["model_id"] == model}
                         for model in (model_a, model_b)}
            a, b = forecasts[model_a], forecasts[model_b]
            common = sorted(a.keys() & b.keys() & outcomes.keys())
            metrics_a = _metrics([(a[e], outcomes[e]) for e in common])
            metrics_b = _metrics([(b[e], outcomes[e]) for e in common])
            return {"model_a": model_a, "model_b": model_b, "paired_events": len(common),
                    "a_settled": len(a.keys() & outcomes.keys()),
                    "b_settled": len(b.keys() & outcomes.keys()),
                    "a": metrics_a, "b": metrics_b,
                    "b_minus_a": {k: metrics_b[k] - metrics_a[k] if common else None for k in metrics_a}}


def _mean(values: Iterable[float]):
    values = list(values)
    return math.fsum(values) / len(values) if values else None


def _metrics(pairs):
    return {"brier": _mean((p-y)**2 for p, y in pairs),
            "log_loss": _mean(-math.log(max(EPSILON, min(1-EPSILON, p if y else 1-p)))
                              for p, y in pairs)}
