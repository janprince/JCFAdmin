"""The one streak rule the app uses everywhere (D-08).

Any activity keeps the day; the count runs back over consecutive days
ending today, or yesterday while today is still open; a missed day
restarts it. Lifetime totals never drop.

Practice (design 6.9) and learning (Continue learning, course progress)
both count streaks with these helpers, from a set of local calendar
dates, so every screen agrees.
"""
from datetime import timedelta

# Practice streak milestones (D-166): shown as reached or not, no badges.
STREAK_MILESTONES = (7, 21, 40, 108)


def current_streak(days, today):
    """Consecutive days in ``days`` ending ``today`` (or yesterday when
    today has nothing yet). A lapsed streak is 0, never carried."""
    days = set(days)
    if today in days:
        cursor = today
    elif today - timedelta(days=1) in days:
        cursor = today - timedelta(days=1)
    else:
        return 0
    streak = 0
    while cursor in days:
        streak += 1
        cursor -= timedelta(days=1)
    return streak


def runs(days):
    """Each run of consecutive days as ``(first, last)``, oldest first."""
    ordered = sorted(set(days))
    result = []
    for day in ordered:
        if result and day - result[-1][1] == timedelta(days=1):
            result[-1] = (result[-1][0], day)
        else:
            result.append((day, day))
    return result


def longest_streak(days):
    """The longest run of consecutive days ever."""
    return max(((last - first).days + 1 for first, last in runs(days)),
               default=0)


def milestones(days, marks=STREAK_MILESTONES):
    """Each milestone with the first date a streak reached it, or None.

    A milestone once reached stays reached when a later streak breaks
    (design 6.9: "your total days and milestones stay").
    """
    reached = {}
    for first, last in runs(days):
        length = (last - first).days + 1
        for mark in marks:
            if mark <= length:
                date = first + timedelta(days=mark - 1)
                if mark not in reached or date < reached[mark]:
                    reached[mark] = date
    return [{'days': mark, 'reached': mark in reached,
             'reached_on': reached.get(mark)} for mark in marks]
