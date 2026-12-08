"""Global search (designs 30/31): one query across every domain."""
from datetime import timedelta

from django.utils import timezone
from rest_framework.test import APITestCase

from activities.models import Activity
from centres.models import Centre
from engagement.models import Announcement
from members.models import Contact
from practices.models import Practice
from programs.models import Program
from teachings.models import Teaching

from .models import MobileToken, SearchQuery

SEARCH = '/api/mobile/v1/search/'
POPULAR = '/api/mobile/v1/search/popular/'


class GlobalSearchTests(APITestCase):
    def setUp(self):
        self.student = Contact.objects.create(
            full_name='Kofi Student', phone='+233200000031',
            email='kofi-search@example.com', is_active=True, is_member=True, is_student=True)
        Teaching.objects.create(
            topic='Awareness in Everyday Life', author='Dr. Baffour Jan',
            description='Explore how awareness transforms ordinary moments.',
            status='published')
        Practice.objects.create(
            title='Morning Awareness Practice', audience='students',
            description='Center your awareness.', minutes=12)
        Program.objects.create(
            title='Awareness Retreat', year=2027, audience='public',
            is_published=True,
            description='A weekend of awareness.',
            starts_on=timezone.localdate() + timedelta(days=30))
        Activity.objects.create(
            title='Awareness Q&A', kind='live', audience='public',
            starts_at=timezone.now() + timedelta(days=2))
        Centre.objects.create(
            name='Accra Centre', slug='accra-centre', location='Accra',
            address='1 Cosmic Way', description='Awareness in the city.',
            leader_name='Ama', leader_title='Director',
            contact_email='accra@jcf.org')
        Announcement.objects.create(
            title='Awareness Week', body='Join awareness week.',
            audience='public')

    def _auth(self):
        token = MobileToken.issue(self.student)
        return {'HTTP_AUTHORIZATION': f'Bearer {token.access_token}'}

    def test_student_search_spans_all_domains(self):
        res = self.client.get(SEARCH, {'q': 'awareness'}, **self._auth())
        kinds = sorted(i['kind'] for i in res.data['results'])
        self.assertEqual(kinds, sorted([
            'video', 'practice', 'programme', 'event', 'centre',
            'announcement']))
        self.assertEqual(res.data['total'], 6)

    def test_guest_does_not_see_student_practice(self):
        res = self.client.get(SEARCH, {'q': 'awareness'})
        kinds = [i['kind'] for i in res.data['results']]
        self.assertNotIn('practice', kinds)

    def test_short_query_returns_nothing_and_is_not_logged(self):
        res = self.client.get(SEARCH, {'q': 'a'})
        self.assertEqual(res.data['results'], [])
        self.assertEqual(SearchQuery.objects.count(), 0)

    def test_popular_aggregates_logged_terms(self):
        for _ in range(3):
            self.client.get(SEARCH, {'q': 'Awareness'})
        self.client.get(SEARCH, {'q': 'innerspace'})
        res = self.client.get(POPULAR)
        self.assertEqual(res.data['results'][0], 'awareness')
        self.assertIn('innerspace', res.data['results'])

    # --- design 4.13 -----------------------------------------------------

    def test_practice_results_carry_the_free_flag(self):
        Practice.objects.create(
            title='Breath Awareness', audience='public', minutes=10)
        res = self.client.get(SEARCH, {'q': 'awareness'}, **self._auth())
        practices = {i['title']: i for i in res.data['results']
                     if i['kind'] == 'practice'}
        self.assertTrue(practices['Breath Awareness']['is_free'])
        self.assertFalse(practices['Morning Awareness Practice']['is_free'])

    def test_event_results_carry_the_start_time(self):
        res = self.client.get(SEARCH, {'q': 'awareness'}, **self._auth())
        event = next(i for i in res.data['results'] if i['kind'] == 'event')
        # A datetime, not a bare date, so the app can show the time.
        self.assertIn('T', event['date'])
        self.assertIsNotNone(event['id'])

    def test_centre_announcements_do_not_leak_into_search(self):
        other = Centre.objects.create(
            name='Kumasi Centre', slug='kumasi-centre', location='Kumasi',
            address='2 Cosmic Way', description='A centre.',
            leader_name='Kofi', leader_title='Director',
            contact_email='kumasi@jcf.org')
        Announcement.objects.create(
            title='Kumasi awareness evening', body='Centre only.',
            audience='public', centre=other)
        res = self.client.get(SEARCH, {'q': 'awareness'}, **self._auth())
        titles = [i['title'] for i in res.data['results']]
        self.assertNotIn('Kumasi awareness evening', titles)

    def test_kind_narrows_to_one_domain(self):
        res = self.client.get(
            SEARCH, {'q': 'awareness', 'kind': 'events'}, **self._auth())
        self.assertEqual({i['kind'] for i in res.data['results']}, {'event'})

    def test_kind_without_a_query_lists_that_category(self):
        Centre.objects.create(
            name='Kumasi Centre', slug='kumasi-c', location='Kumasi',
            address='2 Way', description='Sundays.', leader_name='Kofi',
            leader_title='Director', contact_email='k@jcf.org')
        res = self.client.get(SEARCH, {'kind': 'centres'})
        titles = sorted(i['title'] for i in res.data['results'])
        self.assertEqual(titles, ['Accra Centre', 'Kumasi Centre'])
        # Browsing is not a search: nothing is logged as popular.
        self.assertEqual(SearchQuery.objects.count(), 0)

    def test_category_browse_still_respects_the_audience(self):
        res = self.client.get(SEARCH, {'kind': 'practices'})
        self.assertEqual(res.data['results'], [])
        res = self.client.get(SEARCH, {'kind': 'practices'}, **self._auth())
        self.assertEqual(len(res.data['results']), 1)

    def test_unknown_kind_is_ignored(self):
        res = self.client.get(SEARCH, {'kind': 'spaceships'})
        self.assertEqual(res.data['results'], [])
