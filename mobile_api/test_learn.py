"""Learn phase 1 (designs 5.1–5.5, 5.13, 5.14, 5.27): the library's
filters and ordering, facets, Learn search, the teaching page with its
chapters and saved state, the locked preview, saved items, the "Start
here" course and the content-language preference."""
from datetime import timedelta

from django.utils import timezone
from rest_framework.test import APITestCase

from members.models import Contact
from teachings.models import (
    Teaching, TeachingChapter, TeachingProgress, TeachingSeries,
    TeachingTopic)

from .models import ContentPreference, MobileToken, SavedItem

LIST = '/api/mobile/v1/teachings/'
FACETS = '/api/mobile/v1/teachings/facets/'
SEARCH = '/api/mobile/v1/search/'
SAVED = '/api/mobile/v1/saved/'
TOGGLE = '/api/mobile/v1/saved/toggle/'
LANGS = '/api/mobile/v1/preferences/content-language/'
START = '/api/mobile/v1/series/start-here/'


def detail(slug):
    return f'/api/mobile/v1/teachings/{slug}/'


class LearnFixture(APITestCase):
    def setUp(self):
        self.awareness = TeachingTopic.objects.create(name='Awareness', order=1)
        self.healing = TeachingTopic.objects.create(name='Healing', order=2)
        self.retired = TeachingTopic.objects.create(
            name='Retired', is_active=False)
        now = timezone.now()

        def make(title, created_days_ago, **kwargs):
            teaching = Teaching.objects.create(
                topic=title, status='published', **kwargs)
            Teaching.objects.filter(pk=teaching.pk).update(
                created_at=now - timedelta(days=created_days_ago))
            teaching.refresh_from_db()
            return teaching

        # Video, 24 min, English, newest.
        self.video = make('A More Conscious Tomorrow', 1,
                          media_kind='video', duration_seconds=1476,
                          author='Dr. Baffour Jan')
        self.video.topics.add(self.awareness)
        # Audio, 8 min, Twi.
        self.audio = make('Returning to the Breath', 3, media_kind='audio',
                          duration_seconds=480, language='twi',
                          author='Satsang replay')
        self.audio.topics.add(self.healing, self.retired)
        # Written, no duration.
        self.written = make('Why We Gather on Sundays', 5,
                            lesson_type='written', media_kind='video',
                            author='JCF Editorial')
        # Private, 31 min.
        self.private = make('The Observer Within', 2, media_kind='video',
                            duration_seconds=1860, tier='premium')
        self.private.topics.add(self.awareness)
        Teaching.objects.create(topic='Draft', status='pending')

        self.student = Contact.objects.create(
            full_name='Stu Dent', phone='+233200000071',
            email='stu@example.com', is_active=True, is_member=True,
            is_student=True)
        self.member = Contact.objects.create(
            full_name='Mem Ber', phone='+233200000072',
            email='mem@example.com', is_active=True, is_member=True)

    def auth(self, contact):
        token = MobileToken.issue(contact)
        return {'HTTP_AUTHORIZATION': f'Bearer {token.access_token}'}

    def titles(self, response):
        return [row['topic'] for row in response.data['results']]


class LibraryFilterTests(LearnFixture):
    def test_default_is_newest_first(self):
        res = self.client.get(LIST, **self.auth(self.student))
        self.assertEqual(self.titles(res), [
            'A More Conscious Tomorrow', 'The Observer Within',
            'Returning to the Breath', 'Why We Gather on Sundays'])

    def test_orderings(self):
        auth = self.auth(self.student)
        oldest = self.client.get(LIST, {'ordering': 'oldest'}, **auth)
        self.assertEqual(self.titles(oldest)[0], 'Why We Gather on Sundays')
        shortest = self.client.get(LIST, {'ordering': 'shortest'}, **auth)
        # Unknown lengths sort last either way.
        self.assertEqual(self.titles(shortest), [
            'Returning to the Breath', 'A More Conscious Tomorrow',
            'The Observer Within', 'Why We Gather on Sundays'])
        longest = self.client.get(LIST, {'ordering': 'longest'}, **auth)
        self.assertEqual(self.titles(longest)[0], 'The Observer Within')
        self.assertEqual(self.titles(longest)[-1], 'Why We Gather on Sundays')

    def test_kind_is_derived_from_lesson_type_and_media(self):
        res = self.client.get(LIST)
        kinds = {r['topic']: r['kind'] for r in res.data['results']}
        self.assertEqual(kinds['Why We Gather on Sundays'], 'written')
        self.assertEqual(kinds['Returning to the Breath'], 'audio')

        written = self.client.get(LIST, {'kind': 'written'})
        self.assertEqual(self.titles(written), ['Why We Gather on Sundays'])
        video = self.client.get(LIST, {'kind': 'video'})
        self.assertEqual(self.titles(video), ['A More Conscious Tomorrow'])
        both = self.client.get(LIST, {'kind': 'video,audio'})
        self.assertEqual(len(both.data['results']), 2)

    def test_topic_length_and_language_filters(self):
        auth = self.auth(self.student)
        topic = self.client.get(LIST, {'topic': 'awareness'}, **auth)
        self.assertEqual(sorted(self.titles(topic)), [
            'A More Conscious Tomorrow', 'The Observer Within'])
        short = self.client.get(LIST, {'length': 'short'}, **auth)
        self.assertEqual(self.titles(short), ['Returning to the Breath'])
        medium = self.client.get(LIST, {'length': 'medium'}, **auth)
        self.assertEqual(self.titles(medium), ['A More Conscious Tomorrow'])
        long_ = self.client.get(LIST, {'length': ['long', 'short']}, **auth)
        self.assertEqual(len(long_.data['results']), 2)
        twi = self.client.get(LIST, {'language': 'twi'}, **auth)
        self.assertEqual(self.titles(twi), ['Returning to the Breath'])
        many = self.client.get(LIST, {'language': 'twi,english'}, **auth)
        self.assertEqual(len(many.data['results']), 4)
        # Unknown values are ignored, never an error.
        odd = self.client.get(LIST, {'language': 'klingon', 'kind': 'x'},
                              **auth)
        self.assertEqual(len(odd.data['results']), 4)

    def test_count_only_answers_the_filtered_count(self):
        res = self.client.get(LIST, {'kind': 'video', 'count_only': '1'},
                              **self.auth(self.student))
        self.assertEqual(res.data, {'count': 2})

    def test_topics_and_free_flag_on_rows(self):
        res = self.client.get(LIST)
        by_title = {r['topic']: r for r in res.data['results']}
        # Inactive topics are not shown.
        self.assertEqual(by_title['Returning to the Breath']['topics'],
                         [{'slug': 'healing', 'name': 'Healing'}])
        self.assertTrue(by_title['Returning to the Breath']['is_free'])

    def test_path_rule_for_private_rows(self):
        guest = self.client.get(LIST)
        self.assertNotIn('The Observer Within', self.titles(guest))
        member = self.client.get(LIST, **self.auth(self.member))
        row = next(r for r in member.data['results']
                   if r['topic'] == 'The Observer Within')
        self.assertTrue(row['is_locked'])
        self.assertEqual(row['path_name'], 'InnerSpace path')
        student = self.client.get(LIST, **self.auth(self.student))
        row = next(r for r in student.data['results']
                   if r['topic'] == 'The Observer Within')
        self.assertFalse(row['is_locked'])

    def test_facets_count_only_what_the_caller_may_see(self):
        guest = self.client.get(FACETS).data
        self.assertEqual(guest['total'], 3)
        self.assertEqual(guest['topics'], [
            {'slug': 'awareness', 'name': 'Awareness', 'count': 1},
            {'slug': 'healing', 'name': 'Healing', 'count': 1}])
        self.assertEqual(
            {row['code']: row['count'] for row in guest['languages']},
            {'english': 2, 'twi': 1})
        kinds = {row['kind']: row['count'] for row in guest['kinds']}
        self.assertEqual(kinds, {'video': 1, 'audio': 1, 'written': 1})
        member = self.client.get(FACETS, **self.auth(self.member)).data
        self.assertEqual(member['total'], 4)
        self.assertEqual(member['topics'][0]['count'], 2)


class LearnSearchTests(LearnFixture):
    def test_matches_title_topic_name_and_speaker(self):
        by_title = self.client.get(LIST, {'search': 'breath'})
        self.assertEqual(self.titles(by_title), ['Returning to the Breath'])
        by_topic = self.client.get(LIST, {'search': 'healing'})
        self.assertEqual(self.titles(by_topic), ['Returning to the Breath'])
        by_speaker = self.client.get(LIST, {'search': 'baffour'})
        self.assertEqual(self.titles(by_speaker),
                         ['A More Conscious Tomorrow'])
        # A retired topic does not match.
        self.assertEqual(
            self.client.get(LIST, {'search': 'retired'}).data['results'], [])

    def test_topic_match_does_not_duplicate_rows(self):
        self.video.topics.add(self.healing)
        self.healing.name = 'Healing awareness'
        self.healing.save()
        res = self.client.get(LIST, {'search': 'awareness'},
                              **self.auth(self.student))
        self.assertEqual(len(res.data['results']),
                         len(set(self.titles(res))))

    def test_locked_items_only_for_readers_with_a_path(self):
        guest = self.client.get(LIST, {'search': 'observer'})
        self.assertEqual(guest.data['results'], [])
        member = self.client.get(LIST, {'search': 'observer'},
                                 **self.auth(self.member))
        self.assertTrue(member.data['results'][0]['is_locked'])

    def test_global_search_follows_the_same_rule(self):
        guest = self.client.get(SEARCH, {'q': 'observer'})
        self.assertEqual(guest.data['results'], [])
        member = self.client.get(SEARCH, {'q': 'observer'},
                                 **self.auth(self.member))
        self.assertTrue(member.data['results'][0]['locked'])
        written = self.client.get(SEARCH, {'q': 'sundays'})
        self.assertEqual(written.data['results'][0]['kind'], 'written')
        topic = self.client.get(SEARCH, {'q': 'healing'})
        self.assertEqual(topic.data['results'][0]['title'],
                         'Returning to the Breath')


class TeachingDetailTests(LearnFixture):
    def test_detail_carries_chapters_topics_kind_and_share_url(self):
        TeachingChapter.objects.create(
            teaching=self.video, at_seconds=400, title='Habits', order=1)
        TeachingChapter.objects.create(
            teaching=self.video, at_seconds=0, title='Begin', order=0)
        res = self.client.get(detail(self.video.slug))
        self.assertFalse(res.data['locked'])
        self.assertEqual(res.data['kind'], 'video')
        self.assertEqual([c['title'] for c in res.data['chapters']],
                         ['Begin', 'Habits'])
        self.assertEqual(res.data['topics'][0]['name'], 'Awareness')
        self.assertTrue(res.data['share_url'].endswith(
            f'/teachings/{self.video.slug}'))
        # A guest has nothing saved and no prerequisite state.
        self.assertFalse(res.data['saved'])
        self.assertIsNone(res.data['prerequisite'])

    def test_saved_state_and_prerequisite_for_signed_in(self):
        self.video.prerequisite = self.audio
        self.video.save()
        SavedItem.objects.create(contact=self.member, kind='teaching',
                                 object_id=self.video.id)
        res = self.client.get(detail(self.video.slug),
                              **self.auth(self.member))
        self.assertTrue(res.data['saved'])
        pre = res.data['prerequisite']
        self.assertTrue(pre['required'])
        self.assertFalse(pre['satisfied'])
        self.assertEqual(pre['prerequisite_lesson_slug'], self.audio.slug)
        self.assertEqual(pre['prerequisite_title'], 'Returning to the Breath')
        self.assertEqual(pre['prerequisite_kind'], 'audio')
        self.assertEqual(pre['prerequisite_status'], 'not_started')

        TeachingProgress.objects.create(
            contact=self.member, teaching=self.audio, completed=True,
            percent=100)
        res = self.client.get(detail(self.video.slug),
                              **self.auth(self.member))
        self.assertTrue(res.data['prerequisite']['satisfied'])

    def test_locked_preview_for_member_and_guest(self):
        series = TeachingSeries.objects.create(title='InnerSpace Level 2')
        self.private.series = series
        self.private.save()
        res = self.client.get(detail(self.private.slug),
                              **self.auth(self.member))
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.data['locked'])
        self.assertEqual(res.data['topic'], 'The Observer Within')
        self.assertEqual(res.data['duration_seconds'], 1860)
        access = res.data['access']
        self.assertEqual(access['reason'], 'tier')
        self.assertEqual(access['level_name'], 'InnerSpace Level 2')
        self.assertEqual(access['path_name'], 'InnerSpace path')
        self.assertTrue(access['about_url'].startswith('https://'))
        for withheld in ('youtube_url', 'media_url', 'chapters'):
            self.assertNotIn(withheld, res.data)
        # Opening a locked preview is not a view or history.
        self.private.refresh_from_db()
        self.assertEqual(self.private.view_count, 0)
        self.assertFalse(TeachingProgress.objects.filter(
            teaching=self.private).exists())

        guest = self.client.get(detail(self.private.slug))
        self.assertEqual(guest.data['access']['reason'], 'sign_in')

    def test_drafts_are_not_found(self):
        self.assertEqual(self.client.get(detail('draft')).status_code, 404)


class SavedItemTests(LearnFixture):
    def test_guests_cannot_save(self):
        res = self.client.post(TOGGLE, {'kind': 'teaching',
                                        'object_id': self.video.id})
        self.assertEqual(res.status_code, 401)
        self.assertEqual(self.client.get(SAVED).status_code, 401)

    def test_toggle_and_explicit_state(self):
        auth = self.auth(self.member)
        body = {'kind': 'teaching', 'object_id': self.video.id}
        self.assertTrue(self.client.post(TOGGLE, body, format='json',
                                         **auth).data['saved'])
        self.assertFalse(self.client.post(TOGGLE, body, format='json',
                                          **auth).data['saved'])
        # An explicit state is idempotent, so a retry cannot flip it.
        for _ in range(2):
            res = self.client.post(TOGGLE, {**body, 'saved': True},
                                   format='json', **auth)
            self.assertTrue(res.data['saved'])
        self.assertEqual(SavedItem.objects.count(), 1)

    def test_validation(self):
        auth = self.auth(self.member)
        self.assertEqual(self.client.post(
            TOGGLE, {'kind': 'spaceship', 'object_id': 1}, format='json',
            **auth).status_code, 400)
        self.assertEqual(self.client.post(
            TOGGLE, {'kind': 'teaching', 'object_id': 'x'}, format='json',
            **auth).status_code, 400)
        self.assertEqual(self.client.post(
            TOGGLE, {'kind': 'teaching', 'object_id': 99999}, format='json',
            **auth).status_code, 404)

    def test_list_newest_first_and_skips_gone_items(self):
        auth = self.auth(self.member)
        for teaching in (self.audio, self.video):
            self.client.post(TOGGLE, {'kind': 'teaching',
                                      'object_id': teaching.id},
                             format='json', **auth)
        SavedItem.objects.create(contact=self.member, kind='teaching',
                                 object_id=424242)
        SavedItem.objects.create(contact=self.student, kind='teaching',
                                 object_id=self.written.id)
        res = self.client.get(SAVED, {'kind': 'teaching'}, **auth)
        self.assertEqual(res.data['count'], 2)
        self.assertEqual(
            [r['teaching']['topic'] for r in res.data['results']],
            ['A More Conscious Tomorrow', 'Returning to the Breath'])


class StartHereTests(LearnFixture):
    def test_flag_then_recommended_fallback_then_none(self):
        self.assertIsNone(self.client.get(START).data['series'])
        rec = TeachingSeries.objects.create(
            title='Recommended One', is_recommended=True, order=2)
        self.video.series = rec
        self.video.save()
        res = self.client.get(START).data['series']
        self.assertEqual(res['title'], 'Recommended One')
        self.assertEqual(res['teaching_count'], 1)
        self.assertEqual(res['total_duration_seconds'], 1476)
        self.assertTrue(res['is_free'])
        self.assertEqual(res['first_lesson_slug'], self.video.slug)

        flagged = TeachingSeries.objects.create(
            title='Foundations', start_here=True, order=9)
        self.private.series = flagged
        self.private.save()
        res = self.client.get(START).data['series']
        self.assertEqual(res['title'], 'Foundations')
        self.assertFalse(res['is_free'])

        flagged.is_published = False
        flagged.save()
        self.assertEqual(self.client.get(START).data['series']['title'],
                         'Recommended One')


class ContentLanguageTests(LearnFixture):
    def test_guest_gets_defaults_and_available_languages(self):
        res = self.client.get(LANGS)
        self.assertEqual(res.data['languages'], [])
        self.assertTrue(res.data['fallback_english'])
        self.assertFalse(res.data['stored'])
        self.assertEqual(res.data['available'][0],
                         {'code': 'english', 'label': 'English', 'count': 2})
        self.assertEqual(self.client.put(
            LANGS, {'languages': ['twi']}, format='json').status_code, 401)

    def test_member_stores_and_reads_back(self):
        auth = self.auth(self.member)
        res = self.client.put(LANGS, {'languages': ['twi', 'twi'],
                                      'fallback_english': False},
                              format='json', **auth)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data['languages'], ['twi'])
        self.assertFalse(res.data['fallback_english'])
        pref = ContentPreference.objects.get(contact=self.member)
        self.assertEqual(pref.languages, ['twi'])
        again = self.client.get(LANGS, **auth)
        self.assertTrue(again.data['stored'])
        self.assertEqual(again.data['languages'], ['twi'])
        # A member sees private teachings listed, so counts include them.
        counts = {r['code']: r['count'] for r in again.data['available']}
        self.assertEqual(counts['english'], 3)

    def test_rejects_unknown_languages(self):
        res = self.client.put(LANGS, {'languages': ['klingon']},
                              format='json', **self.auth(self.member))
        self.assertEqual(res.status_code, 400)
        res = self.client.put(LANGS, {'languages': 'english'},
                              format='json', **self.auth(self.member))
        self.assertEqual(res.status_code, 400)
