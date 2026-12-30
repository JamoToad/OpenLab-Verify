# OpenLab Verify

**Release candidate · 0.1.0rc1**

A small, local-first Python toolkit for measuring binary forecasts against later
outcomes without silently rewriting forecast history.

It's designed for independent developers, researchers, and teams that need a
simple accountability layer alongside an existing model—not another model,
hosted service, or full experiment-tracking platform.

## Why use it?

An evaluation can look impressive when predictions made after an event are
accidentally mixed with earlier predictions, when only successful forecasts are
retained, or when two models are tested on different cases. OpenLab Verify
records a probability before a declared deadline, resolves it when the outcome
is available, and reports exactly which predictions are scored.

- **Freeze:** Save one probability per event and versioned model ID; reject
  forecasts recorded at or after the deadline or inputs declared available in
  the future.
- **Corroborate:** Require at least two agreeing, distinct declared source
  origins with distinct content digests for an outcome.
- **Audit:** Replay an append-only, SHA-256-linked SQLite history; optionally
  validate a checkpoint copied to a separate trusted location.
- **Measure:** Report Brier score, log loss, calibration bins, settlement
  coverage, and unresolved forecasts. Compare models on exactly the same
  settled event IDs.

No runtime Python dependencies outside the standard library. Network access
and API keys are not required. You supply the forecasts and evidence.

## Quick start

Use Python 3.10 or later.

```sh
python -m pip install .
openlab-verify --help
python examples/synthetic_demo.py
python -m unittest discover -s tests -v
```

The demo runs a deterministic **simulation** with synthetic sensor evidence in a
temporary database. It does not predict or claim results from real-world data.
The final output contains the checkpoint, per-model reports, and a paired
comparison. You can run without installing the package using
`PYTHONPATH=src python examples/synthetic_demo.py` on POSIX systems or setting
`$env:PYTHONPATH="src"` in PowerShell first.

### Python API

```python
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from openlab_verify import Ledger

now = datetime.now(timezone.utc)
# In a live application, get the actual decision deadline from the event.
deadline = now + timedelta(hours=1)
snapshot_bytes = b"example input digest, replace with actual source bytes"

with Ledger("forecasts.sqlite3") as db:
    db.freeze(
        event_id="sensor-2028-01-01-hour12",
        model_id="sensor-model:v1",
        probability=0.72,
        deadline=deadline,
        features=[{
            "name": "sensor-snapshot",
            "available_at": now,
            "sha256": sha256(snapshot_bytes).hexdigest(),
        }],
    )
    checkpoint = db.verify()["checkpoint"]

# Copy checkpoint to an independently controlled location, not just the database.
# After the real deadline and receipt of real outcomes, call db.settle(...).
```

Forecasts are binary: choose the definition of a positive outcome in your
application before recording a forecast. Each `event_id` must identify that
exact target and deadline; e.g., "tomorrow-temperature-above-30C/site-7/date".
Use a new `model_id` for each model version, and never reuse an event ID for a
different target. OpenLab Verify cannot infer whether a caller chose an honest
deadline or correctly defined a label.

After the deadline, supply two independent outcome observations:

```python
# receipt_a and receipt_b come from your own evidence collection process.
# Their outcome integers must agree, their origins and content digests must differ,
# and their observed_at timestamps must be between the deadline and now.
with Ledger("forecasts.sqlite3") as db:
    db.settle(event_id=event_id, outcome=actual_outcome,
              receipts=[receipt_a, receipt_b])
    print(db.report())
    print(db.verify(checkpoint=checkpoint))
```

The variables in this second snippet represent real inputs your own application
must provide. See the runnable synthetic demo for a self-contained example.

### Command-line interface

Use real observed timestamps in applications; the following illustrates the
schema, not ready-to-submit observations.

```sh
openlab-verify --db forecasts.sqlite3 freeze --json prediction.json
openlab-verify --db forecasts.sqlite3 settle --json outcome.json
openlab-verify --db forecasts.sqlite3 verify
openlab-verify --db forecasts.sqlite3 verify --checkpoint trusted-checkpoint.json
openlab-verify --db forecasts.sqlite3 report --bins 10
openlab-verify --db forecasts.sqlite3 compare baseline:v1 challenger:v2
```

`freeze` expects a JSON object with `event_id`, `model_id`, `probability` (number
between 0 and 1 inclusive), `deadline` (ISO 8601 with explicit timezone), and
`features` (nonempty array of objects with `name`, `available_at`, and `sha256`).
`settle` expects `event_id`, `outcome` (integer 0 or 1), and `receipts`
(array of at least two objects with `origin`, `observed_at`, `sha256`,
and `outcome`). Every digest is lowercase SHA-256 hex. Use `--json -` to read from
stdin. Successful commands emit JSON; errors exit nonzero.

A checkpoint file is the **nested checkpoint object** from verify output:
`{"seq": 12, "entry_hash": "...64-character hash..." }`.
Store a real checkpoint separately before later changes. The verifier checks
the prefix at that sequence, even if the ledger has grown.

## Metrics and interpretation

For a probability p and observed binary outcome y:

- Brier score = mean squared difference between p and y. Lower is better.
- Log loss = mean negative natural logarithm of the probability assigned to
  the observed outcome, clipped to [1e-15, 1-1e-15] for finite reporting.
- Calibration groups predictions into equal-width probability intervals and
  shows each group's mean predicted probability and observed positive rate.
  The final bin includes 1.0. Empty bins report null means.
- Coverage = settled forecasts divided by frozen forecasts for each model.
  Unresolved forecasts are counted, not silently interpreted as failures or wins.
- Paired comparisons match identical event IDs and report how many settled
  forecasts each model had, how many were actually paired, and B-minus-A score
  differences. Negative differences favor B; they do not establish statistical
  significance or causality.

## Scope and limitations

- This is a **binary forecast evaluation library**, not a model, data scraper,
  trading system, betting tool, hosted infrastructure, or general LLM evaluator.
- The local clock, caller-declared event deadlines, feature availability, source
  identities, content digests and results must be trustworthy. Distinct origin
  strings are not proof of actual independent organizations. The library
  validates declarations, not the original evidence or its authenticity.
- Hash chaining and database triggers detect many accidental or unauthorized
  modifications. A party with full database access can remove safeguards,
  rewrite the chain, or replace the file. A separately retained checkpoint
  makes alteration of the anchored prefix detectable. This is not a trusted
  timestamp service, digital-signature system or tamper-proof storage.
- Version 0.1 uses strict immutable outcomes. Conflicting/corrected outcomes
  are rejected, not overwritten. A versioned correction protocol is future work;
  retain disputed events separately and do not quietly include them as truth.
- Verification replays the whole ledger, including before writes. It favors
  auditability over throughput and is intended for bounded local workloads.
  Large-scale storage, retention, concurrency across hosts, and cryptographic
  receipt authentication are outside this version's scope.
- It cannot detect selectively unrecorded forecasts. External coverage
  manifests and disclosure of missing eligible events remain the caller's job.
- This is an alpha-quality release candidate under the MIT license. It has
  not established external adoption or production reliability. Feedback and
  reproducible bug reports are welcome.

## Development

```sh
python -m pip install -e .
python -m unittest discover -s tests -v
```

See CONTRIBUTING.md, SECURITY.md, and CHANGELOG.md. Use synthetic or openly
licensed data in examples and tests. Never commit credentials, private datasets
or real ledger files.
