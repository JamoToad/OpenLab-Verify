# Contributing

This is an early release candidate licensed under MIT. Contributions and
reproducible feedback are welcome.

## Setup

Use Python 3.10 or newer. No paid services or external data are necessary.

```sh
python -m pip install -e .
python -m unittest discover -s tests -v
python examples/synthetic_demo.py
```

## Changes

- Explain the problem, intended behavior, and limitations.
- Include deterministic tests for failures as well as success.
- Preserve frozen records and avoid silently turning missing outcomes into labels.
- Use synthetic fixtures. Do not include provider credentials, private records,
  copied datasets, or production model parameters.
- Small, reviewable changes are preferred.
- For schema changes document migrations and preserve prior version semantics.
- Disclose use of generated code where appropriate and verify rights before inclusion.

## Review criteria

Correctness, clear scope, honest metrics, time-aware provenance, reproducibility,
and local usability. No feature should imply that source identity, timestamps,
or evidence are verified beyond the checks actually implemented.
