"""Occurrences of events in a date range (events calendar, design 8).

An `Activity` that repeats is stored once; the API expands it into the
dated occurrences a range asks for. Expansion happens in the *local*
timezone, so a Sunday sitting at 8:00 stays at 8:00 across a daylight
saving change rather than drifting by an hour.

Programmes are not copied into `Activity`: a published programme with
dates appears as a programme-category entry built from the programme
itself (D-236), so the two can never disagree.
"""
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from django.utils import timezone

# A runaway series (no end date, a long range) still yields a bounded
# list: a year of weekly occurrences is 53.
MAX_OCCURRENCES_PER_SERIES = 60


@dataclass(frozen=True)
class Occurrence:
    """One dated happening of an activity."""

    activity: object
    starts_at: datetime
    ends_at: datetime

    @property
    def sort_key(self):
        return (self.starts_at, self.activity.id)

    @property
    def id(self):
        return self.activity.id


@dataclass(frozen=True)
class ProgrammeEntry:
    """A published programme's dates, as one calendar entry (D-236).

    Its id is the programme's id negated, so it can never collide with an
    activity id in the app's lists, keys or reminder slots.
    """

    program: object
    starts_at: datetime
    ends_at: datetime

    @property
    def sort_key(self):
        return (self.starts_at, self.id)

    @property
    def id(self):
        return -self.program.id


def local_midnight(day):
    tz = timezone.get_current_timezone()
    return timezone.make_aware(datetime.combine(day, time.min), tz)


def _shift(starts_at, days):
    """`starts_at` moved by whole days at the same local wall time."""
    tz = timezone.get_current_timezone()
    local = timezone.localtime(starts_at, tz).replace(tzinfo=None)
    return timezone.make_aware(local + timedelta(days=days), tz)


def _until_bound(activity):
    if activity.repeat_until is None:
        return None
    return local_midnight(activity.repeat_until + timedelta(days=1))


def occurrences(activity, lower, upper):
    """Occurrences of `activity` that overlap [lower, upper).

    A one-off activity yields itself when it overlaps. `lower` is compared
    with the occurrence's *end*, so something still running is kept.
    """
    duration = timedelta(minutes=activity.duration_minutes)
    if not (activity.repeats_weekly or activity.repeats_yearly):
        ends_at = activity.starts_at + duration
        if ends_at > lower and activity.starts_at < upper:
            yield Occurrence(activity, activity.starts_at, ends_at)
        return

    until = _until_bound(activity)
    found = 0
    if activity.repeats_weekly:
        # Skip whole weeks before the range instead of walking them.
        gap = (lower - activity.starts_at - duration).days
        week = max(gap // 7, 0)
        while found < MAX_OCCURRENCES_PER_SERIES:
            start = _shift(activity.starts_at, week * 7)
            week += 1
            if start >= upper or (until is not None and start >= until):
                return
            if start + duration <= lower:
                continue
            found += 1
            yield Occurrence(activity, start, start + duration)
        return

    # Yearly: the same local date every year from the first one. 29
    # February falls on the 28th in other years.
    first = timezone.localtime(activity.starts_at)
    year = max(first.year, timezone.localtime(lower).year - 1)
    while found < MAX_OCCURRENCES_PER_SERIES:
        try:
            local = first.replace(year=year)
        except ValueError:
            local = first.replace(year=year, day=28)
        year += 1
        start = timezone.make_aware(
            local.replace(tzinfo=None), timezone.get_current_timezone())
        if start >= upper or (until is not None and start >= until):
            return
        if start + duration <= lower:
            continue
        found += 1
        yield Occurrence(activity, start, start + duration)


def programme_entry(program, lower, upper):
    """The programme's whole run as one all-day entry, if it overlaps."""
    if program.starts_on is None:
        return None
    last = program.ends_on or program.starts_on
    if last < program.starts_on:
        last = program.starts_on
    starts_at = local_midnight(program.starts_on)
    ends_at = local_midnight(last + timedelta(days=1))
    if ends_at <= lower or starts_at >= upper:
        return None
    return ProgrammeEntry(program, starts_at, ends_at)


def days_covered(starts_at, ends_at, all_day):
    """The local dates an entry is on — every day of a multi-day retreat,
    so the calendar shows it on each (design 8.1)."""
    first = timezone.localtime(starts_at).date()
    last_moment = ends_at - timedelta(microseconds=1)
    last = timezone.localtime(last_moment).date()
    if not all_day and last > first:
        # A timed evening that runs past midnight belongs to its evening.
        span = (ends_at - starts_at)
        if span < timedelta(hours=24):
            last = first
    day = first
    while day <= last:
        yield day
        day += timedelta(days=1)


def month_bounds(first: date):
    next_month = (first.replace(day=28) + timedelta(days=4)).replace(day=1)
    return local_midnight(first), local_midnight(next_month)
