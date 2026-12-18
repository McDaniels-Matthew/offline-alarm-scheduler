# Changelog

## Unreleased

- Add occurrence identity and a restart-safe delivery decision (`offline_alarm/delivery.py`) with grace-period, missed-alarm and backward-clock policy, documented in `docs/DELIVERY-POLICY.md`. Saved ledger records are strictly validated (`LedgerFormatError`); recovery from invalid storage is left to an explicit caller policy.
- Document the timezone database dependency for reliable Windows execution.
- Add strict test execution with failure on skipped tests.
- Extend synthetic DST, ordering, local-calendar and query-validation tests.
- Add Windows/Linux GitHub Actions tests and publication-audit matrix.
- Clarify the project overview, setup instructions and CI scope.

## 0.1.0 — initial research reference

- Original timezone-aware recurring scheduler with weekday bitmasks and independent profiles.
- Deterministic DST gap/fold policy and associated unit tests.
- Sanitized architecture, provenance, research methodology and test plan.
- Git audit helper to identify high-risk files before publication.

No hardware integration or modified vendor firmware is included.
