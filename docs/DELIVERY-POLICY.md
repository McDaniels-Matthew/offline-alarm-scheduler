# Delivery policy — occurrence identity, restart and clock changes

`offline_alarm/delivery.py` decides which occurrences should sound at a given
time. It is a pure function of profiles, a small persisted ledger, the current
time and an IANA timezone. It does not actuate hardware or store anything
itself.

## Occurrence identity

An occurrence key is `identity/local-date/HH:MM`, for example
`work/2027-03-15/06:30`. The key uses the **local** calendar date and the
configured wall time, not the UTC instant:

- One profile produces at most one occurrence per local date (DST gaps are
  skipped and folds use the first instant), so the key is unique.
- A timezone-rule update that moves the UTC instant of a wall time does not
  change the key, so it cannot cause a second delivery.
- Editing a profile to a new wall time creates a new key. If the new time is
  still ahead today, it sounds today even if the old time already sounded.
  Editing back to a time that already passed does not sound.
- Reusing an identity for a different profile on the same day with the same wall
  time is treated as the same occurrence.

## Ledger and evaluation window

The ledger holds `watermark_utc` (the last evaluated instant) and the set of
recently delivered keys. Each evaluation covers the half-open UTC interval
`(watermark, now]`, then advances the watermark to `now`. Consecutive
evaluations neither overlap nor leave gaps, whatever the tick interval.

| Situation | Behavior |
|---|---|
| First run or lost ledger | No retroactive alarms; watermark set to `now`. An alarm whose minute is the exact boot instant does not sound. |
| Occurrence 0 to `grace` old (default 10 min) | Delivered once, late if necessary. |
| Occurrence older than `grace`, within `max_catchup` (default 2 days) | Reported in `missed`; does not sound. |
| Occurrence older than `max_catchup` | Not enumerated. |
| Clock moved backward | `clock_moved_backward` is set; watermark re-armed one microsecond before `now` (so an occurrence at exactly `now` is still evaluated); delivered keys kept. Occurrences already decided due are not decided due again. Occurrences that were only *missed* (for example skipped by a mistaken forward jump) are decided due normally once the corrected clock reaches them. |
| Clock moved forward (manual set, or power restored after an outage) | Everything skipped beyond `grace` is reported as missed; there is no burst of stale alarms. |

Delivered keys are kept for `retention_days` (default 3) local days before
`now`. A backward step larger than that, after a forward evaluation has pruned
the keys, can let an occurrence sound a second time.

## Restart and the commit window

The persisted ledger guarantees that an occurrence is **decided due at most once
per saved ledger**. It cannot guarantee that the alarm physically *sounds* exactly
once: sounding and saving are two separate effects, and a crash between them
leaves one done and the other not. A device has two orders to choose from:

- **Sound, then persist:** a crash between them replays the occurrence after
  restart if still within `grace` (at least once). The tests pin this behavior.
- **Persist, then sound:** a crash between them loses that occurrence (at most once).

For an alarm clock the first order is preferable: a duplicate alarm is a
nuisance, a lost one is a failure. The safety baseline in the research
repository says the same.

## Saved-record format and invalid storage

`DeliveryLedger.to_dict()` writes version 1:

```json
{"version": 1, "watermark_utc": "2027-01-04T12:00:00+00:00",
 "delivered": ["daily/2027-01-04/07:00"]}
```

`DeliveryLedger.from_dict()` accepts only that shape. Every field is required.
`watermark_utc` is an ISO 8601 string with a UTC offset, or `null` for a ledger
that has never been evaluated. `delivered` is a list of unique, canonical key
strings. Anything else (missing or unknown field, wrong type, naive timestamp,
malformed, non-canonical or duplicate key, other version) raises
`LedgerFormatError`, a subclass of `ValueError`.

A missing `delivered` is deliberately an error and not an empty set. A
watermark with no delivered keys is a valid-looking ledger that lets an
occurrence already decided due be decided due again after a backward clock
correction (`test_missing_delivered_field_cannot_allow_replay_after_backward_correction`).

The loader never repairs a record. **Recovering from invalid storage is a
separate policy decision for the caller**, and none is implemented here. The
choices and what each costs:

| Recovery choice | Consequence |
|---|---|
| Start a fresh ledger (`DeliveryLedger()`) | No retroactive alarms. Occurrences that already sounded today can sound again if the clock is later set back past them. |
| Keep the stock daily alarm only, and report the error until the user acknowledges it | Fails safe to a known alarm, but custom profiles stay inactive until then. |
| Refuse to schedule until the user acknowledges it | No duplicates, but risks a missed wake-up. Conflicts with the safety baseline unless another alarm is guaranteed. |

Whichever is chosen, the caller should log the `LedgerFormatError` message and
not overwrite the unreadable record until the decision is made, so it can be
inspected.

## What this does not handle

- **Untrusted clock.** If the device clock resets to an arbitrary epoch after
  power loss, the evaluation sees a large backward step and then schedules
  against that wrong calendar. Deciding whether the clock can be trusted is the
  caller's job and has to come first.
- Snooze, skip-next and one-shot alarms (skip-next can be modelled as
  pre-inserting a key into `delivered`).
- Persistence format, flash wear and power-fail-atomic writes on real hardware.
