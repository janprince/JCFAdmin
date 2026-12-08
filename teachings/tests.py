"""Dashboard -> mobile API, hand in hand: content authored here is exactly
what the app's Lessons screens receive."""
from django.contrib.auth import get_user_model
from django.urls import reverse
from rest_framework.test import APITestCase

from members.models import Contact
from mobile_api.models import MobileToken

from .models import Teaching, TeachingChapter, TeachingSeries, TeachingTopic


class TeachingsDashboardTests(APITestCase):
    def setUp(self):
        self.staff = get_user_model().objects.create_user(
            username='staff', email='staff@jcf.org', password='x')
        self.client.force_login(self.staff)
        self.member = Contact.objects.create(
            full_name='Ama Member', phone='+233200000001',
            email='ama@example.com', is_active=True, is_member=True, is_student=True)

    def _member_headers(self):
        token = MobileToken.issue(self.member)
        return {'HTTP_AUTHORIZATION': f'Bearer {token.access_token}'}

    def test_series_and_premium_teaching_reach_the_app(self):
        # Author a series, then a published premium lesson inside it.
        self.client.post(reverse('teachings:series_create'), {
            'title': 'InnerSpace Level 1', 'description': 'The first steps.',
            'order': 0, 'is_published': 'on', 'category': 'other',
            'modules-TOTAL_FORMS': '0', 'modules-INITIAL_FORMS': '0',
            'modules-MIN_NUM_FORMS': '0', 'modules-MAX_NUM_FORMS': '1000',
        })
        series = TeachingSeries.objects.get()
        res = self.client.post(reverse('teachings:teaching_create'), {
            'topic': 'The Breath as Anchor',
            'format': 'lecture', 'language': 'english', 'status': 'published',
            'description': 'First practice talk.',
            'tier': 'premium', 'series': series.pk, 'order': 1,
            'media_kind': 'audio',
            'youtube_url': 'https://youtube.com/watch?v=abc123',
        })
        self.assertEqual(res.status_code, 302)
        teaching = Teaching.objects.get()
        self.assertEqual(teaching.tier, 'premium')
        self.assertEqual(teaching.series, series)

        # Guest: not listed (no path to private material); a direct link
        # gets the locked preview with the media withheld.
        listing = self.client.get('/api/mobile/v1/teachings/')
        self.assertEqual(listing.data['results'], [])
        detail = self.client.get(f'/api/mobile/v1/teachings/{teaching.slug}/')
        self.assertEqual(detail.status_code, 200)
        self.assertTrue(detail.data['locked'])
        self.assertNotIn('youtube_url', detail.data)

        # Student: listed in the series.
        listing = self.client.get(
            '/api/mobile/v1/teachings/', **self._member_headers())
        self.assertEqual(listing.data['results'][0]['series'], series.slug)

        # Member: unlocked with media.
        detail = self.client.get(
            f'/api/mobile/v1/teachings/{teaching.slug}/', **self._member_headers())
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(detail.data['youtube_url'],
                         'https://youtube.com/watch?v=abc123')

        # Series API carries it too.
        series_api = self.client.get(
            f'/api/mobile/v1/series/{series.slug}/', **self._member_headers())
        self.assertEqual(series_api.data['teaching_count'], 1)
        self.assertEqual(series_api.data['teachings'][0]['topic'],
                         'The Breath as Anchor')

    def test_quick_add_defaults_and_pending_hidden_from_app(self):
        # Quick-add posts only the basics (as the list page form does).
        res = self.client.post(reverse('teachings:teaching_create'), {
            'topic': 'Draft talk', 'format': 'lecture',
            'language': 'english', 'status': 'pending', 'description': '',
        })
        self.assertEqual(res.status_code, 302)
        teaching = Teaching.objects.get()
        self.assertEqual(teaching.tier, 'general')

        listing = self.client.get('/api/mobile/v1/teachings/')
        self.assertEqual(listing.data['results'], [])  # pending is invisible


class LearnAuthoringTests(APITestCase):
    """Topics, "Start here" and chapters are authored in the dashboard and
    reach the app (Learn designs 5.1, 5.4, 5.5)."""

    def setUp(self):
        self.staff = get_user_model().objects.create_user(
            username='staff2', email='staff2@jcf.org', password='x')
        self.client.force_login(self.staff)

    def test_topic_crud_and_tagging_reaches_the_library(self):
        res = self.client.post(reverse('teachings:topic_create'), {
            'name': 'Awareness', 'order': 1, 'is_active': 'on'})
        self.assertEqual(res.status_code, 302)
        topic = TeachingTopic.objects.get()
        self.assertEqual(topic.slug, 'awareness')
        self.assertEqual(self.client.get(
            reverse('teachings:topic_list')).status_code, 200)

        self.client.post(reverse('teachings:teaching_create'), {
            'topic': 'Seeing Clearly', 'format': 'lecture',
            'language': 'english', 'status': 'published',
            'description': '', 'topics': [topic.pk],
        })
        teaching = Teaching.objects.get()
        self.assertEqual(list(teaching.topics.all()), [topic])

        listing = self.client.get(
            '/api/mobile/v1/teachings/', {'topic': 'awareness'})
        self.assertEqual(listing.data['results'][0]['topics'],
                         [{'slug': 'awareness', 'name': 'Awareness'}])

        # A retired topic is no longer offered or shown.
        self.client.post(reverse('teachings:topic_update', args=[topic.pk]),
                         {'name': 'Awareness', 'order': 1})
        listing = self.client.get('/api/mobile/v1/teachings/')
        self.assertEqual(listing.data['results'][0]['topics'], [])

    def test_start_here_moves_between_series(self):
        for title in ('First Steps', 'Second Steps'):
            self.client.post(reverse('teachings:series_create'), {
                'title': title, 'order': 0, 'is_published': 'on', 'category': 'other',
            'modules-TOTAL_FORMS': '0', 'modules-INITIAL_FORMS': '0',
            'modules-MIN_NUM_FORMS': '0', 'modules-MAX_NUM_FORMS': '1000',
                'start_here': 'on'})
        flagged = list(TeachingSeries.objects.filter(start_here=True)
                       .values_list('title', flat=True))
        self.assertEqual(flagged, ['Second Steps'])
        res = self.client.get('/api/mobile/v1/series/start-here/')
        self.assertEqual(res.data['series']['title'], 'Second Steps')

    def test_chapters_are_edited_with_the_teaching(self):
        teaching = Teaching.objects.create(
            topic='A More Conscious Tomorrow', status='published')
        url = reverse('teachings:teaching_update', args=[teaching.pk])
        self.assertContains(self.client.get(url), 'Chapters')
        res = self.client.post(url, {
            'topic': teaching.topic, 'format': 'lecture',
            'language': 'english', 'status': 'published', 'description': '',
            'chapters-TOTAL_FORMS': '2', 'chapters-INITIAL_FORMS': '0',
            'chapters-MIN_NUM_FORMS': '0', 'chapters-MAX_NUM_FORMS': '1000',
            'resources-TOTAL_FORMS': '0', 'resources-INITIAL_FORMS': '0',
            'resources-MIN_NUM_FORMS': '0', 'resources-MAX_NUM_FORMS': '1000',
            'chapters-0-order': '0', 'chapters-0-at_seconds': '0',
            'chapters-0-title': 'Where awareness begins',
            'chapters-1-order': '1', 'chapters-1-at_seconds': '400',
            'chapters-1-title': 'Habits we stop noticing',
        })
        self.assertEqual(res.status_code, 302)
        self.assertEqual(
            list(TeachingChapter.objects.values_list('at_seconds', 'title')),
            [(0, 'Where awareness begins'), (400, 'Habits we stop noticing')])

        detail = self.client.get(f'/api/mobile/v1/teachings/{teaching.slug}/')
        self.assertEqual(detail.data['chapters'][1],
                         {'at_seconds': 400, 'title': 'Habits we stop noticing'})

        # An invalid chapter keeps the form open with its error.
        res = self.client.post(url, {
            'topic': teaching.topic, 'format': 'lecture',
            'language': 'english', 'status': 'published', 'description': '',
            'chapters-TOTAL_FORMS': '1', 'chapters-INITIAL_FORMS': '0',
            'chapters-MIN_NUM_FORMS': '0', 'chapters-MAX_NUM_FORMS': '1000',
            'resources-TOTAL_FORMS': '0', 'resources-INITIAL_FORMS': '0',
            'resources-MIN_NUM_FORMS': '0', 'resources-MAX_NUM_FORMS': '1000',
            'chapters-0-order': '0', 'chapters-0-at_seconds': '',
            'chapters-0-title': 'No time given',
        })
        self.assertEqual(res.status_code, 200)
        self.assertEqual(TeachingChapter.objects.count(), 2)


class AcceptLanguageTests(APITestCase):
    """The API honours Accept-Language for server-generated text."""

    def test_builtin_error_translates(self):
        res = self.client.get('/api/mobile/v1/auth/me/',
                              HTTP_ACCEPT_LANGUAGE='fr')
        self.assertEqual(res.status_code, 401)
        self.assertIn('authentification', str(res.data['detail']).lower())

    def test_default_stays_english(self):
        res = self.client.get('/api/mobile/v1/auth/me/')
        self.assertEqual(res.status_code, 401)
        self.assertIn('Authentication', str(res.data['detail']))


class ContinueLearningTests(APITestCase):
    """Progress reporting + the Continue Learning summary (design 26)."""

    def setUp(self):
        from .models import Teaching, TeachingSeries
        self.member = Contact.objects.create(
            full_name='Ama Member', phone='+233200000001',
            email='ama@example.com', is_active=True, is_member=True, is_student=True)
        self.series = TeachingSeries.objects.create(title='Understanding the Mind')
        self.lessons = [
            Teaching.objects.create(
                topic=f'Lesson {i}', status='published',
                series=self.series, order=i)
            for i in range(1, 4)
        ]

    def _auth(self):
        token = MobileToken.issue(self.member)
        return {'HTTP_AUTHORIZATION': f'Bearer {token.access_token}'}

    def test_opening_a_lesson_counts_view_and_records_history(self):
        slug = self.lessons[0].slug
        self.client.get(f'/api/mobile/v1/teachings/{slug}/', **self._auth())
        self.lessons[0].refresh_from_db()
        self.assertEqual(self.lessons[0].view_count, 1)

        summary = self.client.get(
            '/api/mobile/v1/learning/summary/', **self._auth())
        self.assertEqual(
            summary.data['recently_viewed'][0]['topic'], 'Lesson 1')

    def test_completion_drives_series_progress(self):
        auth = self._auth()
        for lesson in self.lessons[:1]:
            self.client.post(
                f'/api/mobile/v1/teachings/{lesson.slug}/progress/',
                {'completed': True}, format='json', **auth)
        # A second lesson merely viewed.
        self.client.get(
            f'/api/mobile/v1/teachings/{self.lessons[1].slug}/', **auth)

        summary = self.client.get('/api/mobile/v1/learning/summary/', **auth)
        self.assertEqual(summary.data['active_series'], 1)
        self.assertEqual(summary.data['lessons_completed'], 1)
        card = summary.data['series'][0]
        self.assertEqual(card['title'], 'Understanding the Mind')
        self.assertEqual(card['percent'], 33)
        self.assertEqual(card['lessons_total'], 3)
        self.assertEqual(card['current_lesson'], 2)
        # Resume points at the viewed-but-not-completed lesson.
        self.assertEqual(card['resume_slug'], self.lessons[1].slug)

    def test_progress_requires_membership(self):
        res = self.client.post(
            f'/api/mobile/v1/teachings/{self.lessons[0].slug}/progress/',
            {'completed': True}, format='json')
        self.assertEqual(res.status_code, 401)

    def test_author_served_in_listing(self):
        api = self.client.get('/api/mobile/v1/teachings/')
        self.assertEqual(api.data['results'][0]['author'], 'Dr. Baffour Jan')
