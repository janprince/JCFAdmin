"""Learn phase 2 — in-app playback (designs 5.6–5.8, 5.23, 5.24).

The teaching page's player fields (captions, the written body and its
read time, linked translations, the course queue and the resume point),
viewing & listening history with remove and clear (D-124, D-127), and
Continue watching / listening.
"""
from datetime import timedelta

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from members.models import Contact
from mobile_api.models import MobileToken
from teachings.forms import TeachingForm
from teachings.models import Teaching, TeachingProgress, TeachingSeries


def make_contact(phone, **flags):
    return Contact.objects.create(
        full_name=f'Test {phone}', phone=phone,
        email=f'{phone.strip("+")}@example.com', is_active=True, **flags)


class Base(TestCase):
    def setUp(self):
        self.member = make_contact(
            '+233900000501', is_member=True, is_student=True)
        self.other = make_contact(
            '+233900000502', is_member=True, is_student=True)
        self.series = TeachingSeries.objects.create(
            title='Conscious Communication')

    def auth(self, contact=None):
        token = MobileToken.issue(contact or self.member)
        return {'HTTP_AUTHORIZATION': f'Bearer {token.access_token}'}

    def teaching(self, topic, **kwargs):
        kwargs.setdefault('status', Teaching.Status.PUBLISHED)
        return Teaching.objects.create(topic=topic, **kwargs)

    def detail(self, teaching, contact=None):
        headers = self.auth(contact) if contact is not False else {}
        return self.client.get(
            f'/api/mobile/v1/teachings/{teaching.slug}/', **headers)


class TeachingPageFieldsTests(Base):
    def test_captions_body_and_read_time(self):
        written = self.teaching(
            'The Wisdom of the Breath', lesson_type='written',
            body=' '.join(['word'] * 401),
            captions_url='https://cdn.example/breath.vtt')
        data = self.detail(written).json()
        self.assertEqual(data['body'].split()[0], 'word')
        # 401 words at 200 a minute, rounded up.
        self.assertEqual(data['read_minutes'], 3)
        self.assertEqual(data['captions_url'],
                         'https://cdn.example/breath.vtt')
        self.assertEqual(data['kind'], 'written')

    def test_no_body_means_no_read_time(self):
        video = self.teaching('Only video')
        self.assertIsNone(self.detail(video).json()['read_minutes'])

    def test_translations_are_listed_both_ways(self):
        original = self.teaching('Breath', language='english')
        twi = self.teaching('Ahome', language='twi', translation_of=original)
        self.teaching('Draft copy', language='twi', translation_of=original,
                      status=Teaching.Status.PENDING)

        from_original = self.detail(original).json()['translations']
        self.assertEqual(from_original, [
            {'slug': twi.slug, 'language': 'twi', 'topic': 'Ahome'}])
        from_twi = self.detail(twi).json()['translations']
        self.assertEqual([t['slug'] for t in from_twi], [original.slug])

    def test_unlinked_teachings_have_no_translations(self):
        self.assertEqual(
            self.detail(self.teaching('Alone')).json()['translations'], [])

    def test_series_position_gives_the_queue_and_next(self):
        first = self.teaching('One', series=self.series, order=1,
                              media_kind='audio', duration_seconds=600)
        second = self.teaching('Two', series=self.series, order=2,
                               media_kind='audio')
        third = self.teaching('Three', series=self.series, order=3)
        position = self.detail(second).json()['series_position']
        self.assertEqual(position['index'], 2)
        self.assertEqual(position['total'], 3)
        self.assertEqual(position['series_title'], 'Conscious Communication')
        self.assertEqual([i['slug'] for i in position['items']],
                         [first.slug, second.slug, third.slug])
        self.assertEqual(position['items'][0]['kind'], 'audio')

    def test_a_teaching_outside_a_course_has_no_position(self):
        self.assertIsNone(
            self.detail(self.teaching('Loose')).json()['series_position'])

    def test_progress_is_returned_to_resume_from(self):
        video = self.teaching('Resume me', duration_seconds=1000)
        TeachingProgress.objects.create(
            contact=self.member, teaching=video, percent=40,
            position_seconds=400)
        progress = self.detail(video).json()['progress']
        self.assertEqual(progress['position_seconds'], 400)
        self.assertEqual(progress['percent'], 40)
        self.assertFalse(progress['completed'])

    def test_a_guest_gets_no_progress(self):
        video = self.teaching('Public')
        self.assertIsNone(self.detail(video, contact=False).json()['progress'])

    def test_the_locked_preview_never_carries_the_body(self):
        private = self.teaching('Private text', tier='premium',
                                lesson_type='written', body='Secret words')
        guest = self.detail(private, contact=False).json()
        self.assertTrue(guest['locked'])
        self.assertNotIn('body', guest)
        self.assertNotIn('captions_url', guest)


class LessonProgressTests(Base):
    def post(self, teaching, **data):
        return self.client.post(
            reverse('mobile_api:learning_lesson_progress', args=[teaching.id]),
            data, content_type='application/json', **self.auth())

    def test_ninety_percent_completes(self):
        video = self.teaching('Long one', duration_seconds=1000)
        body = self.post(video, percent=91, position_seconds=910).json()
        self.assertTrue(body['completed'])

    def test_position_follows_a_seek_back(self):
        video = self.teaching('Seek', duration_seconds=1000)
        self.post(video, percent=50, position_seconds=500)
        body = self.post(video, percent=20, position_seconds=200).json()
        self.assertEqual(body['position_seconds'], 200)
        self.assertEqual(body['progress_percentage'], 50)


class HistoryTests(Base):
    list_url = '/api/mobile/v1/learning/history/'
    clear_url = '/api/mobile/v1/learning/history/clear/'

    def item_url(self, teaching):
        return f'/api/mobile/v1/learning/history/{teaching.id}/'

    def viewed(self, teaching, days_ago=0, contact=None, **kwargs):
        row = TeachingProgress.objects.create(
            contact=contact or self.member, teaching=teaching, **kwargs)
        TeachingProgress.objects.filter(pk=row.pk).update(
            last_viewed_at=timezone.now() - timedelta(days=days_ago))
        return row

    def test_history_is_signed_in_only(self):
        self.assertEqual(self.client.get(self.list_url).status_code, 401)
        self.assertEqual(self.client.post(self.clear_url).status_code, 401)

    def test_lists_most_recent_first_with_progress(self):
        older = self.teaching('Older', media_kind='audio')
        newer = self.teaching('Newer')
        self.viewed(older, days_ago=2, percent=40)
        self.viewed(newer, days_ago=0, percent=61)
        self.viewed(self.teaching('Someone else'), contact=self.other)
        data = self.client.get(self.list_url, **self.auth()).json()
        self.assertEqual([r['title'] for r in data['results']],
                         ['Newer', 'Older'])
        self.assertEqual(data['results'][0]['progress_percentage'], 61)
        self.assertEqual(data['results'][1]['kind'], 'audio')
        self.assertFalse(data['has_more'])

    def test_pages_with_offset(self):
        for n in range(3):
            self.viewed(self.teaching(f'T{n}'), days_ago=n)
        first = self.client.get(
            self.list_url, {'limit': 2}, **self.auth()).json()
        self.assertTrue(first['has_more'])
        self.assertEqual(first['next_offset'], 2)
        second = self.client.get(
            self.list_url, {'limit': 2, 'offset': 2}, **self.auth()).json()
        self.assertEqual([r['title'] for r in second['results']], ['T2'])

    def test_remove_hides_one_row_and_keeps_progress(self):
        kept = self.teaching('Kept')
        gone = self.teaching('Gone')
        self.viewed(kept)
        row = self.viewed(gone, percent=100, completed=True)
        response = self.client.delete(self.item_url(gone), **self.auth())
        self.assertEqual(response.status_code, 204)
        titles = [r['title'] for r in self.client.get(
            self.list_url, **self.auth()).json()['results']]
        self.assertEqual(titles, ['Kept'])
        row.refresh_from_db()
        self.assertTrue(row.completed)
        self.assertEqual(row.percent, 100)

    def test_clear_hides_everything_and_keeps_progress(self):
        for n in range(2):
            self.viewed(self.teaching(f'C{n}'), percent=50)
        body = self.client.post(self.clear_url, **self.auth()).json()
        self.assertEqual(body['hidden'], 2)
        self.assertEqual(self.client.get(
            self.list_url, **self.auth()).json()['results'], [])
        self.assertEqual(
            TeachingProgress.objects.filter(
                contact=self.member, percent=50).count(), 2)

    def test_clearing_touches_only_my_rows(self):
        mine = self.teaching('Mine')
        theirs = self.teaching('Theirs')
        self.viewed(mine)
        self.viewed(theirs, contact=self.other)
        self.client.post(self.clear_url, **self.auth())
        titles = [r['title'] for r in self.client.get(
            self.list_url, **self.auth(self.other)).json()['results']]
        self.assertEqual(titles, ['Theirs'])

    def test_opening_again_brings_a_hidden_row_back(self):
        teaching = self.teaching('Again')
        self.viewed(teaching, days_ago=1)
        self.client.delete(self.item_url(teaching), **self.auth())
        self.detail(teaching)  # opening records the view again
        titles = [r['title'] for r in self.client.get(
            self.list_url, **self.auth()).json()['results']]
        self.assertEqual(titles, ['Again'])

    def test_cleared_rows_leave_recently_viewed(self):
        teaching = self.teaching('Recent')
        self.viewed(teaching)
        self.client.post(self.clear_url, **self.auth())
        summary = self.client.get(
            '/api/mobile/v1/learning/summary/', **self.auth()).json()
        self.assertEqual(summary['recently_viewed'], [])


class ContinueInProgressTests(Base):
    url = '/api/mobile/v1/learning/continue/'

    def test_in_progress_lists_started_unfinished_with_time_left(self):
        audio = self.teaching('Listening Without Judgement',
                              media_kind='audio', duration_seconds=1080)
        video = self.teaching('The Witnessing Mind', duration_seconds=1860)
        done = self.teaching('Done', duration_seconds=600)
        untouched = self.teaching('Untouched', duration_seconds=600)
        TeachingProgress.objects.create(
            contact=self.member, teaching=audio, percent=40,
            position_seconds=432)
        TeachingProgress.objects.create(
            contact=self.member, teaching=video, percent=61)
        TeachingProgress.objects.create(
            contact=self.member, teaching=done, percent=100, completed=True)
        TeachingProgress.objects.create(
            contact=self.member, teaching=untouched)

        rows = self.client.get(self.url, **self.auth()).json()['in_progress']
        by_title = {r['title']: r for r in rows}
        self.assertEqual(set(by_title),
                         {'Listening Without Judgement', 'The Witnessing Mind'})
        self.assertEqual(by_title['Listening Without Judgement']['kind'],
                         'audio')
        self.assertEqual(
            by_title['Listening Without Judgement']['remaining_seconds'], 648)
        # No position: estimated from the percentage.
        self.assertEqual(
            by_title['The Witnessing Mind']['remaining_seconds'],
            1860 - round(1860 * 61 / 100))

    def test_removed_rows_leave_continue(self):
        video = self.teaching('Removed', duration_seconds=600)
        TeachingProgress.objects.create(
            contact=self.member, teaching=video, percent=30)
        self.client.delete(
            f'/api/mobile/v1/learning/history/{video.id}/', **self.auth())
        rows = self.client.get(self.url, **self.auth()).json()['in_progress']
        self.assertEqual(rows, [])


class TeachingFormTests(Base):
    def data(self, **overrides):
        base = {'topic': 'New written', 'format': 'lecture',
                'language': 'english', 'status': 'published',
                'lesson_type': 'written', 'body': '# Title\n\nText.'}
        base.update(overrides)
        return base

    def test_body_captions_and_lesson_type_are_saved(self):
        form = TeachingForm(data=self.data(
            captions_url='https://cdn.example/a.vtt'))
        self.assertTrue(form.is_valid(), form.errors)
        teaching = form.save()
        self.assertEqual(teaching.lesson_type, 'written')
        self.assertEqual(teaching.body, '# Title\n\nText.')
        self.assertEqual(teaching.captions_url, 'https://cdn.example/a.vtt')

    def test_quick_add_without_lesson_type_defaults_to_video(self):
        form = TeachingForm(data={'topic': 'Quick', 'format': 'lecture',
                                  'language': 'english',
                                  'status': 'pending'})
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.save().lesson_type, 'video')

    def test_a_translation_must_change_language(self):
        original = self.teaching('Original', language='english')
        form = TeachingForm(data=self.data(translation_of=original.pk))
        self.assertFalse(form.is_valid())
        self.assertIn('translation_of', form.errors)
        ok = TeachingForm(data=self.data(
            topic='Twi version', language='twi', translation_of=original.pk))
        self.assertTrue(ok.is_valid(), ok.errors)

    def test_only_originals_are_offered(self):
        original = self.teaching('Root', language='english')
        twi = self.teaching('Root twi', language='twi',
                            translation_of=original)
        choices = TeachingForm().fields['translation_of'].queryset
        self.assertIn(original, choices)
        self.assertNotIn(twi, choices)
