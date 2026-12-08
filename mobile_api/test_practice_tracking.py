"""Practice phase 2 (designs 6.7–6.10, 6.17): today, calendar, streak,
statistics, history and the member's weekly goal (D-164), plus the one
streak rule shared with learning (D-08)."""
from datetime import date, datetime, timedelta

from django.test import SimpleTestCase
from django.utils import timezone
from rest_framework.test import APITestCase

from members.models import Contact
from practices.models import Practice, PracticeLog, PracticePreference

from .models import MobileToken
from .streaks import current_streak, longest_streak, milestones, runs

API = '/api/mobile/v1/'


class StreakRuleTests(SimpleTestCase):
    """The shared helper (D-08) used by practice and learning alike."""

    today = date(2026, 12, 4)

    def _days(self, *offsets):
        return {self.today - timedelta(days=o) for o in offsets}

    def test_counts_back_from_today(self):
        self.assertEqual(current_streak(self._days(0, 1, 2), self.today), 3)

    def test_today_still_open_counts_from_yesterday(self):
        self.assertEqual(current_streak(self._days(1, 2), self.today), 2)

    def test_a_missed_day_restarts(self):
        self.assertEqual(current_streak(self._days(2, 3), self.today), 0)
        self.assertEqual(current_streak(self._days(0, 2, 3), self.today), 1)

    def test_no_days_is_zero(self):
        self.assertEqual(current_streak(set(), self.today), 0)
        self.assertEqual(longest_streak(set()), 0)

    def test_longest_and_runs(self):
        days = self._days(0, 1, 5, 6, 7, 8)
        self.assertEqual(longest_streak(days), 4)
        self.assertEqual(len(runs(days)), 2)

    def test_milestones_stay_reached_after_a_break(self):
        start = date(2026, 1, 1)
        days = {start + timedelta(days=i) for i in range(21)}
        days |= self._days(0, 1)
        marks = {m['days']: m for m in milestones(days)}
        self.assertTrue(marks[7]['reached'])
        self.assertEqual(marks[7]['reached_on'], date(2026, 1, 7))
        self.assertTrue(marks[21]['reached'])
        self.assertEqual(marks[21]['reached_on'], date(2026, 1, 21))
        self.assertFalse(marks[40]['reached'])
        self.assertIsNone(marks[108]['reached_on'])


class PracticeTrackingTests(APITestCase):
    def setUp(self):
        self.member = Contact.objects.create(
            full_name='Ama Tracker', phone='+233200000081',
            email='ama-tracker@example.com', is_active=True,
            is_member=True, is_student=True)
        self.other = Contact.objects.create(
            full_name='Esi Other', phone='+233200000082',
            email='esi-tracker@example.com', is_active=True,
            is_member=True, is_student=True)
        self.balanced = Practice.objects.create(
            title='Balanced-State Practice', category='breath', minutes=20,
            audience='members')
        self.stillness = Practice.objects.create(
            title='Morning Stillness', category='meditation', minutes=10,
            audience='public')
        self.today = timezone.localdate()

    def _auth(self, contact=None):
        token = MobileToken.issue(contact or self.member)
        return {'HTTP_AUTHORIZATION': f'Bearer {token.access_token}'}

    def _get(self, path, contact=None, status=200):
        res = self.client.get(f'{API}{path}', **self._auth(contact))
        self.assertEqual(res.status_code, status, res.content)
        return res.json()

    def _log(self, day, minutes=10, kind='guided', practice=None, hour=None,
             contact=None, **extra):
        started = None
        if hour is not None:
            started = timezone.make_aware(
                datetime(day.year, day.month, day.day, hour, 0))
        return PracticeLog.objects.create(
            contact=contact or self.member, date=day, minutes=minutes,
            kind=kind, practice=practice, started_at=started, **extra)

    # --- signed-in only ---

    def test_every_tracking_endpoint_needs_sign_in(self):
        for path in ('practice/today/', 'practice/calendar/',
                     'practice/streak/', 'practice/stats/',
                     'practice/history/', 'practice/preferences/'):
            res = self.client.get(f'{API}{path}')
            self.assertEqual(res.status_code, 401, path)

    # --- today (6.7) ---

    def test_today_lists_sessions_in_time_order_with_goal(self):
        self._log(self.today, 15, 'timer', hour=21)
        self._log(self.today, 20, 'guided', self.balanced, hour=6)
        self._log(self.today - timedelta(days=1), 10)
        self._log(self.today, 99, contact=self.other)

        data = self._get('practice/today/')
        self.assertEqual(data['minutes'], 35)
        self.assertEqual(
            [s['kind'] for s in data['sessions']], ['guided', 'timer'])
        self.assertEqual(data['sessions'][0]['practice_title'],
                         'Balanced-State Practice')
        self.assertEqual(data['sessions'][0]['practice_category'], 'breath')
        self.assertEqual(len(data['week']), 7)
        self.assertEqual(data['weekly_goal'], 5)
        self.assertEqual(data['streak_days'], 2)
        self.assertFalse(data['goal_met'])

    # --- calendar (6.8) ---

    def test_calendar_sums_minutes_per_day_for_the_month(self):
        first = self.today.replace(day=1)
        self._log(first, 10)
        self._log(first, 15)
        self._log(first - timedelta(days=1), 30)  # last month
        data = self._get(f'practice/calendar/?month={first:%Y-%m}')
        self.assertEqual(data['month'], f'{first:%Y-%m}')
        self.assertEqual(data['days'], [
            {'date': first.isoformat(), 'minutes': 25, 'count': 2}])
        self.assertEqual(data['days_practised'], 1)
        self.assertEqual(data['total_minutes'], 25)

    def test_calendar_rejects_a_bad_month(self):
        self._get('practice/calendar/?month=december', status=400)

    # --- streak (6.9) ---

    def test_streak_current_longest_total_and_milestones(self):
        for offset in range(8):
            self._log(self.today - timedelta(days=offset))
        old = self.today - timedelta(days=100)
        for offset in range(21):
            self._log(old - timedelta(days=offset))
        data = self._get('practice/streak/')
        self.assertEqual(data['current'], 8)
        self.assertEqual(data['longest'], 21)
        self.assertEqual(data['total_days'], 29)
        self.assertTrue(data['done_today'])
        marks = {m['days']: m for m in data['milestones']}
        self.assertTrue(marks[7]['reached'])
        self.assertTrue(marks[21]['reached'])
        self.assertFalse(marks[40]['reached'])
        self.assertEqual(marks[40]['to_go'], 32)
        self.assertEqual(marks[108]['to_go'], 100)

    def test_a_broken_streak_is_zero_but_totals_stay(self):
        self._log(self.today - timedelta(days=3))
        data = self._get('practice/streak/')
        self.assertEqual(data['current'], 0)
        self.assertEqual(data['total_days'], 1)
        self.assertEqual(data['longest'], 1)

    # --- statistics (6.10) ---

    def test_week_stats_totals_top_and_time_of_day(self):
        monday = self.today - timedelta(days=self.today.weekday())
        self._log(monday, 20, 'guided', self.balanced, hour=6)
        self._log(monday, 20, 'guided', self.balanced, hour=6)
        self._log(monday, 15, 'timer', hour=21)
        data = self._get('practice/stats/?range=week')
        self.assertEqual(data['total_minutes'], 55)
        self.assertEqual(data['sessions'], 3)
        self.assertEqual(data['days'], 1)
        self.assertEqual(data['average_minutes'], 18)
        self.assertEqual(len(data['series']), 7)
        self.assertEqual(data['series'][0]['minutes'], 55)
        top = data['most_practised']
        self.assertEqual(top[0]['title'], 'Balanced-State Practice')
        self.assertEqual(top[0]['count'], 2)
        self.assertEqual(top[1]['kind'], 'timer')
        self.assertEqual(data['time_of_day']['early_morning'], 2)
        self.assertEqual(data['time_of_day']['night'], 1)
        self.assertEqual(data['peak_time_of_day'], 'early_morning')

    def test_month_and_year_series_shapes(self):
        month = self._get('practice/stats/?range=month')
        self.assertGreaterEqual(len(month['series']), 4)
        self.assertLessEqual(len(month['series']), 6)
        year = self._get('practice/stats/?range=year')
        self.assertEqual(len(year['series']), 12)
        self.assertIsNone(year['peak_time_of_day'])
        self._get('practice/stats/?range=decade', status=400)

    # --- history (6.17) ---

    def test_history_filters_by_kind_and_carries_mood_and_note(self):
        self._log(self.today, 20, 'guided', self.balanced, mood='calm',
                  note='Less wandering.')
        self._log(self.today, 15, 'timer')
        self._log(self.today, 5, 'guided', contact=self.other,
                  practice=self.balanced)
        data = self._get('practice/history/?kind=guided')
        self.assertEqual(len(data['results']), 1)
        self.assertEqual(data['results'][0]['mood'], 'calm')
        self.assertEqual(data['results'][0]['note'], 'Less wandering.')
        self.assertFalse(data['has_next'])
        month = f'{self.today:%Y-%m}'
        self.assertEqual(data['months'][month],
                         {'days': 1, 'minutes': 20, 'sessions': 1})
        self._get('practice/history/?kind=dance', status=400)

    def test_history_pages_and_a_single_day(self):
        for i in range(32):
            self._log(self.today - timedelta(days=i))
        first = self._get('practice/history/')
        self.assertEqual(len(first['results']), 30)
        self.assertTrue(first['has_next'])
        second = self._get('practice/history/?page=2')
        self.assertEqual(len(second['results']), 2)
        self.assertFalse(second['has_next'])
        day = self._get(f'practice/history/?date={self.today.isoformat()}')
        self.assertEqual(len(day['results']), 1)

    # --- weekly goal (D-164) ---

    def test_weekly_goal_defaults_to_five_and_can_be_set(self):
        self.assertEqual(self._get('practice/preferences/')['weekly_goal'], 5)
        res = self.client.patch(f'{API}practice/preferences/',
                                {'weekly_goal': 3}, format='json',
                                **self._auth())
        self.assertEqual(res.status_code, 200)
        self.assertEqual(
            PracticePreference.objects.get(contact=self.member).weekly_goal,
            3)
        self.assertEqual(self._get('practice/summary/')['weekly_goal'], 3)
        self.assertEqual(self._get('practice/today/')['weekly_goal'], 3)
        # The other member keeps the default.
        self.assertEqual(
            self._get('practice/preferences/', self.other)['weekly_goal'], 5)

    def test_weekly_goal_must_be_one_to_seven(self):
        for value in (0, 8, 'many'):
            res = self.client.patch(f'{API}practice/preferences/',
                                    {'weekly_goal': value}, format='json',
                                    **self._auth())
            self.assertEqual(res.status_code, 400, value)
