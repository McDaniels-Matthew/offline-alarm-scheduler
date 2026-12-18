"""Occurrence identity and restart-safe delivery decisions (original implementation).

Independent host-side reference model; not embedded firmware or a device driver.

The pure scheduler in :mod:`offline_alarm.scheduler` answers "when is the next
alarm?". This module answers "which alarms should sound *now*?", given a small
persisted :class:`DeliveryLedger`. The caller evaluates periodically (for
example once per second or minute), actuates every ``due`` occurrence, and
persists the returned ledger.

Policy summary (see docs/DELIVERY-POLICY.md):

* Identity: an occurrence is identified by profile identity, *local* calendar
  date and configured wall time. One profile yields at most one occurrence per
  local date (DST gaps are skipped, folds use the first instant only).
* Window: each evaluation covers the half-open UTC interval
  ``(watermark, now]`` so consecutive evaluations neither overlap nor leave gaps.
* Lateness: an occurrence up to ``grace`` old is delivered late, once. Older
  occurrences are reported as ``missed`` and do not sound.
* Clock moved backward: the watermark is re-armed just before the new time and
  delivered keys are kept, so an occurrence already decided due is not decided
  due again when the clock passes it a second time.
* Scope: the persisted ledger prevents repeated *decisions*. It cannot make
  physical sounding exactly-once: if the device crashes after sounding but
  before saving the ledger, the old ledger decides the occurrence due again.
* Fresh or lost ledger: no retroactive alarms; scheduling starts from ``now``.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from .scheduler import UTC, AlarmProfile, Occurrence, _resolve_first_real_occurrence

LEDGER_FORMAT_VERSION = 1
_LEDGER_FIELDS = frozenset({'version', 'watermark_utc', 'delivered'})


class LedgerFormatError(ValueError):
    """A saved delivery ledger is missing, malformed or of an unknown version.

    :meth:`DeliveryLedger.from_dict` never repairs a record. What to do with an
    unreadable ledger is the caller's recovery policy (docs/DELIVERY-POLICY.md).
    """


@dataclass(frozen=True, slots=True, order=True)
class OccurrenceKey:
    """Stable identity of one scheduled occurrence, independent of UTC offset."""

    identity: str
    local_date: date
    hour: int
    minute: int

    def __str__(self) -> str:
        return (f'{self.identity}/{self.local_date.isoformat()}/'
                f'{self.hour:02d}:{self.minute:02d}')

    @classmethod
    def parse(cls, text: str) -> 'OccurrenceKey':
        try:
            identity, day, wall = text.rsplit('/', 2)
            hour_text, minute_text = wall.split(':')
            key = cls(identity, date.fromisoformat(day), int(hour_text), int(minute_text))
        except ValueError as exc:
            raise ValueError(f'malformed occurrence key: {text!r}') from exc
        if (not identity.strip() or not 0 <= key.hour <= 23 or not 0 <= key.minute <= 59
                or str(key) != text):
            raise ValueError(f'malformed occurrence key: {text!r}')
        return key


def occurrence_key(occurrence: Occurrence) -> OccurrenceKey:
    """Return the identity used to deduplicate delivery of ``occurrence``."""
    local = occurrence.local
    return OccurrenceKey(occurrence.identity, local.date(), local.hour, local.minute)


def _require_aware(name: str, value: datetime) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f'{name} must be timezone-aware')


def _check_profiles(profiles) -> None:
    ids = [p.identity for p in profiles]
    if len(set(ids)) != len(ids):
        raise ValueError('profile identities must be unique')


def occurrences_between(
    profiles: list[AlarmProfile] | tuple[AlarmProfile, ...],
    start_exclusive: datetime,
    end_inclusive: datetime,
    tz: ZoneInfo,
) -> list[Occurrence]:
    """Return every occurrence with ``start_exclusive < utc <= end_inclusive``.

    Ordered by UTC instant, then profile identity. Uses the same DST policy as
    :func:`offline_alarm.next_occurrences`.
    """
    _require_aware('start_exclusive', start_exclusive)
    _require_aware('end_inclusive', end_inclusive)
    if not isinstance(tz, ZoneInfo):
        raise TypeError('tz must be an IANA ZoneInfo object')
    _check_profiles(profiles)
    start = start_exclusive.astimezone(UTC)
    end = end_inclusive.astimezone(UTC)
    if end <= start:
        return []
    events: list[Occurrence] = []
    day = start.astimezone(tz).date()
    last_day = end.astimezone(tz).date()
    while day <= last_day:
        for profile in profiles:
            if not profile.active_on(day):
                continue
            utc = _resolve_first_real_occurrence(day, profile.hour, profile.minute, tz)
            if utc is None or not start < utc <= end:
                continue
            events.append(Occurrence(profile.identity, utc.astimezone(tz), utc))
        day += timedelta(days=1)
    events.sort(key=lambda o: (o.utc, o.identity))
    return events


@dataclass(frozen=True, slots=True)
class DeliveryLedger:
    """Persisted delivery state: evaluation watermark plus recently delivered keys."""

    watermark_utc: datetime | None = None
    delivered: frozenset[OccurrenceKey] = frozenset()

    def __post_init__(self) -> None:
        if self.watermark_utc is not None:
            _require_aware('watermark_utc', self.watermark_utc)

    def to_dict(self) -> dict:
        return {
            'version': LEDGER_FORMAT_VERSION,
            'watermark_utc': (None if self.watermark_utc is None
                              else self.watermark_utc.astimezone(UTC).isoformat()),
            'delivered': sorted(str(k) for k in self.delivered),
        }

    @classmethod
    def from_dict(cls, data: dict) -> 'DeliveryLedger':
        """Load a record written by :meth:`to_dict`, or raise :class:`LedgerFormatError`.

        Version 1 requires exactly ``version``, ``watermark_utc`` (ISO 8601 with
        UTC offset, or null) and ``delivered`` (a list of unique key strings).
        A missing ``delivered`` is an error, not an empty set: treating it as
        empty would let already-delivered occurrences be decided due again
        after a backward clock correction.
        """
        if not isinstance(data, dict):
            raise LedgerFormatError(f'ledger record must be an object, got {type(data).__name__}')
        version = data.get('version')
        if type(version) is not int or version != LEDGER_FORMAT_VERSION:
            raise LedgerFormatError(f'unsupported ledger version: {version!r}')
        missing = sorted(_LEDGER_FIELDS - data.keys())
        if missing:
            raise LedgerFormatError(f'ledger record missing required field(s): {", ".join(missing)}')
        unknown = sorted(str(k) for k in data.keys() - _LEDGER_FIELDS)
        if unknown:
            raise LedgerFormatError(f'ledger record has unknown field(s): {", ".join(unknown)}')

        raw = data['watermark_utc']
        if raw is None:
            watermark = None
        elif isinstance(raw, str):
            try:
                watermark = datetime.fromisoformat(raw)
            except ValueError as exc:
                raise LedgerFormatError(f'watermark_utc is not ISO 8601: {raw!r}') from exc
            if watermark.utcoffset() is None:
                raise LedgerFormatError(f'watermark_utc lacks a UTC offset: {raw!r}')
        else:
            raise LedgerFormatError(
                f'watermark_utc must be a string or null, got {type(raw).__name__}')

        items = data['delivered']
        if not isinstance(items, list):
            raise LedgerFormatError(f'delivered must be a list, got {type(items).__name__}')
        keys = set()
        for item in items:
            if not isinstance(item, str):
                raise LedgerFormatError(
                    f'delivered entries must be strings, got {type(item).__name__}')
            try:
                key = OccurrenceKey.parse(item)
            except ValueError as exc:
                raise LedgerFormatError(str(exc)) from exc
            if key in keys:
                raise LedgerFormatError(f'duplicate delivered entry: {item!r}')
            keys.add(key)
        return cls(watermark, frozenset(keys))


@dataclass(frozen=True, slots=True)
class DeliveryDecision:
    due: tuple[Occurrence, ...]
    missed: tuple[Occurrence, ...]
    clock_moved_backward: bool
    ledger: DeliveryLedger


def _prune(keys: frozenset[OccurrenceKey], now_utc: datetime, tz: ZoneInfo,
           retention_days: int) -> frozenset[OccurrenceKey]:
    cutoff = now_utc.astimezone(tz).date() - timedelta(days=retention_days)
    return frozenset(k for k in keys if k.local_date >= cutoff)


def evaluate_delivery(
    profiles: list[AlarmProfile] | tuple[AlarmProfile, ...],
    ledger: DeliveryLedger,
    now: datetime,
    tz: ZoneInfo,
    *,
    grace: timedelta = timedelta(minutes=10),
    max_catchup: timedelta = timedelta(days=2),
    retention_days: int = 3,
) -> DeliveryDecision:
    """Decide which occurrences are due at ``now`` and return the next ledger.

    The caller must persist the returned ledger; see the module docstring for
    why that bounds repeated decisions but not physical sounding.

    ``missed`` lists undelivered occurrences older than ``grace`` but no older
    than ``max_catchup``; older ones are not enumerated. Delivered keys are
    retained for ``retention_days`` local days before ``now``, which bounds how
    far a backward clock step can go while still suppressing duplicates.
    """
    _require_aware('now', now)
    if not isinstance(tz, ZoneInfo):
        raise TypeError('tz must be an IANA ZoneInfo object')
    _check_profiles(profiles)
    if grace < timedelta(0):
        raise ValueError('grace must be non-negative')
    if max_catchup < grace:
        raise ValueError('max_catchup must be at least grace')
    if retention_days < 1 or timedelta(days=retention_days) <= max_catchup:
        raise ValueError('retention_days must exceed max_catchup')

    now_utc = now.astimezone(UTC)
    if ledger.watermark_utc is None:
        return DeliveryDecision((), (), False, DeliveryLedger(
            now_utc, _prune(ledger.delivered, now_utc, tz, retention_days)))

    watermark = ledger.watermark_utc.astimezone(UTC)
    moved_backward = now_utc < watermark
    if moved_backward:
        # Re-arm just before the new time so an occurrence at exactly ``now``
        # is still evaluated. Delivered keys are kept, so nothing already
        # decided due can be decided due again.
        watermark = now_utc - timedelta(microseconds=1)

    start = max(watermark, now_utc - max_catchup)
    due: list[Occurrence] = []
    missed: list[Occurrence] = []
    for occurrence in occurrences_between(profiles, start, now_utc, tz):
        if occurrence_key(occurrence) in ledger.delivered:
            continue
        (due if now_utc - occurrence.utc <= grace else missed).append(occurrence)
    delivered = _prune(ledger.delivered | {occurrence_key(o) for o in due},
                       now_utc, tz, retention_days)
    return DeliveryDecision(tuple(due), tuple(missed), moved_backward,
                            DeliveryLedger(now_utc, delivered))
