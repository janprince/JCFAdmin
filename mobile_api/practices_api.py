"""Mobile practice API (designs 4.9 and 6.1–6.6): today's practice, streak,
weekly goal, the practice library and its detail, and session logging.

Logs carry a kind (guided / timer / logged), an optional mood and a private
note (D-163). A students-only practice tied to a later journey level is
locked until the student reaches that level; free and members' practices
are never locked (D-167).
"""
import calendar
from datetime import date as date_cls
from datetime import timedelta

from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import serializers
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from practices.models import (LENGTH_BANDS, WEEKLY_GOAL_RANGE, Practice,
                              PracticeLog, PracticePreference,
                              weekly_goal_for)

from . import tiers
from .authentication import IsStudent, MobileTokenAuthentication
from .streaks import current_streak, longest_streak, milestones

# The longest session a log may claim, in minutes.
MAX_LOG_MINUTES = 600
NOTE_MAX = 1000


def _audiences_for(contact):
    return tiers.attendable_audiences(contact)


class PracticeAccess:
    """Level numbers and the caller's reached levels, worked out once per
    request.

    A practice's level is a module of a course; its number is the module's
    place among the series' published modules ("Level 2"). The caller has
    reached a level when their open enrolment on that series is at it or
    past it.
    """

    def __init__(self, contact):
        self.contact = contact
        self._numbers = {}  # series id -> {module id: number}
        self._reached = None  # series id -> reached level number

    def level_number(self, practice):
        module = practice.level
        if module is None:
            return None
        series_id = module.series_id
        if series_id not in self._numbers:
            modules = module.series.modules.filter(
                is_published=True).order_by('order', 'id')
            self._numbers[series_id] = {
                m.id: n for n, m in enumerate(modules, 1)}
        return self._numbers[series_id].get(module.id)

    def _reached_levels(self):
        if self._reached is not None:
            return self._reached
        self._reached = {}
        if self.contact is None:
            return self._reached
        # Imported here: the student home imports this module.
        from studies.models import Enrolment

        from .student_home_api import _lesson_state, _levels

        for enrolment in (Enrolment.objects.filter(contact=self.contact)
                          .select_related('series')):
            if not enrolment.is_open or enrolment.series_id is None:
                continue
            levels = _levels(enrolment)
            if not levels:
                continue
            lessons, completed, nxt = _lesson_state(self.contact, enrolment)
            if nxt is None:
                # Every lesson done: the whole journey is open.
                reached = max(levels.values()) if lessons else 0
            else:
                reached = levels.get(nxt.module_id, 0)
            series_id = enrolment.series_id
            self._reached[series_id] = max(
                self._reached.get(series_id, 0), reached)
        return self._reached

    def locked(self, practice):
        """D-167: only a students-only practice tied to a level the caller
        has not reached."""
        if practice.audience != Practice.Audience.STUDENTS:
            return False
        number = self.level_number(practice)
        if number is None:
            return False
        reached = self._reached_levels().get(practice.level.series_id, 0)
        return reached < number


def _practice_json(practice, access=None):
    access = access or PracticeAccess(None)
    number = access.level_number(practice)
    locked = access.locked(practice)
    module = practice.level
    return {
        'id': practice.id,
        'slug': practice.slug,
        'title': practice.title,
        'description': practice.description,
        'category': practice.category,
        'minutes': practice.minutes,
        'length': practice.length_band,
        # A locked practice does not hand out its audio.
        'audio_url': '' if locked else practice.resolved_audio_url,
        # Who may open it (public / members / students) and the derived
        # "Free" flag the library badges read (design 4.9).
        'audience': practice.audience,
        'is_free': practice.is_free,
        'image_url': practice.image.url if practice.image else '',
        'guide': practice.guide,
        'languages': list(practice.languages or []),
        'steps': list(practice.steps or []),
        # "Level 2" / "Opens at Level 3" (design 6.2).
        'level': None if module is None or number is None else {
            'number': number,
            'title': module.title,
            'series_slug': module.series.slug,
        },
        'locked': locked,
    }


def _practices_for(contact):
    return (Practice.objects
            .filter(is_active=True, audience__in=_audiences_for(contact))
            .select_related('level__series'))


def _practice_days(contact):
    """Every day the member has practised (D-08: any log keeps the day)."""
    return set(PracticeLog.objects.filter(contact=contact)
               .values_list('date', flat=True).distinct())


def _streak(contact, today):
    """Consecutive practice days ending today (or yesterday when today is
    still open) — the shared rule in ``streaks`` (D-08)."""
    return current_streak(_practice_days(contact), today)


def _contact_of(request):
    token = getattr(request, 'auth', None)
    return token.contact if token is not None else None


class PracticeListView(APIView):
    """GET /practices/?category=breath&length=short — the practice library
    for the caller's audience. Public, so guests can see (and try) the
    free intro practices.

    ``category`` is meditation / breath / body / sleep; ``length`` is
    short (up to 10 min), medium (11–20) or long (over 20) (D-162).
    """

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [AllowAny]

    def get(self, request):
        contact = _contact_of(request)
        practices = _practices_for(contact)
        category = request.query_params.get('category')
        if category in Practice.Category.values:
            practices = practices.filter(category=category)
        band = LENGTH_BANDS.get(request.query_params.get('length') or '')
        if band:
            low, high = band
            practices = practices.filter(minutes__gte=low)
            if high is not None:
                practices = practices.filter(minutes__lte=high)
        access = PracticeAccess(contact)
        return Response(
            {'results': [_practice_json(p, access) for p in practices]})


class PracticeDetailView(APIView):
    """GET /practices/<slug>/ — one practice (design 6.3). Not found when
    the caller may not open its audience; ``locked`` when it waits for a
    later level."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [AllowAny]

    def get(self, request, slug):
        contact = _contact_of(request)
        practice = get_object_or_404(_practices_for(contact), slug=slug)
        return Response(_practice_json(practice, PracticeAccess(contact)))


class PracticeSummaryView(APIView):
    """GET /practice/summary/ — streak, this week, today's practice."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsStudent]

    def get(self, request):
        contact = request.member
        today = timezone.localdate()
        monday = today - timedelta(days=today.weekday())
        access = PracticeAccess(contact)

        practices = list(_practices_for(contact))

        week_logs = PracticeLog.objects.filter(
            contact=contact, date__gte=monday, date__lte=monday + timedelta(days=6))
        counts = {}
        for log in week_logs:
            counts[log.date] = counts.get(log.date, 0) + 1

        week = []
        for i in range(7):
            day = monday + timedelta(days=i)
            week.append({
                'date': day,
                'count': counts.get(day, 0),
                'done': counts.get(day, 0) > 0,
            })
        total = sum(d['count'] for d in week)
        done_days = sum(1 for d in week if d['done'])

        # Today's practice is one the caller can actually begin.
        open_ones = [p for p in practices if not access.locked(p)]
        todays = None
        if open_ones:
            todays = open_ones[today.toordinal() % len(open_ones)]

        goal = weekly_goal_for(contact)
        return Response({
            'streak_days': _streak(contact, today),
            'week': week,
            'week_total': total,
            'week_days_done': done_days,
            # The member's own goal (D-164), 1–7 days, default 5.
            'weekly_goal': goal,
            'goal_percent': round(min(done_days, goal) * 100 / goal),
            'done_today': counts.get(today, 0) > 0,
            'todays_practice': _practice_json(todays, access) if todays else None,
            'practices': [_practice_json(p, access) for p in practices],
        })


def _log_time(log):
    """When the session happened: its start, else when it was logged."""
    return timezone.localtime(log.started_at or log.created_at)


def _log_json(log):
    return {
        'id': log.id,
        'kind': log.kind,
        'practice_id': log.practice_id,
        'practice_title': log.practice.title if log.practice else '',
        'date': log.date,
        'started_at': log.started_at.isoformat() if log.started_at else None,
        'created_at': log.created_at.isoformat() if log.created_at else None,
        'practice_category': log.practice.category if log.practice else '',
        'minutes': log.minutes,
        'mood': log.mood,
        'note': log.note,
    }


class LogCreateSerializer(serializers.Serializer):
    practice_id = serializers.IntegerField(required=False, allow_null=True)
    # Older apps sent only practice_id from "Mark as done": a hand log.
    kind = serializers.ChoiceField(
        choices=PracticeLog.Kind.values, required=False,
        default=PracticeLog.Kind.LOGGED)
    minutes = serializers.IntegerField(
        required=False, allow_null=True, min_value=1,
        max_value=MAX_LOG_MINUTES)
    started_at = serializers.DateTimeField(required=False, allow_null=True)
    mood = serializers.ChoiceField(
        choices=PracticeLog.Mood.values, required=False, allow_blank=True)
    note = serializers.CharField(
        required=False, allow_blank=True, max_length=NOTE_MAX, trim_whitespace=True)

    def validate_started_at(self, value):
        # A few minutes of clock drift is fine; the future is not.
        if value and value > timezone.now() + timedelta(minutes=5):
            raise serializers.ValidationError('Cannot log a future session.')
        return value


class LogUpdateSerializer(serializers.Serializer):
    mood = serializers.ChoiceField(
        choices=PracticeLog.Mood.values, required=False, allow_blank=True)
    note = serializers.CharField(
        required=False, allow_blank=True, max_length=NOTE_MAX, trim_whitespace=True)


class PracticeLogView(APIView):
    """POST /practice/log/ {practice_id?, kind?, minutes?, started_at?,
    mood?, note?} — record a session (D-163).

    A guided session needs its practice; a timer or hand log may have none.
    The day is the start's local date, else today.
    """

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsStudent]

    def post(self, request):
        contact = request.member
        data = LogCreateSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        values = data.validated_data

        practice = None
        practice_id = values.get('practice_id')
        if practice_id:
            practice = _practices_for(contact).filter(pk=practice_id).first()
            if practice is None:
                return Response({'detail': 'Practice not found.'}, status=404)
            if PracticeAccess(contact).locked(practice):
                return Response(
                    {'detail': 'This practice opens at a later level.'},
                    status=403)
        kind = values.get('kind') or PracticeLog.Kind.LOGGED
        if kind == PracticeLog.Kind.GUIDED and practice is None:
            return Response(
                {'practice_id': ['A guided session needs its practice.']},
                status=400)

        minutes = values.get('minutes') or (practice.minutes if practice else 0)
        if minutes <= 0:
            return Response({'minutes': ['How long did you practise?']},
                            status=400)
        started_at = values.get('started_at')
        day = (timezone.localdate(started_at) if started_at
               else timezone.localdate())
        log = PracticeLog.objects.create(
            contact=contact,
            practice=practice,
            kind=kind,
            date=day,
            started_at=started_at,
            minutes=minutes,
            mood=values.get('mood', ''),
            note=values.get('note', ''),
        )
        # A practice day may complete a level's practice-days requirement.
        from .journey import sync_after_activity
        sync_after_activity(contact)
        return Response(
            {
                'id': log.id,
                'streak_days': _streak(contact, timezone.localdate()),
                'logged': True,
                'log': _log_json(log),
            },
            status=201,
        )


class PracticeLogDetailView(APIView):
    """PATCH /practice/logs/<id>/ {mood?, note?} — add a mood or note after
    the session (an empty note clears it). DELETE removes the entry.
    Only the member's own logs: anyone else's reads as not found."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsStudent]

    def _log(self, request, pk):
        return get_object_or_404(
            PracticeLog.objects.select_related('practice'),
            pk=pk, contact=request.member)

    def patch(self, request, pk):
        log = self._log(request, pk)
        data = LogUpdateSerializer(data=request.data, partial=True)
        data.is_valid(raise_exception=True)
        fields = []
        for field in ('mood', 'note'):
            if field in data.validated_data:
                setattr(log, field, data.validated_data[field])
                fields.append(field)
        if fields:
            log.save(update_fields=fields)
        return Response(_log_json(log))

    def delete(self, request, pk):
        self._log(request, pk).delete()
        return Response(status=204)


# ---------------------------------------------------------------------------
# Tracking (designs 6.7–6.10, 6.17): today, calendar, streak, statistics,
# history, and the member's weekly goal (D-164). Signed-in only; every
# query is the caller's own logs.
# ---------------------------------------------------------------------------

HISTORY_PAGE_SIZE = 30
STAT_RANGES = ('week', 'month', 'year')
TOP_PRACTICES = 5

# Time of day by the session's local start hour (design 6.10): early
# morning is before 7 AM.
TIME_OF_DAY = (
    ('early_morning', 4, 7),
    ('morning', 7, 12),
    ('afternoon', 12, 17),
    ('evening', 17, 21),
    ('night', 21, 28),  # 21:00–04:00, wrapping midnight
)


def _time_of_day(hour):
    for name, start, end in TIME_OF_DAY:
        if start <= hour < end or start <= hour + 24 < end:
            return name
    return 'night'


def _logs(contact):
    return (PracticeLog.objects.filter(contact=contact)
            .select_related('practice'))


def _week_strip(contact, today):
    """This week, Monday first, with minutes and sessions per day."""
    monday = today - timedelta(days=today.weekday())
    rows = _logs(contact).filter(
        date__gte=monday, date__lte=monday + timedelta(days=6))
    minutes, counts = {}, {}
    for log in rows:
        minutes[log.date] = minutes.get(log.date, 0) + log.minutes
        counts[log.date] = counts.get(log.date, 0) + 1
    return [{
        'date': day,
        'minutes': minutes.get(day, 0),
        'count': counts.get(day, 0),
        'done': counts.get(day, 0) > 0,
    } for day in (monday + timedelta(days=i) for i in range(7))]


def _sorted_by_time(logs):
    return sorted(logs, key=_log_time)


class PracticeTodayView(APIView):
    """GET /practice/today/ — the daily tracker (design 6.7): today's
    minutes and sessions (time, kind, practice), this week's strip and
    the weekly goal's progress."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsStudent]

    def get(self, request):
        contact = request.member
        today = timezone.localdate()
        sessions = _sorted_by_time(_logs(contact).filter(date=today))
        week = _week_strip(contact, today)
        done_days = sum(1 for d in week if d['done'])
        goal = weekly_goal_for(contact)
        return Response({
            'date': today,
            'minutes': sum(log.minutes for log in sessions),
            'sessions': [_log_json(log) for log in sessions],
            'streak_days': _streak(contact, today),
            'week': week,
            'week_days_done': done_days,
            'week_minutes': sum(d['minutes'] for d in week),
            'weekly_goal': goal,
            'goal_met': done_days >= goal,
            'goal_percent': round(min(done_days, goal) * 100 / goal),
        })


def _parse_month(value, today):
    """``YYYY-MM`` -> the first of that month; today's month when absent.
    None when it does not parse."""
    if not value:
        return today.replace(day=1)
    try:
        year, month = (int(part) for part in value.split('-'))
        return date_cls(year, month, 1)
    except (TypeError, ValueError):
        return None


class PracticeCalendarView(APIView):
    """GET /practice/calendar/?month=YYYY-MM — a month heatmap (design
    6.8): minutes and sessions for each day practised."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsStudent]

    def get(self, request):
        contact = request.member
        first = _parse_month(request.query_params.get('month'),
                             timezone.localdate())
        if first is None:
            return Response({'month': ['Use YYYY-MM.']}, status=400)
        last = first.replace(
            day=calendar.monthrange(first.year, first.month)[1])
        by_day = {}
        for log in _logs(contact).filter(date__gte=first, date__lte=last):
            row = by_day.setdefault(log.date, {'minutes': 0, 'count': 0})
            row['minutes'] += log.minutes
            row['count'] += 1
        days = [{'date': day, **by_day[day]} for day in sorted(by_day)]
        return Response({
            'month': first.strftime('%Y-%m'),
            'days': days,
            'days_practised': len(days),
            'total_minutes': sum(d['minutes'] for d in days),
            'sessions': sum(d['count'] for d in days),
        })


class PracticeStreakView(APIView):
    """GET /practice/streak/ — streak details (design 6.9): current and
    longest streak, total days, and the 7/21/40/108 milestones with the
    date each was first reached (D-166: reached or not, no badges)."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsStudent]

    def get(self, request):
        contact = request.member
        today = timezone.localdate()
        days = _practice_days(contact)
        current = current_streak(days, today)
        return Response({
            'current': current,
            'longest': longest_streak(days),
            'total_days': len(days),
            'done_today': today in days,
            'last_practised': max(days) if days else None,
            'milestones': [{
                **mark,
                'to_go': 0 if mark['reached'] else max(
                    mark['days'] - current, 0),
            } for mark in milestones(days)],
        })


def _period(name, today):
    """The first and last day of this week, month or year."""
    if name == 'week':
        start = today - timedelta(days=today.weekday())
        return start, start + timedelta(days=6)
    if name == 'month':
        start = today.replace(day=1)
        return start, start.replace(
            day=calendar.monthrange(today.year, today.month)[1])
    return date_cls(today.year, 1, 1), date_cls(today.year, 12, 31)


def _series(name, start, end, logs):
    """Minutes per bar: days of the week, weeks (from Monday) of the
    month, months of the year."""
    if name == 'week':
        buckets = [(start + timedelta(days=i),) * 2 for i in range(7)]
    elif name == 'month':
        buckets = []
        cursor = start - timedelta(days=start.weekday())
        while cursor <= end:
            buckets.append((cursor, cursor + timedelta(days=6)))
            cursor += timedelta(days=7)
    else:
        buckets = [
            (date_cls(start.year, m, 1),
             date_cls(start.year, m, calendar.monthrange(start.year, m)[1]))
            for m in range(1, 13)]
    series = []
    for first, last in buckets:
        rows = [log for log in logs if first <= log.date <= last]
        series.append({
            'start': first,
            'end': last,
            'minutes': sum(log.minutes for log in rows),
            'sessions': len(rows),
        })
    return series


class PracticeStatsView(APIView):
    """GET /practice/stats/?range=week|month|year — statistics (design
    6.10) for this week, month or year: totals, average session, the most
    practised practices, the time-of-day split and a series for the
    chart."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsStudent]

    def get(self, request):
        contact = request.member
        name = request.query_params.get('range') or 'week'
        if name not in STAT_RANGES:
            return Response(
                {'range': [f'Use {", ".join(STAT_RANGES)}.']}, status=400)
        start, end = _period(name, timezone.localdate())
        logs = list(_logs(contact).filter(date__gte=start, date__lte=end))
        sessions = len(logs)
        total = sum(log.minutes for log in logs)

        # Most practised: by practice, and timer / hand logs with no
        # practice grouped by their kind.
        top = {}
        for log in logs:
            key = (log.practice_id, '' if log.practice_id else log.kind)
            row = top.setdefault(key, {
                'practice_id': log.practice_id,
                'title': log.practice.title if log.practice else '',
                'kind': log.kind,
                'count': 0,
                'minutes': 0,
            })
            row['count'] += 1
            row['minutes'] += log.minutes
        most = sorted(top.values(),
                      key=lambda r: (-r['count'], -r['minutes'], r['title']))

        split = {name_: 0 for name_, _, _ in TIME_OF_DAY}
        for log in logs:
            if log.started_at:
                split[_time_of_day(
                    timezone.localtime(log.started_at).hour)] += 1
        peak = max(split, key=split.get) if any(split.values()) else None

        return Response({
            'range': name,
            'start': start,
            'end': end,
            'total_minutes': total,
            'sessions': sessions,
            'days': len({log.date for log in logs}),
            'average_minutes': round(total / sessions) if sessions else 0,
            'most_practised': most[:TOP_PRACTICES],
            'time_of_day': split,
            'peak_time_of_day': peak,
            'series': _series(name, start, end, logs),
        })


class PracticeHistoryView(APIView):
    """GET /practice/history/?kind=guided|timer|logged&page=1&date=
    YYYY-MM-DD — every session, newest first (design 6.17), with mood and
    note (private to the member, D-163). ``months`` totals each month on
    the page (days, minutes, sessions) for its heading; ``date`` keeps
    one day (the calendar's day sheet, 6.8)."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsStudent]

    def get(self, request):
        contact = request.member
        params = request.query_params
        logs = _logs(contact)
        kind = params.get('kind') or ''
        if kind:
            if kind not in PracticeLog.Kind.values:
                return Response({'kind': ['Unknown kind.']}, status=400)
            logs = logs.filter(kind=kind)
        day = params.get('date')
        if day:
            try:
                logs = logs.filter(date=date_cls.fromisoformat(day))
            except ValueError:
                return Response({'date': ['Use YYYY-MM-DD.']}, status=400)
        try:
            page = max(int(params.get('page') or 1), 1)
        except ValueError:
            page = 1
        logs = logs.order_by('-date', '-started_at', '-created_at', '-id')
        offset = (page - 1) * HISTORY_PAGE_SIZE
        rows = list(logs[offset:offset + HISTORY_PAGE_SIZE + 1])
        has_next = len(rows) > HISTORY_PAGE_SIZE
        rows = rows[:HISTORY_PAGE_SIZE]

        months = {}
        for first in sorted({log.date.replace(day=1) for log in rows}):
            last = first.replace(
                day=calendar.monthrange(first.year, first.month)[1])
            month_logs = list(logs.filter(date__gte=first, date__lte=last)
                              .values_list('date', 'minutes'))
            months[first.strftime('%Y-%m')] = {
                'days': len({d for d, _ in month_logs}),
                'minutes': sum(m for _, m in month_logs),
                'sessions': len(month_logs),
            }
        return Response({
            'results': [_log_json(log) for log in rows],
            'page': page,
            'has_next': has_next,
            'months': months,
        })


class PreferenceSerializer(serializers.Serializer):
    weekly_goal = serializers.IntegerField(
        min_value=WEEKLY_GOAL_RANGE[0], max_value=WEEKLY_GOAL_RANGE[1])


class PracticePreferenceView(APIView):
    """GET/PATCH /practice/preferences/ {weekly_goal} — the member's
    weekly goal, 1–7 days (D-164), kept on the server so it follows them
    to a new phone. Reminders stay on the device (D-171)."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsStudent]

    def get(self, request):
        return Response({'weekly_goal': weekly_goal_for(request.member)})

    def patch(self, request):
        data = PreferenceSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        pref, _ = PracticePreference.objects.get_or_create(
            contact=request.member)
        pref.weekly_goal = data.validated_data['weekly_goal']
        pref.save(update_fields=['weekly_goal', 'updated_at'])
        return Response({'weekly_goal': pref.weekly_goal})
