import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from agate import Table
from agate.data_types import Boolean, DateTime, Number, Text, TimeDelta
from agate.exceptions import DataTypeError
from agate.testcase import AgateTestCase


class TestResample(AgateTestCase):
    def setUp(self):
        self.epoch = datetime.datetime(2021, 1, 1, 0, 0, 0)
        self.column_names = ['device', 'moment', 'reading']
        self.column_types = [Text(), DateTime(), Number()]

    def at(self, **kwargs):
        return self.epoch + datetime.timedelta(**kwargs)

    def hourly(self, count):
        return [self.at(hours=h) for h in range(count + 1)]

    def table(self, rows):
        return Table(rows, self.column_names, self.column_types)

    def test_even_distribution(self):
        table = self.table([
            ['a', self.at(hours=0), 100],
            ['a', self.at(hours=2), 110],
        ])

        result = table.resample('device', 'moment', 'reading', self.hourly(3))

        self.assertColumnNames(result.segments, [
            'device', 'start', 'end', 'start_reading', 'end_reading', 'increment', 'duration', 'status'
        ])
        self.assertColumnTypes(result.segments, [Text, DateTime, DateTime, Number, Number, Number, TimeDelta, Text])
        self.assertColumnNames(result.buckets, [
            'device', 'start', 'end', 'consumption', 'coverage', 'complete'
        ])
        self.assertColumnTypes(result.buckets, [Text, DateTime, DateTime, Number, TimeDelta, Boolean])

        self.assertSequenceEqual(result.segments.rows[0], [
            'a', self.at(hours=0), self.at(hours=2), 100, 110, 10, datetime.timedelta(hours=2), 'ok'
        ])
        self.assertIsInstance(result.segments.rows[0]['increment'], Decimal)

        self.assertRows(result.buckets, [
            ['a', self.at(hours=0), self.at(hours=1), 5, datetime.timedelta(hours=1), True],
            ['a', self.at(hours=1), self.at(hours=2), 5, datetime.timedelta(hours=1), True],
            ['a', self.at(hours=2), self.at(hours=3), None, datetime.timedelta(0), False],
        ])
        self.assertIsInstance(result.buckets.rows[0]['consumption'], Decimal)

    def test_multiple_devices_unsorted(self):
        table = self.table([
            ['b', self.at(hours=1), 105],
            ['a', self.at(hours=1), 15],
            ['a', self.at(hours=0), 10],
            ['b', self.at(hours=0), 100],
        ])

        result = table.resample('device', 'moment', 'reading', self.hourly(2))

        self.assertRows(result.segments, [
            ['a', self.at(hours=0), self.at(hours=1), 10, 15, 5, datetime.timedelta(hours=1), 'ok'],
            ['b', self.at(hours=0), self.at(hours=1), 100, 105, 5, datetime.timedelta(hours=1), 'ok'],
        ])
        self.assertRows(result.buckets, [
            ['a', self.at(hours=0), self.at(hours=1), 5, datetime.timedelta(hours=1), True],
            ['a', self.at(hours=1), self.at(hours=2), None, datetime.timedelta(0), False],
            ['b', self.at(hours=0), self.at(hours=1), 5, datetime.timedelta(hours=1), True],
            ['b', self.at(hours=1), self.at(hours=2), None, datetime.timedelta(0), False],
        ])

    def test_missing_reading(self):
        table = self.table([
            ['a', self.at(hours=0), 0],
            ['a', self.at(hours=1), None],
            ['a', self.at(hours=2), 10],
        ])

        result = table.resample('device', 'moment', 'reading', self.hourly(2))

        self.assertRows(result.segments, [
            ['a', self.at(hours=0), self.at(hours=1), 0, None, None, datetime.timedelta(hours=1), 'missing_reading'],
            ['a', self.at(hours=1), self.at(hours=2), None, 10, None, datetime.timedelta(hours=1), 'missing_reading'],
        ])
        self.assertRows(result.buckets, [
            ['a', self.at(hours=0), self.at(hours=1), None, datetime.timedelta(0), False],
            ['a', self.at(hours=1), self.at(hours=2), None, datetime.timedelta(0), False],
        ])

    def test_missing_timestamp(self):
        table = self.table([
            ['a', self.at(hours=0), 0],
            ['a', None, 5],
            ['a', self.at(hours=1), 10],
        ])

        result = table.resample('device', 'moment', 'reading', self.hourly(1))

        self.assertRows(result.segments, [
            ['a', self.at(hours=0), self.at(hours=1), 0, 10, 10, datetime.timedelta(hours=1), 'ok'],
            ['a', self.at(hours=1), None, 10, 5, None, None, 'missing_timestamp'],
        ])
        self.assertRows(result.buckets, [
            ['a', self.at(hours=0), self.at(hours=1), 10, datetime.timedelta(hours=1), True],
        ])

    def test_reset(self):
        table = self.table([
            ['a', self.at(hours=0), 100],
            ['a', self.at(hours=1), 50],
        ])

        result = table.resample('device', 'moment', 'reading', self.hourly(1))

        self.assertRows(result.segments, [
            ['a', self.at(hours=0), self.at(hours=1), 100, 50, None, datetime.timedelta(hours=1), 'reset'],
        ])
        self.assertRows(result.buckets, [
            ['a', self.at(hours=0), self.at(hours=1), None, datetime.timedelta(0), False],
        ])

    def test_gap(self):
        table = self.table([
            ['a', self.at(hours=0), 0],
            ['a', self.at(hours=3), 30],
            ['a', self.at(hours=4), 35],
        ])

        result = table.resample('device', 'moment', 'reading', self.hourly(4), max_gap=datetime.timedelta(hours=2))

        self.assertRows(result.segments, [
            ['a', self.at(hours=0), self.at(hours=3), 0, 30, None, datetime.timedelta(hours=3), 'gap'],
            ['a', self.at(hours=3), self.at(hours=4), 30, 35, 5, datetime.timedelta(hours=1), 'ok'],
        ])
        self.assertRows(result.buckets, [
            ['a', self.at(hours=0), self.at(hours=1), None, datetime.timedelta(0), False],
            ['a', self.at(hours=1), self.at(hours=2), None, datetime.timedelta(0), False],
            ['a', self.at(hours=2), self.at(hours=3), None, datetime.timedelta(0), False],
            ['a', self.at(hours=3), self.at(hours=4), 5, datetime.timedelta(hours=1), True],
        ])

    def test_duplicate_timestamp(self):
        table = self.table([
            ['a', self.at(hours=0), 0],
            ['a', self.at(hours=0), 5],
            ['a', self.at(hours=1), 10],
        ])

        result = table.resample('device', 'moment', 'reading', self.hourly(1))

        self.assertRows(result.segments, [
            ['a', self.at(hours=0), self.at(hours=0), 0, 5, None, datetime.timedelta(0), 'duplicate_timestamp'],
            ['a', self.at(hours=0), self.at(hours=1), 5, 10, 5, datetime.timedelta(hours=1), 'ok'],
        ])
        self.assertRows(result.buckets, [
            ['a', self.at(hours=0), self.at(hours=1), 5, datetime.timedelta(hours=1), True],
        ])

    def test_zero_consumption_is_zero(self):
        table = self.table([
            ['a', self.at(hours=0), 100],
            ['a', self.at(hours=1), 100],
            ['a', self.at(hours=2), 100],
        ])

        result = table.resample('device', 'moment', 'reading', self.hourly(2), decimal_places=2)

        self.assertRows(result.buckets, [
            ['a', self.at(hours=0), self.at(hours=1), Decimal('0.00'), datetime.timedelta(hours=1), True],
            ['a', self.at(hours=1), self.at(hours=2), Decimal('0.00'), datetime.timedelta(hours=1), True],
        ])
        self.assertIsNotNone(result.buckets.rows[0]['consumption'])

    def test_incomplete_bucket_reports_coverage(self):
        table = self.table([
            ['a', self.at(minutes=30), 0],
            ['a', self.at(hours=1), 10],
        ])

        result = table.resample('device', 'moment', 'reading', self.hourly(1))

        self.assertRows(result.buckets, [
            ['a', self.at(hours=0), self.at(hours=1), None, datetime.timedelta(minutes=30), False],
        ])

    def test_rounding_after_aggregation(self):
        # Each segment spreads an increment of 1 over 3 seconds, so the middle
        # bucket receives 1/3 from each. Rounding each contribution first would
        # give 0.33 + 0.33 = 0.66; aggregating before rounding gives 0.67.
        table = self.table([
            ['a', self.at(seconds=0), 0],
            ['a', self.at(seconds=3), 1],
            ['a', self.at(seconds=6), 2],
        ])
        calendar = [self.at(seconds=s) for s in (0, 2, 4, 6)]

        rounded = table.resample('device', 'moment', 'reading', calendar, decimal_places=2)

        self.assertRows(rounded.buckets, [
            ['a', self.at(seconds=0), self.at(seconds=2), Decimal('0.67'), datetime.timedelta(seconds=2), True],
            ['a', self.at(seconds=2), self.at(seconds=4), Decimal('0.67'), datetime.timedelta(seconds=2), True],
            ['a', self.at(seconds=4), self.at(seconds=6), Decimal('0.67'), datetime.timedelta(seconds=2), True],
        ])

        unrounded = table.resample('device', 'moment', 'reading', calendar)

        third = Decimal(1) / Decimal(3)
        self.assertEqual(unrounded.buckets.rows[0]['consumption'], Decimal(2) / Decimal(3))
        self.assertEqual(unrounded.buckets.rows[1]['consumption'], third + third)

    def test_dst_fall_back_uses_actual_elapsed_time(self):
        tz = ZoneInfo('America/New_York')
        # 2021-11-07 01:00 happens twice: first as EDT (fold=0), then as EST (fold=1).
        before = datetime.datetime(2021, 11, 7, 1, 0, tzinfo=tz, fold=0)
        after = datetime.datetime(2021, 11, 7, 1, 0, tzinfo=tz, fold=1)

        # Rows are deliberately out of order: wall-clock order can not sort them.
        table = self.table([
            ['a', after, 10],
            ['a', before, 0],
        ])

        result = table.resample('device', 'moment', 'reading', [before, after])

        # One actual hour elapsed between the two readings, not zero.
        self.assertRows(result.segments, [
            ['a', before, after, 0, 10, 10, datetime.timedelta(hours=1), 'ok'],
        ])
        self.assertRows(result.buckets, [
            ['a', before, after, 10, datetime.timedelta(hours=1), True],
        ])

    def test_dst_fall_back_day_is_25_hours(self):
        tz = ZoneInfo('America/New_York')
        start = datetime.datetime(2021, 11, 7, 0, 0, tzinfo=tz)
        end = datetime.datetime(2021, 11, 8, 0, 0, tzinfo=tz)

        table = self.table([
            ['a', start, 0],
            ['a', end, 25],
        ])

        result = table.resample('device', 'moment', 'reading', [start, end])

        self.assertRows(result.buckets, [
            ['a', start, end, 25, datetime.timedelta(hours=25), True],
        ])

    def test_readings_outside_calendar(self):
        table = self.table([
            ['a', self.at(hours=-1), 0],
            ['a', self.at(hours=0), 10],
            ['a', self.at(hours=1), 20],
            ['a', self.at(hours=2), 30],
        ])

        result = table.resample('device', 'moment', 'reading', self.hourly(1))

        self.assertEqual(len(result.segments.rows), 3)
        self.assertRows(result.buckets, [
            ['a', self.at(hours=0), self.at(hours=1), 10, datetime.timedelta(hours=1), True],
        ])

    def test_empty(self):
        table = self.table([])

        result = table.resample('device', 'moment', 'reading', self.hourly(1))

        self.assertColumnNames(result.segments, [
            'device', 'start', 'end', 'start_reading', 'end_reading', 'increment', 'duration', 'status'
        ])
        self.assertEqual(len(result.segments.rows), 0)
        self.assertEqual(len(result.buckets.rows), 0)

    def test_input_unchanged(self):
        rows = [
            ['a', self.at(hours=0), 100],
            ['a', self.at(hours=1), 110],
        ]
        table = self.table(rows)
        before = [tuple(row) for row in table.rows]

        table.resample('device', 'moment', 'reading', self.hourly(1))

        self.assertSequenceEqual([tuple(row) for row in table.rows], before)
        self.assertSequenceEqual(table.column_names, self.column_names)

    def test_naive_and_aware_mismatch(self):
        table = self.table([
            ['a', self.at(hours=0), 0],
            ['a', self.at(hours=1), 10],
        ])
        aware = [self.at(hours=0).replace(tzinfo=datetime.timezone.utc),
                 self.at(hours=1).replace(tzinfo=datetime.timezone.utc)]

        with self.assertRaises(ValueError):
            table.resample('device', 'moment', 'reading', aware)

    def test_calendar_validation(self):
        table = self.table([
            ['a', self.at(hours=0), 0],
            ['a', self.at(hours=1), 10],
        ])

        with self.assertRaises(ValueError):
            table.resample('device', 'moment', 'reading', [self.at(hours=0)])

        with self.assertRaises(ValueError):
            table.resample('device', 'moment', 'reading', [self.at(hours=0), self.at(hours=0)])

        with self.assertRaises(ValueError):
            table.resample('device', 'moment', 'reading', [self.at(hours=1), self.at(hours=0)])

        with self.assertRaises(ValueError):
            table.resample('device', 'moment', 'reading', [self.at(hours=0), 'not a datetime'])

    def test_column_type_validation(self):
        table = Table(
            [['a', 'not a datetime', 'not a number']],
            ['device', 'moment', 'reading'],
            [Text(), Text(), Text()]
        )

        with self.assertRaises(DataTypeError):
            table.resample('device', 'moment', 'reading', self.hourly(1))

        table = Table(
            [['a', self.at(hours=0), 'not a number']],
            ['device', 'moment', 'reading'],
            [Text(), DateTime(), Text()]
        )

        with self.assertRaises(DataTypeError):
            table.resample('device', 'moment', 'reading', self.hourly(1))
