# Test plan and deployment gates

## Automated reference tests

- Weekday vs weekend selection and independent profile enable flags
- Correct next occurrence ordering in UTC from any aware starting time
- Strict comparison with the search boundary (no occurrence at or before the instant)
- Nonexistent spring-forward local time is skipped, later dates remain schedulable
- Fall-back local time resolves to the first instance only
- Midnight/date rollover and timezone conversion behavior
- Invalid hours, minutes, masks, naive datetimes, and duplicated profile IDs are rejected
- Occurrence keys: round trip, local-wall identity independent of UTC offset
- Delivery: once on time, late within grace after restart, missed beyond grace, no burst after forward jump, no repeat after backward step, re-arm after a mistaken jump is corrected, profile edits, midnight boundary
- Saved ledger records: every field required and type-checked; a missing `delivered` field is rejected because loading it as empty would allow replay after a backward clock correction
- Delivery across both DST transitions, including a two-week minute-by-minute simulation in which every occurrence is decided due exactly once (no crashes simulated)

## Not yet demonstrated

- RTC calendar initialization and retention under power interruptions
- NVS schema compatibility, endurance and recovery of partially written settings
- Power-fail-atomic persistence of the delivery ledger on real storage (the model only pins at-least-once replay when the ledger is not saved)
- Battery, power failure, motor and chime behavior
- DFU protocol and recovery guarantees; manufacturer hardware integration

## Future test gates

1. Add property-based tests and clock-simulation runs spanning multiple years.
2. Specify occurrence-ledger transactional semantics in a design review.
3. Prototype the scheduling core in original C/C++ against a desktop harness.
4. Validate target-specific calendar, flash endurance, actual USB protocol and full hardware recovery **in a separate authorized offline environment**.
