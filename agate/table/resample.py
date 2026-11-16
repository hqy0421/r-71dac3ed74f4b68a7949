import datetime
from bisect import bisect_right
from collections import namedtuple
from decimal import ROUND_HALF_UP, Decimal

from agate.data_types import Boolean, DateTime, Number, Text, TimeDelta
from agate.exceptions import DataTypeError

UTC = datetime.timezone.utc

#: Statuses that can appear in the ``status`` column of the segments table.
STATUS_OK = 'ok'
STATUS_MISSING_READING = 'missing_reading'
STATUS_MISSING_TIMESTAMP = 'missing_timestamp'
STATUS_RESET = 'reset'
STATUS_GAP = 'gap'
STATUS_DUPLICATE_TIMESTAMP = 'duplicate_timestamp'


class ResampleResult(namedtuple('ResampleResult', ['segments', 'buckets'])):
    """
    The result of :meth:`.Table.resample`: a pair of tables.

    ``segments`` is the auditable list of adjacent reading pairs, one row per
    pair, with their increments and statuses. ``buckets`` is the report of
    consumption per device and calendar bucket.
    """
    __slots__ = ()


def _instant(value):
    """
    Normalize a datetime to the real moment it represents, so that ordering
    and durations are computed by actual elapsed time (timezone rollbacks,
    such as DST fall-back, do not distort them).

    Returns a tuple of the normalized value and whether it is timezone-aware.
    """
    if value.tzinfo is not None and value.tzinfo.utcoffset(value) is not None:
        return value.astimezone(UTC), True

    return value, False


def _microseconds(delta):
    """
    The exact number of microseconds in a :class:`datetime.timedelta`.
    """
    return (delta.days * 86400 + delta.seconds) * 1000000 + delta.microseconds


def resample(self, device_column, timestamp_column, reading_column, calendar, max_gap=None, decimal_places=None):
    """
    Resample cumulative meter readings into consumption per business-calendar
    bucket.

    Meters report cumulative readings, so consumption can not be summed
    directly from them. This method orders the adjacent readings of each
    device by the real moment they were taken and computes the increment of
    each pair. Pairs that span a missing reading, a meter reset (a reading
    lower than the previous one) or an interval longer than ``max_gap`` are
    kept as unknown and contribute nothing. Each valid increment is
    distributed evenly over its interval into the calendar's left-closed,
    right-open buckets, proportional to the actual elapsed time shared with
    each bucket.

    The result is a named tuple of two tables:

    ``segments``
        The auditable consumption segments, with one row per pair of adjacent
        readings and the columns: the device column, ``start``, ``end``,
        ``start_reading``, ``end_reading``, ``increment`` (null unless the
        status is ``ok``), ``duration`` and ``status`` (``ok``,
        ``missing_reading``, ``missing_timestamp``, ``reset``, ``gap`` or
        ``duplicate_timestamp``).

    ``buckets``
        The native calendar bucket report, with one row per device and bucket
        and the columns: the device column, ``start``, ``end``,
        ``consumption``, ``coverage`` and ``complete``. ``coverage`` is the
        effective duration of the bucket covered by valid segments and
        ``complete`` flags buckets that are fully covered. ``consumption`` is
        null for buckets that are not fully covered, while a fully covered
        bucket with no consumption is ``0``.

    All math uses :class:`decimal.Decimal`. If ``decimal_places`` is given,
    each bucket total is rounded (``ROUND_HALF_UP``) only after all of its
    contributions have been aggregated.

    Ordering and durations always use actual elapsed time: timezone-aware
    values are normalized to UTC first, so a timezone rollback (such as a DST
    fall-back) neither shortens nor lengthens an interval. Naive and
    timezone-aware values can not be mixed.

    :param device_column:
        The name of the column identifying the device each reading belongs to.
    :param timestamp_column:
        The name of a :class:`.DateTime` column with the moment each reading
        was taken.
    :param reading_column:
        The name of a :class:`.Number` column with the cumulative reading.
    :param calendar:
        A sequence of at least two :class:`datetime.datetime` boundaries.
        Each pair of consecutive boundaries defines a left-closed, right-open
        bucket. The boundaries must be strictly increasing in time.
    :param max_gap:
        An optional :class:`datetime.timedelta`. Segments spanning a longer
        actual interval are treated as unknown.
    :param decimal_places:
        An optional number of decimal places to round each bucket's total
        consumption to, after aggregation.
    :returns:
        A :class:`.ResampleResult` with ``segments`` and ``buckets`` tables.
    """
    from agate.table import Table

    device_type = self.columns[device_column].data_type
    timestamp_type = self.columns[timestamp_column].data_type
    reading_type = self.columns[reading_column].data_type

    if not isinstance(timestamp_type, DateTime):
        raise DataTypeError('The timestamp column must contain DateTime data.')

    if not isinstance(reading_type, Number):
        raise DataTypeError('The reading column must contain Number data.')

    if max_gap is not None and not isinstance(max_gap, datetime.timedelta):
        raise ValueError('max_gap must be a datetime.timedelta.')

    if decimal_places is not None and not isinstance(decimal_places, int):
        raise ValueError('decimal_places must be an integer.')

    # Normalize the calendar boundaries to real moments.
    boundaries = list(calendar)

    if len(boundaries) < 2:
        raise ValueError('calendar must contain at least two boundary datetimes.')

    instants = []
    awareness = set()

    for boundary in boundaries:
        if not isinstance(boundary, datetime.datetime):
            raise ValueError('calendar boundaries must be datetimes.')

        instant, aware = _instant(boundary)
        instants.append(instant)
        awareness.add(aware)

    for i in range(len(instants) - 1):
        if instants[i + 1] <= instants[i]:
            raise ValueError('calendar boundaries must be strictly increasing in time.')

    # Group the readings by device, keeping each reading's original values.
    devices = {}

    for row in self._rows:
        timestamp = row[timestamp_column]

        if timestamp is None:
            instant = None
        else:
            instant, aware = _instant(timestamp)
            awareness.add(aware)

        device = row[device_column]
        devices.setdefault(device, []).append((instant, timestamp, row[reading_column]))

    if len(awareness) > 1:
        raise ValueError('Naive and timezone-aware datetimes can not be mixed.')

    bucket_count = len(instants) - 1
    bucket_spans = [(instants[i], instants[i + 1]) for i in range(bucket_count)]
    bucket_lengths = [_microseconds(end - start) for start, end in bucket_spans]

    if decimal_places is None:
        quantum = None
    else:
        quantum = Decimal(1).scaleb(-decimal_places)

    segment_rows = []
    bucket_rows = []

    for device in sorted(devices, key=lambda d: (d is None, d)):
        # Order adjacent readings by the real moment they were taken.
        readings = sorted(devices[device], key=lambda r: (r[0] is None, r[0]))
        totals = [Decimal(0)] * bucket_count
        coverage = [0] * bucket_count

        for i in range(len(readings) - 1):
            start_instant, start, start_reading = readings[i]
            end_instant, end, end_reading = readings[i + 1]

            increment = None

            if start_instant is None or end_instant is None:
                status = STATUS_MISSING_TIMESTAMP
                duration = None
            else:
                duration = end_instant - start_instant

                if start_reading is None or end_reading is None:
                    status = STATUS_MISSING_READING
                elif end_reading < start_reading:
                    status = STATUS_RESET
                elif start_instant == end_instant and end_reading != start_reading:
                    status = STATUS_DUPLICATE_TIMESTAMP
                elif max_gap is not None and duration > max_gap:
                    status = STATUS_GAP
                else:
                    status = STATUS_OK
                    increment = end_reading - start_reading

            segment_rows.append([
                device, start, end, start_reading, end_reading, increment, duration, status
            ])

            # Distribute each valid increment evenly over its interval.
            if increment is not None and duration > datetime.timedelta(0):
                length = _microseconds(duration)

                for j in range(max(bisect_right(instants, start_instant) - 1, 0), bucket_count):
                    bucket_start, bucket_end = bucket_spans[j]

                    if bucket_start >= end_instant:
                        break

                    overlap_start = max(start_instant, bucket_start)
                    overlap_end = min(end_instant, bucket_end)

                    if overlap_end > overlap_start:
                        overlap = _microseconds(overlap_end - overlap_start)
                        totals[j] += increment * overlap / length
                        coverage[j] += overlap

        for j in range(bucket_count):
            if coverage[j] >= bucket_lengths[j]:
                consumption = totals[j]

                if quantum is not None:
                    consumption = consumption.quantize(quantum, rounding=ROUND_HALF_UP)

                complete = True
            else:
                consumption = None
                complete = False

            bucket_rows.append([
                device, boundaries[j], boundaries[j + 1], consumption,
                datetime.timedelta(microseconds=coverage[j]), complete
            ])

    segments = Table(
        segment_rows,
        [device_column, 'start', 'end', 'start_reading', 'end_reading', 'increment', 'duration', 'status'],
        [device_type, DateTime(), DateTime(), Number(), Number(), Number(), TimeDelta(), Text()]
    )
    buckets = Table(
        bucket_rows,
        [device_column, 'start', 'end', 'consumption', 'coverage', 'complete'],
        [device_type, DateTime(), DateTime(), Number(), TimeDelta(), Boolean()]
    )

    return ResampleResult(segments, buckets)
