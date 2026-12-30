# Security

Version 0.1 is an early release candidate. If private vulnerability reporting
is available in the repository's Security tab, use that channel for sensitive
reports. Otherwise open a general issue requesting a private contact method,
without disclosing exploit details, credentials, or private data.

## Trust assumptions

The library assumes the caller supplies accurate event deadlines, feature
availability timestamps, content digests, source identities and outcomes.
Never treat the local clock or a source label as cryptographic attestation.
Keep files and database permissions restricted. Do not store sensitive raw
records in ledger identifiers; feature digests can still reveal equality or
be vulnerable to guessing attacks on low-entropy input values.

Retain a checkpoint independently from the ledger. Full-control database
attackers can rewrite history and recompute hashes unless a changed prefix is
anchored separately. Database triggers are integrity safeguards, not an
authorization boundary.

No network requests, API tokens, telemetry, account authentication, or hosted
services are implemented in this candidate.

Do not post credentials or sensitive datasets in issue reports. Include only
minimal, synthetic reproduction steps when describing a defect.
