"""Deterministic illustrative demo; no actual observations or live forecasts."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import tempfile

from openlab_verify import Ledger


def main():
    start = datetime(2030, 1, 1, tzinfo=timezone.utc)
    deadline = start + timedelta(hours=1)
    now = start
    cases = [
        ("sim-cold-1", 0.35, 0.20, 0),
        ("sim-warm-2", 0.55, 0.80, 1),
        ("sim-warm-3", 0.60, 0.75, 1),
        ("sim-cold-4", 0.45, 0.30, 0),
        ("sim-pending-5", 0.45, 0.55, None),
    ]

    def digest(text):
        return sha256(text.encode()).hexdigest()

    with tempfile.TemporaryDirectory() as folder:
        with Ledger(Path(folder)/"synthetic.sqlite3", clock=lambda: now) as db:
            for event, a, b, _ in cases:
                for model, p in [("baseline:v1", a), ("challenger:v2", b)]:
                    db.freeze(event_id=event, model_id=model, probability=p, deadline=deadline,
                              features=[{"name": "simulated-input", "available_at": now,
                                         "sha256": digest(event + "-inputs")}])
            frozen_checkpoint = db.verify()["checkpoint"]
            now = deadline + timedelta(minutes=5)
            for event, _, _, outcome in cases:
                if outcome is None:
                    continue
                db.settle(event_id=event, outcome=outcome, receipts=[
                    {"origin": source, "observed_at": now,
                     "sha256": digest(source + event + str(outcome)), "outcome": outcome}
                    for source in ("synthetic-sensor-a", "synthetic-sensor-b")])
            print(json.dumps({
                "type": "SYNTHETIC_SIMULATION_NOT_REAL_WORLD_EVIDENCE",
                "integrity": db.verify(checkpoint=frozen_checkpoint),
                "report": db.report(bins=5),
                "paired_comparison": db.compare("baseline:v1", "challenger:v2"),
            }, indent=2))


if __name__ == "__main__":
    main()
