"""Events calendar (design 8, D-14, D-234–D-238): categories, recurrence,
my-centre filter, special days, programme entries, centre events."""
from datetime import date, datetime, time, timedelta

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from activities import recurrence
from activities.models import Activity
from centres.models import Centre
from members.models import Contact
from mobile_api.models import MobileToken
from programs.models import Program


def make_contact(phone, centre=None, **flags):
    return Contact.objects.create(
        full_name=f'Test {phone}', phone=phone,
        email=f'{phone.strip("+")}@example.com', is_active=True,
        centre=centre, **flags)


def make_centre(name='Accra Centre', **kwargs):
    defaults = dict(
        name=name, location='Accra', address='East Legon',
        description='', leader_name='Brother Yaw Darko',
        leader_title='Centre leader', contact_email='accra@example.com',
        contact_phone='+233201234567', latitude='5.636000',
        longitude='-0.161000')
    defaults.update(kwargs)
    return Centre.objects.create(**defaults)


def local(day, hour=0, minute=0):
    return timezone.make_aware(
        datetime.combine(day, time(hour, minute)),
        timezone.get_current_timezone())


def make_activity(**kwargs):
    defaults = dict(
        title='Gathering', starts_at=timezone.now() + timedelta(days=2),
        duration_minutes=60, activity_format=Activity.Format.IN_PERSON,
        venue='Hall')
    defaults.update(kwargs)
    return Activity.objects.create(**defaults)


class ApiCase(TestCase):
    url_name = 'mobile_api:activities_upcoming'

    def get(self, contact=None, url=None, **params):
        headers = {}
        if contact is not None:
            token = MobileToken.issue(contact)
            headers['HTTP_AUTHORIZATION'] = f'Bearer {token.access_token}'
        return self.client.get(url or reverse(self.url_name), params,
                               **headers)


# ---------------------------------------------------------------------------
# model
# ---------------------------------------------------------------------------

class CategoryTests(TestCase):
    def test_blank_category_is_derived_on_save(self):
        self.assertEqual(make_activity().category, 'centre')
        online = make_activity(activity_format=Activity.Format.ONLINE)
        self.assertEqual(online.category, 'online')

    def test_programme_link_makes_a_programme_event(self):
        program = Program.objects.create(title='Retreat', year=2026)
        self.assertEqual(make_activity(program=program).category,
                         'programme')

    def test_special_day_is_always_public_and_all_day(self):
        day = make_activity(category='special_day', audience='students')
        self.assertEqual(day.audience, 'public')
        self.assertTrue(day.all_day)

    def test_weekly_recurrence_text(self):
        sunday = date(2026, 12, 6)  # a Sunday
        a = make_activity(starts_at=local(sunday, 8), repeats_weekly=True)
        self.assertEqual(a.recurrence_text(), 'Every Sunday · 08:00')


# ---------------------------------------------------------------------------
# recurrence expansion
# ---------------------------------------------------------------------------

class RecurrenceTests(TestCase):
    def test_weekly_series_expands_into_each_week_in_range(self):
        start = local(date(2026, 11, 1), 8)  # Sunday
        a = make_activity(starts_at=start, repeats_weekly=True)
        lower, upper = local(date(2026, 12, 1)), local(date(2027, 1, 1))
        found = list(recurrence.occurrences(a, lower, upper))
        self.assertEqual([o.starts_at.day for o in found], [6, 13, 20, 27])
        self.assertTrue(all(
            timezone.localtime(o.starts_at).hour == 8 for o in found))

    def test_weekly_series_stops_at_repeat_until(self):
        a = make_activity(starts_at=local(date(2026, 12, 6), 8),
                          repeats_weekly=True,
                          repeat_until=date(2026, 12, 13))
        found = list(recurrence.occurrences(
            a, local(date(2026, 12, 1)), local(date(2027, 1, 1))))
        self.assertEqual(len(found), 2)

    def test_series_is_capped(self):
        a = make_activity(starts_at=local(date(2020, 1, 5), 8),
                          repeats_weekly=True)
        found = list(recurrence.occurrences(
            a, local(date(2020, 1, 1)), local(date(2030, 1, 1))))
        self.assertEqual(len(found), recurrence.MAX_OCCURRENCES_PER_SERIES)

    def test_yearly_special_day_recurs_every_year(self):
        a = make_activity(category='special_day',
                          starts_at=local(date(2024, 12, 24)),
                          duration_minutes=1440, repeats_yearly=True)
        found = list(recurrence.occurrences(
            a, local(date(2026, 12, 1)), local(date(2027, 1, 1))))
        self.assertEqual(len(found), 1)
        self.assertEqual(timezone.localtime(found[0].starts_at).date(),
                         date(2026, 12, 24))

    def test_list_returns_one_row_per_occurrence(self):
        today = timezone.localdate()
        make_activity(title='Sitting', starts_at=local(today, 23, 0),
                      repeats_weekly=True)
        body = self.client.get(reverse('mobile_api:activities_upcoming'), {
            'from': today.isoformat(),
            'to': (today + timedelta(days=20)).isoformat()}).json()
        rows = [r for r in body['results'] if r['title'] == 'Sitting']
        self.assertEqual(len(rows), 3)
        self.assertEqual(len({r['occurrence_key'] for r in rows}), 3)
        self.assertEqual(rows[0]['recurrence']['frequency'], 'weekly')

    def test_cursor_pages_through_occurrences_without_repeats(self):
        today = timezone.localdate()
        make_activity(title='Sitting', starts_at=local(today, 23, 0),
                      repeats_weekly=True)
        url = reverse('mobile_api:activities_upcoming')
        keys, cursor = [], None
        for _ in range(10):
            params = {'limit': 2}
            if cursor:
                params['cursor'] = cursor
            body = self.client.get(url, params).json()
            keys += [r['occurrence_key'] for r in body['results']]
            cursor = body['next_cursor']
            if not cursor:
                break
        self.assertEqual(len(keys), len(set(keys)))
        self.assertGreater(len(keys), 2)


# ---------------------------------------------------------------------------
# calendar counts by category
# ---------------------------------------------------------------------------

class CalendarCategoryTests(ApiCase):
    url_name = 'mobile_api:activities_calendar'

    def test_days_carry_counts_by_category(self):
        day = date(2026, 12, 3)
        make_activity(starts_at=local(day, 17, 30))
        make_activity(starts_at=local(day, 19),
                      activity_format=Activity.Format.ONLINE)
        body = self.get(month='2026-12').json()
        row = next(d for d in body['days'] if d['date'] == '2026-12-03')
        self.assertEqual(row['count'], 2)
        self.assertEqual(row['categories']['centre'], 1)
        self.assertEqual(row['categories']['online'], 1)
        self.assertEqual(row['categories']['special_day'], 0)
        self.assertIn('programme', body['categories'])

    def test_programme_dates_count_on_each_day(self):
        Program.objects.create(
            title='Harmattan Silent Retreat', year=2026, is_published=True,
            starts_on=date(2026, 12, 6), ends_on=date(2026, 12, 7))
        body = self.get(month='2026-12').json()
        dates = {d['date']: d for d in body['days']}
        for key in ('2026-12-06', '2026-12-07'):
            self.assertEqual(dates[key]['categories']['programme'], 1)
        self.assertNotIn('2026-12-08', dates)

    def test_weekly_series_counts_on_every_week(self):
        make_activity(starts_at=local(date(2026, 11, 29), 8),
                      repeats_weekly=True)
        body = self.get(month='2026-12').json()
        sundays = [d['date'] for d in body['days']]
        self.assertEqual(sundays, ['2026-12-06', '2026-12-13',
                                   '2026-12-20', '2026-12-27'])

    def test_special_days_are_counted_and_can_be_left_out(self):
        make_activity(category='special_day', title='Christmas Eve',
                      starts_at=local(date(2026, 12, 24)),
                      duration_minutes=1440)
        body = self.get(month='2026-12').json()
        row = next(d for d in body['days'] if d['date'] == '2026-12-24')
        self.assertEqual(row['categories']['special_day'], 1)
        body = self.get(month='2026-12', include_special_days='0').json()
        self.assertFalse(any(d['date'] == '2026-12-24'
                             for d in body['days']))

    def test_unpublished_or_gated_programmes_are_not_counted(self):
        Program.objects.create(title='Draft', year=2026,
                               starts_on=date(2026, 12, 10))
        Program.objects.create(title='Students', year=2026,
                               is_published=True, audience='students',
                               starts_on=date(2026, 12, 11))
        body = self.get(month='2026-12').json()
        self.assertEqual(body['days'], [])


# ---------------------------------------------------------------------------
# list filters: category, my centre, special days, programmes
# ---------------------------------------------------------------------------

class ListScopeTests(ApiCase):
    def test_category_filter(self):
        make_activity(title='Centre one')
        make_activity(title='Online one',
                      activity_format=Activity.Format.ONLINE)
        titles = [r['title'] for r in
                  self.get(category='online').json()['results']]
        self.assertEqual(titles, ['Online one'])

    def test_my_centre_is_the_signed_in_contacts_centre(self):
        accra = make_centre()
        kumasi = make_centre('Kumasi Centre', location='Kumasi')
        make_activity(title='Accra sitting', centre=accra)
        make_activity(title='Kumasi sitting', centre=kumasi)
        make_activity(title='Foundation-wide')
        me = make_contact('+233200000001', centre=accra)
        body = self.get(me, centre='mine').json()
        self.assertEqual([r['title'] for r in body['results']],
                         ['Accra sitting'])
        self.assertEqual(body['my_centre']['name'], 'Accra Centre')

    def test_my_centre_without_a_centre_matches_nothing(self):
        make_activity(title='Anything', centre=make_centre())
        body = self.get(make_contact('+233200000002'), centre='mine').json()
        self.assertEqual(body['results'], [])
        self.assertIsNone(body['my_centre'])
        self.assertEqual(self.get(centre='mine').json()['results'], [])

    def test_special_days_are_public_to_guests(self):
        make_activity(category='special_day', title='World Meditation Day',
                      audience='members',
                      starts_at=timezone.now() + timedelta(days=5),
                      duration_minutes=1440)
        body = self.get(category='special_day').json()
        self.assertEqual([r['title'] for r in body['results']],
                         ['World Meditation Day'])
        row = body['results'][0]
        self.assertEqual(row['category'], 'special_day')
        self.assertTrue(row['all_day'])
        self.assertTrue(row['access']['allowed'])

    def test_include_special_days_false_leaves_them_out(self):
        make_activity(category='special_day', title='Observance',
                      duration_minutes=1440)
        make_activity(title='Sitting')
        titles = [r['title'] for r in
                  self.get(include_special_days='false').json()['results']]
        self.assertEqual(titles, ['Sitting'])

    def test_programmes_appear_as_programme_entries(self):
        program = Program.objects.create(
            title='Harmattan Silent Retreat', year=2026, is_published=True,
            starts_on=timezone.localdate() + timedelta(days=3),
            ends_on=timezone.localdate() + timedelta(days=4))
        body = self.get(category='programme').json()
        self.assertEqual(len(body['results']), 1)
        row = body['results'][0]
        self.assertEqual(row['id'], -program.id)
        self.assertEqual(row['category'], 'programme')
        self.assertTrue(row['all_day'])
        self.assertEqual(row['destination'],
                         {'type': 'programme', 'event_id': -program.id,
                          'program_slug': program.slug})

    def test_live_filter_leaves_programmes_out(self):
        Program.objects.create(
            title='Retreat', year=2026, is_published=True,
            starts_on=timezone.localdate() + timedelta(days=3))
        self.assertEqual(self.get(filter='live').json()['results'], [])


# ---------------------------------------------------------------------------
# detail: centre, hybrid joining link, recurrence
# ---------------------------------------------------------------------------

class DetailTests(ApiCase):
    def detail(self, activity, contact=None, **params):
        return self.get(contact, url=reverse(
            'mobile_api:activities_detail', args=[activity.pk]), **params)

    def test_detail_carries_the_centre(self):
        a = make_activity(centre=make_centre())
        centre = self.detail(a).json()['centre']
        self.assertEqual(centre['name'], 'Accra Centre')
        self.assertEqual(centre['address'], 'East Legon')
        self.assertAlmostEqual(centre['latitude'], 5.636)
        self.assertEqual(centre['leader_name'], 'Brother Yaw Darko')

    def test_hybrid_link_only_for_those_who_may_attend(self):
        a = make_activity(activity_format=Activity.Format.HYBRID,
                          online_url='https://meet.example.com/x',
                          audience='members', online_platform='Zoom')
        member = make_contact('+233200000003', is_member=True)
        join = self.detail(a, member).json()['online_join']
        self.assertTrue(join['available'])
        self.assertEqual(join['url'], 'https://meet.example.com/x')

    def test_link_waits_for_registration_when_required(self):
        a = make_activity(activity_format=Activity.Format.ONLINE,
                          online_url='https://meet.example.com/x',
                          registration_required=True)
        join = self.detail(a, make_contact('+233200000004')).json()[
            'online_join']
        self.assertFalse(join['available'])
        self.assertEqual(join['reason'], 'register')
        self.assertEqual(join['url'], '')

    def test_recurring_detail_is_dated_at_the_next_occurrence(self):
        start = timezone.now() - timedelta(days=13, hours=-1)
        a = make_activity(starts_at=start, repeats_weekly=True)
        body = self.detail(a).json()
        self.assertGreater(datetime.fromisoformat(body['starts_at']),
                           timezone.now() - timedelta(hours=1))
        self.assertEqual(body['recurrence']['frequency'], 'weekly')
        self.assertTrue(body['recurrence']['text'].startswith('Every '))


# ---------------------------------------------------------------------------
# centre events (8.6)
# ---------------------------------------------------------------------------

class CentreEventsTests(ApiCase):
    def test_weekly_and_upcoming(self):
        accra = make_centre()
        make_activity(title='Sunday Sitting', centre=accra,
                      starts_at=timezone.now() - timedelta(days=30),
                      repeats_weekly=True, duration_minutes=90)
        make_activity(title='Thanksgiving', centre=accra,
                      starts_at=timezone.now() + timedelta(days=10))
        make_activity(title='Elsewhere',
                      starts_at=timezone.now() + timedelta(days=4))
        me = make_contact('+233200000005', centre=accra)
        body = self.get(me, url=reverse('mobile_api:centre_events',
                                        args=[accra.pk])).json()
        self.assertTrue(body['is_my_centre'])
        self.assertEqual([w['title'] for w in body['weekly']],
                         ['Sunday Sitting'])
        self.assertEqual(body['weekly'][0]['recurrence']['frequency'],
                         'weekly')
        self.assertEqual([u['title'] for u in body['upcoming']],
                         ['Thanksgiving'])
        self.assertEqual(body['centre']['leader_name'], 'Brother Yaw Darko')

    def test_unknown_centre_is_404(self):
        response = self.get(url=reverse('mobile_api:centre_events',
                                        args=[999]))
        self.assertEqual(response.status_code, 404)
