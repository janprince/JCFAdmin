"""Dashboard-scheduled activities power the app's Upcoming feed (design 25)."""
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APITestCase

from members.models import Contact
from mobile_api.models import MobileToken
from programs.models import Program

from .models import Activity, ActivityReminder

FEED = '/api/mobile/v1/activities/upcoming/'
REMIND = '/api/mobile/v1/activities/reminder/'


class ActivitiesApiTests(APITestCase):
    def setUp(self):
        self.staff = get_user_model().objects.create_user(
            username='staff', email='staff@jcf.org', password='x')
        self.client.force_login(self.staff)
        self.member = Contact.objects.create(
            full_name='Ama Member', phone='+233200000001',
            email='ama@example.com', is_active=True, is_member=True)

    def _auth(self):
        token = MobileToken.issue(self.member)
        return {'HTTP_AUTHORIZATION': f'Bearer {token.access_token}'}

    def test_dashboard_activity_reaches_the_feed(self):
        starts = timezone.now() + timedelta(days=1)
        res = self.client.post(reverse('activities:activity_create'), {
            'title': 'Morning Practice',
            'description': 'Start your day with stillness.',
            'kind': 'practice', 'activity_format': 'in_person',
            'starts_at': starts.strftime('%Y-%m-%dT%H:%M'),
            'duration_minutes': 45, 'venue': '',
            'audience': 'public', 'is_active': 'on',
        })
        self.assertEqual(res.status_code, 302)

        feed = self.client.get(FEED)
        titles = [i['title'] for i in feed.data['results']]
        self.assertIn('Morning Practice', titles)

    def test_feed_lists_activities_and_programmes(self):
        """Published programmes appear in the feed as programme entries
        beside activities, soonest first (D-236)."""
        Activity.objects.create(
            title='Community Circle Live', kind='live',
            starts_at=timezone.now() + timedelta(days=3))
        Program.objects.create(
            title='Open Day', year=2026, audience='public', is_published=True,
            starts_on=timezone.localdate() + timedelta(days=1))
        res = self.client.get(FEED)
        titles = [i['title'] for i in res.data['results']]
        self.assertEqual(titles, ['Open Day', 'Community Circle Live'])
        kinds = {i['title']: i['destination']['type']
                 for i in res.data['results']}
        self.assertEqual(kinds['Open Day'], 'programme')

    def test_each_tier_is_shown_only_what_it_may_open(self):
        """Nobody is advertised a tier above their own.

        A guest sees public sittings only; a member sees public and
        members; private stays with students. The feed never lists
        something the caller would be refused at the door.
        """
        for title, audience in (('Public Sitting', 'public'),
                                ('Members Sitting', 'members'),
                                ('Private Sitting', 'students')):
            Activity.objects.create(
                title=title, audience=audience,
                starts_at=timezone.now() + timedelta(days=1))

        guest = [i['title'] for i in self.client.get(FEED).data['results']]
        self.assertEqual(guest, ['Public Sitting'])

        member = self.client.get(FEED, **self._auth())
        titles = [i['title'] for i in member.data['results']]
        self.assertIn('Members Sitting', titles)
        self.assertNotIn('Private Sitting', titles)
        access = {i['title']: i['access']['allowed']
                  for i in member.data['results']}
        self.assertTrue(access['Members Sitting'])

    def test_starting_soon_flag(self):
        Activity.objects.create(
            title='Starting Now', kind='live',
            starts_at=timezone.now() + timedelta(minutes=30))
        Activity.objects.create(
            title='Next Week', kind='live',
            starts_at=timezone.now() + timedelta(days=6))
        res = self.client.get(FEED)
        flags = {i['title']: i['starting_soon'] for i in res.data['results']}
        self.assertTrue(flags['Starting Now'])
        self.assertFalse(flags['Next Week'])

    def test_past_activity_leaves_the_feed(self):
        Activity.objects.create(
            title='Yesterday', starts_at=timezone.now() - timedelta(days=1))
        res = self.client.get(FEED)
        self.assertEqual(res.data['results'], [])

    def test_reminder_toggle_on_activity_and_programme(self):
        activity = Activity.objects.create(
            title='Q&A', kind='live',
            starts_at=timezone.now() + timedelta(days=2))
        program = Program.objects.create(
            title='Retreat', year=2027, audience='public', is_published=True,
            starts_on=timezone.localdate() + timedelta(days=10))
        auth = self._auth()

        res = self.client.post(REMIND, {'activity_id': activity.id}, **auth)
        self.assertEqual(res.status_code, 201)
        self.assertTrue(res.data['reminder_set'])

        res = self.client.post(REMIND, {'program_slug': program.slug}, **auth)
        self.assertTrue(res.data['reminder_set'])

        feed = self.client.get(FEED, **auth)
        self.assertTrue(all(i['reminder_set'] for i in feed.data['results']))

        # Toggle the activity reminder off again.
        res = self.client.post(REMIND, {'activity_id': activity.id}, **auth)
        self.assertFalse(res.data['reminder_set'])
        self.assertEqual(ActivityReminder.objects.count(), 1)

    def test_reminder_requires_auth(self):
        activity = Activity.objects.create(
            title='Q&A', starts_at=timezone.now() + timedelta(days=2))
        res = self.client.post(REMIND, {'activity_id': activity.id})
        self.assertEqual(res.status_code, 401)
