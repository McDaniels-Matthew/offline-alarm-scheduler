"""Occurrence identity and delivery-decision tests, independent of device firmware."""
from datetime import date, datetime, timedelta, timezone
import json
import unittest
from zoneinfo import ZoneInfo

from offline_alarm import (AlarmProfile, DeliveryLedger, EVERY_DAY, LedgerFormatError, Occurrence,
                           OccurrenceKey, WEEKDAYS, WEEKENDS, evaluate_delivery, occurrence_key,
                           occurrences_between)

EASTERN = ZoneInfo('America/New_York')
UTC = timezone.utc


def at(*args):
    return datetime(*args, tzinfo=EASTERN)


def utc(*args):
    return datetime(*args, tzinfo=UTC)


def walls(occurrences):
    return [(o.identity, o.local.strftime('%Y-%m-%d %H:%M'), o.local.fold) for o in occurrences]


class Clock:
    """Drives evaluate_delivery like a device main loop and records outcomes."""

    def __init__(self, profiles, watermark=None, **options):
        self.profiles = profiles
        self.ledger = DeliveryLedger(watermark)
        self.options = options
        self.due, self.missed, self.backward = [], [], 0

    def tick(self, now):
        decision = evaluate_delivery(self.profiles, self.ledger, now, EASTERN, **self.options)
        self.ledger = decision.ledger
        self.due.extend(decision.due)
        self.missed.extend(decision.missed)
        self.backward += decision.clock_moved_backward
        return decision

    def run(self, start, stop, step=timedelta(minutes=1)):
        now = start
        while now <= stop:
            self.tick(now)
            now += step


class OccurrenceKeyTests(unittest.TestCase):
    def test_round_trip_including_separator_in_identity(self):
        key = OccurrenceKey('bed/room', date(2027, 3, 14), 3, 0)
        self.assertEqual('bed/room/2027-03-14/03:00', str(key))
        self.assertEqual(key, OccurrenceKey.parse(str(key)))

    def test_malformed_keys_rejected(self):
        for text in ('', 'a', 'a/2027-03-14', '/2027-03-14/07:00', 'a/2027-02-30/07:00',
                     'a/2027-03-14/24:00', 'a/2027-03-14/07-00', 'a/2027-03-14/7:05',
                     'a/2027-03-14/07: 5', 'a/20270314/07:00'):
            with self.subTest(text=text), self.assertRaises(ValueError):
                OccurrenceKey.parse(text)

    def test_key_uses_local_wall_time_not_utc_offset(self):
        # A timezone-rule update can move the UTC instant of the same wall time;
        # the identity must not change, or the alarm could sound twice.
        local = at(2027, 6, 1, 7, 0)
        a = Occurrence('work', local, local.astimezone(UTC))
        b = Occurrence('work', local.replace(tzinfo=timezone(timedelta(hours=-5))),
                       utc(2027, 6, 1, 12, 0))
        self.assertEqual(occurrence_key(a), occurrence_key(b))


class WindowTests(unittest.TestCase):
    def test_half_open_window_has_no_gap_or_overlap(self):
        p = [AlarmProfile('a', 7, 0)]
        alarm = at(2027, 1, 4, 7, 0)
        self.assertEqual(1, len(occurrences_between(p, alarm - timedelta(seconds=1), alarm, EASTERN)))
        self.assertEqual([], occurrences_between(p, alarm, alarm + timedelta(hours=1), EASTERN))
        self.assertEqual([], occurrences_between(p, alarm, alarm - timedelta(hours=1), EASTERN))


class DeliveryTests(unittest.TestCase):
    daily7 = [AlarmProfile('daily', 7, 0)]

    def test_fresh_ledger_is_not_retroactive(self):
        decision = evaluate_delivery(self.daily7, DeliveryLedger(), at(2027, 1, 4, 7, 5), EASTERN)
        self.assertEqual(((), ()), (decision.due, decision.missed))
        self.assertEqual(at(2027, 1, 4, 7, 5), decision.ledger.watermark_utc)

    def test_on_time_delivery_happens_once(self):
        clock = Clock(self.daily7, at(2027, 1, 4, 6, 59))
        for now in (at(2027, 1, 4, 7, 0), at(2027, 1, 4, 7, 0), at(2027, 1, 4, 7, 1)):
            clock.tick(now)
        self.assertEqual([('daily', '2027-01-04 07:00', 0)], walls(clock.due))
        self.assertEqual([], clock.missed)

    def test_restart_within_grace_delivers_late_once(self):
        before = DeliveryLedger(at(2027, 1, 4, 6, 55))
        restored = DeliveryLedger.from_dict(json.loads(json.dumps(before.to_dict())))
        self.assertEqual(before, restored)
        clock = Clock(self.daily7)
        clock.ledger = restored
        clock.tick(at(2027, 1, 4, 7, 3))   # power returned 3 minutes late
        clock.tick(at(2027, 1, 4, 7, 4))
        self.assertEqual([('daily', '2027-01-04 07:00', 0)], walls(clock.due))

    def test_restart_beyond_grace_reports_missed_without_sounding(self):
        clock = Clock(self.daily7, at(2027, 1, 4, 6, 55))
        clock.tick(at(2027, 1, 4, 8, 0))
        self.assertEqual([], clock.due)
        self.assertEqual([('daily', '2027-01-04 07:00', 0)], walls(clock.missed))

    def test_unpersisted_delivery_replays_at_least_once(self):
        # If the device sounds the alarm but loses power before saving the new
        # ledger, the old ledger replays it: at-least-once, never silently lost.
        old = DeliveryLedger(at(2027, 1, 4, 6, 59))
        first = evaluate_delivery(self.daily7, old, at(2027, 1, 4, 7, 0), EASTERN)
        replay = evaluate_delivery(self.daily7, old, at(2027, 1, 4, 7, 2), EASTERN)
        self.assertEqual(walls(first.due), walls(replay.due))
        after_save = evaluate_delivery(self.daily7, first.ledger, at(2027, 1, 4, 7, 2), EASTERN)
        self.assertEqual((), after_save.due)

    def test_manual_forward_jump_reports_missed_and_does_not_burst(self):
        profiles = [AlarmProfile('am', 7, 0), AlarmProfile('pm', 21, 0)]
        clock = Clock(profiles, at(2027, 1, 4, 6, 0))
        clock.tick(at(2027, 1, 6, 6, 0))   # clock set two days ahead
        self.assertEqual([], clock.due)
        self.assertEqual(['am', 'pm', 'am', 'pm'], [o.identity for o in clock.missed])

    def test_backward_step_after_delivery_does_not_repeat(self):
        clock = Clock(self.daily7, at(2027, 1, 4, 6, 59))
        clock.tick(at(2027, 1, 4, 7, 0))
        clock.tick(at(2027, 1, 4, 6, 30))  # user sets the clock back
        clock.run(at(2027, 1, 4, 6, 31), at(2027, 1, 4, 7, 30))
        self.assertEqual(1, clock.backward)
        self.assertEqual([('daily', '2027-01-04 07:00', 0)], walls(clock.due))

    def test_backward_correction_rearms_an_alarm_skipped_by_a_bad_jump(self):
        clock = Clock(self.daily7, at(2027, 1, 4, 6, 0))
        clock.tick(at(2027, 1, 4, 9, 0))   # mistaken jump: 07:00 reported missed
        clock.tick(at(2027, 1, 4, 6, 50))  # corrected
        clock.run(at(2027, 1, 4, 6, 51), at(2027, 1, 4, 7, 5))
        self.assertEqual(1, len(clock.missed))
        self.assertEqual([('daily', '2027-01-04 07:00', 0)], walls(clock.due))

    def test_backward_step_to_exact_alarm_instant_still_delivers(self):
        clock = Clock(self.daily7, at(2027, 1, 4, 6, 0))
        clock.tick(at(2027, 1, 4, 6, 30))
        clock.tick(at(2027, 1, 4, 9, 0))    # mistaken jump: 07:00 missed
        decision = clock.tick(at(2027, 1, 4, 7, 0))   # corrected to the exact minute
        self.assertTrue(decision.clock_moved_backward)
        clock.run(at(2027, 1, 4, 7, 1), at(2027, 1, 4, 7, 10))
        self.assertEqual([('daily', '2027-01-04 07:00', 0)], walls(clock.due))

    def test_profile_time_edit_after_delivery(self):
        clock = Clock(self.daily7, at(2027, 1, 4, 6, 59))
        clock.tick(at(2027, 1, 4, 7, 0))
        clock.profiles = [AlarmProfile('daily', 7, 30)]   # later time: new occurrence today
        clock.run(at(2027, 1, 4, 7, 1), at(2027, 1, 4, 7, 40))
        clock.profiles = [AlarmProfile('daily', 7, 0)]    # back to a time already passed
        clock.run(at(2027, 1, 4, 7, 41), at(2027, 1, 4, 8, 0))
        self.assertEqual(['07:00', '07:30'], [o.local.strftime('%H:%M') for o in clock.due])

    def test_midnight_boundary_keys_belong_to_their_local_dates(self):
        profiles = [AlarmProfile('late', 23, 59), AlarmProfile('midnight', 0, 0)]
        clock = Clock(profiles, at(2027, 1, 4, 23, 57))
        clock.run(at(2027, 1, 4, 23, 58), at(2027, 1, 5, 0, 2))
        self.assertEqual([('late', '2027-01-04 23:59', 0), ('midnight', '2027-01-05 00:00', 0)],
                         walls(clock.due))
        self.assertEqual({date(2027, 1, 4), date(2027, 1, 5)},
                         {occurrence_key(o).local_date for o in clock.due})

    def test_spring_forward_gap_is_skipped_and_post_gap_time_sounds_once(self):
        # 2027-03-14 02:00 EST jumps to 03:00 EDT in New York.
        profiles = [AlarmProfile('gap', 2, 30), AlarmProfile('after', 3, 0)]
        clock = Clock(profiles, utc(2027, 3, 14, 6, 50))
        clock.run(utc(2027, 3, 14, 6, 51), utc(2027, 3, 15, 7, 0))
        self.assertEqual([('after', '2027-03-14 03:00', 0), ('gap', '2027-03-15 02:30', 0),
                          ('after', '2027-03-15 03:00', 0)], walls(clock.due))
        self.assertEqual('2027-03-14T07:00:00+00:00', clock.due[0].utc.isoformat())
        self.assertEqual([], clock.missed)

    def test_fall_back_repeated_hour_sounds_once(self):
        # 2027-11-07 02:00 EDT falls back to 01:00 EST: 01:30 occurs twice on the wall.
        clock = Clock([AlarmProfile('fold', 1, 30)], utc(2027, 11, 7, 4, 59))
        clock.run(utc(2027, 11, 7, 5, 0), utc(2027, 11, 7, 8, 0))
        self.assertEqual([('fold', '2027-11-07 01:30', 0)], walls(clock.due))
        self.assertEqual('2027-11-07T05:30:00+00:00', clock.due[0].utc.isoformat())

    def test_fall_back_manual_set_back_during_repeat_does_not_repeat(self):
        clock = Clock([AlarmProfile('fold', 1, 30)], utc(2027, 11, 7, 5, 29))
        clock.tick(utc(2027, 11, 7, 5, 30))
        clock.tick(utc(2027, 11, 7, 5, 10))   # set back to 01:10 EDT
        clock.run(utc(2027, 11, 7, 5, 11), utc(2027, 11, 7, 7, 0))
        self.assertEqual(1, len(clock.due))

    def test_two_weeks_across_both_transitions_each_occurrence_decided_once(self):
        profiles = [AlarmProfile('work', 6, 30, WEEKDAYS), AlarmProfile('weekend', 1, 30, WEEKENDS),
                    AlarmProfile('gap', 2, 15, EVERY_DAY)]
        for start, stop in ((at(2027, 3, 8, 0, 0), at(2027, 3, 21, 23, 59)),
                            (at(2027, 11, 1, 0, 0), at(2027, 11, 14, 23, 59))):
            with self.subTest(start=start.date()):
                clock = Clock(profiles, start - timedelta(minutes=1))
                clock.run(start, stop)
                expected = occurrences_between(profiles, start - timedelta(minutes=1), stop, EASTERN)
                self.assertEqual(walls(expected), walls(clock.due))
                keys = [occurrence_key(o) for o in clock.due]
                self.assertEqual(len(keys), len(set(keys)))
                self.assertEqual([], clock.missed)
                self.assertEqual(10 + 4 + 14 - (start.month == 3), len(keys))

    def test_delivered_keys_are_pruned_to_retention_window(self):
        clock = Clock(self.daily7, at(2027, 1, 1, 0, 0))
        clock.run(at(2027, 1, 1, 0, 0), at(2027, 1, 10, 8, 0), step=timedelta(hours=1))
        self.assertEqual(10, len(clock.due))
        self.assertEqual({date(2027, 1, d) for d in (7, 8, 9, 10)},
                         {k.local_date for k in clock.ledger.delivered})


class ValidationTests(unittest.TestCase):
    profiles = [AlarmProfile('a', 7, 0)]

    def test_bad_arguments_rejected(self):
        now = at(2027, 1, 4, 7, 0)
        cases = [({'now': datetime(2027, 1, 4, 7, 0)}, ValueError),
                 ({'grace': timedelta(seconds=-1)}, ValueError),
                 ({'max_catchup': timedelta(minutes=1)}, ValueError),
                 ({'retention_days': 2}, ValueError),
                 ({'profiles': [AlarmProfile('a', 7, 0), AlarmProfile('a', 8, 0)]}, ValueError),
                 ({'tz': UTC}, TypeError)]
        for override, error in cases:
            args = {'profiles': self.profiles, 'ledger': DeliveryLedger(), 'now': now, 'tz': EASTERN}
            args.update(override)
            with self.subTest(override=override), self.assertRaises(error):
                evaluate_delivery(**args)

    def test_ledger_validation(self):
        with self.assertRaises(ValueError):
            DeliveryLedger(datetime(2027, 1, 4))


class LedgerRecordTests(unittest.TestCase):
    daily7 = [AlarmProfile('daily', 7, 0)]
    good = {'version': 1, 'watermark_utc': '2027-01-04T12:00:00+00:00',
            'delivered': ['daily/2027-01-04/07:00']}

    def saved_after_delivery(self):
        clock = Clock(self.daily7, at(2027, 1, 4, 6, 59))
        clock.tick(at(2027, 1, 4, 7, 0))
        self.assertEqual(1, len(clock.due))
        return json.loads(json.dumps(clock.ledger.to_dict()))

    def test_missing_delivered_field_cannot_allow_replay_after_backward_correction(self):
        record = self.saved_after_delivery()
        corrected = at(2027, 1, 4, 6, 50)   # clock set back after the 07:00 delivery

        # Intact record: the backward correction does not replay 07:00.
        clock = Clock(self.daily7)
        clock.ledger = DeliveryLedger.from_dict(record)
        clock.tick(corrected)
        clock.run(corrected + timedelta(minutes=1), at(2027, 1, 4, 7, 30))
        self.assertEqual([], clock.due)

        # Hazard being guarded: the same watermark with an empty delivered set
        # (what a lenient loader would build) does replay 07:00.
        lenient = DeliveryLedger(datetime.fromisoformat(record['watermark_utc']))
        clock = Clock(self.daily7)
        clock.ledger = lenient
        clock.tick(corrected)
        clock.run(corrected + timedelta(minutes=1), at(2027, 1, 4, 7, 30))
        self.assertEqual([('daily', '2027-01-04 07:00', 0)], walls(clock.due))

        # So a record missing 'delivered' must be rejected, not loaded as empty.
        del record['delivered']
        with self.assertRaisesRegex(LedgerFormatError, 'missing required field.*delivered'):
            DeliveryLedger.from_dict(record)

    def test_missing_watermark_field_is_rejected(self):
        record = dict(self.good)
        del record['watermark_utc']
        with self.assertRaisesRegex(LedgerFormatError, 'missing required field.*watermark_utc'):
            DeliveryLedger.from_dict(record)

    def test_valid_records_load(self):
        self.assertEqual(1, len(DeliveryLedger.from_dict(self.good).delivered))
        fresh = DeliveryLedger.from_dict({'version': 1, 'watermark_utc': None, 'delivered': []})
        self.assertEqual(DeliveryLedger(), fresh)

    def test_malformed_records_raise_ledger_format_error(self):
        def with_(**changes):
            record = dict(self.good)
            record.update(changes)
            return record
        cases = {
            'not an object (None)': None,
            'not an object (list)': [self.good],
            'version missing': {k: v for k, v in self.good.items() if k != 'version'},
            'version as string': with_(version='1'),
            'version as bool': with_(version=True),
            'version unknown': with_(version=2),
            'unknown field': with_(extra=1),
            'watermark as number': with_(watermark_utc=1_799_000_000),
            'watermark not ISO': with_(watermark_utc='yesterday'),
            'watermark naive': with_(watermark_utc='2027-01-04T12:00:00'),
            'delivered null': with_(delivered=None),
            'delivered string': with_(delivered='daily/2027-01-04/07:00'),
            'delivered object': with_(delivered={'daily/2027-01-04/07:00': True}),
            'delivered entry not string': with_(delivered=[7]),
            'delivered entry malformed': with_(delivered=['daily/2027-01-04']),
            'delivered entry non-canonical': with_(delivered=['daily/2027-01-04/7:00']),
            'delivered entry duplicate': with_(delivered=['daily/2027-01-04/07:00'] * 2),
        }
        for name, record in cases.items():
            with self.subTest(name), self.assertRaises(LedgerFormatError) as ctx:
                DeliveryLedger.from_dict(record)
            self.assertIsInstance(ctx.exception, ValueError)

    def test_round_trip_of_evaluated_ledger(self):
        record = self.saved_after_delivery()
        self.assertEqual(record, DeliveryLedger.from_dict(record).to_dict())


if __name__ == '__main__':
    unittest.main()
