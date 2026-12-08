"""Learn phase 5: offline downloads (D-123, D-124).

What a reader may take offline — teachings and tracks — the course's
download total, and the online re-check that tells the app which
downloads to remove."""
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from rest_framework.test import APITestCase

from members.models import Contact
from music.models import Track
from teachings.models import Teaching, TeachingSeries

from .models import MobileToken

API = '/api/mobile/v1/'
CHECK = API + 'downloads/check/'

_INMEM_STORAGE = {
    'default': {'BACKEND': 'django.core.files.storage.InMemoryStorage'},
    'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
}


def _upload(name, size):
    return SimpleUploadedFile(name, b'x' * size, content_type='video/mp4')


@override_settings(STORAGES=_INMEM_STORAGE)
class DownloadFixture(APITestCase):
    def setUp(self):
        self.member = Contact.objects.create(
            full_name='Mem Ber', phone='+233200000181',
            email='mem-dl@example.com', is_active=True, is_member=True)
        self.student = Contact.objects.create(
            full_name='Stu Dent', phone='+233200000182',
            email='stu-dl@example.com', is_active=True, is_member=True,
            is_student=True)

        self.series = TeachingSeries.objects.create(title='Offline Course')

        def teaching(topic, **kw):
            kw.setdefault('status', Teaching.Status.PUBLISHED)
            kw.setdefault('series', self.series)
            return Teaching.objects.create(topic=topic, **kw)

        self.open_video = teaching(
            'Open Video', downloadable=True, media_kind='video',
            media_file=_upload('open.mp4', 1000),
            media_file_high=_upload('open-hd.mp4', 3000), order=1)
        self.open_audio = teaching(
            'Open Audio', downloadable=True, media_kind='audio',
            media_file=_upload('open.mp3', 500),
            # A high file on an audio teaching is never offered.
            media_file_high=_upload('open-hd.mp3', 900), order=2)
        self.not_downloadable = teaching(
            'Stream Only', downloadable=False, media_kind='video',
            media_file=_upload('stream.mp4', 700), order=3)
        self.no_file = teaching(
            'No File', downloadable=True, media_kind='video', order=4)
        self.premium = teaching(
            'Private Video', downloadable=True, media_kind='video',
            tier=Teaching.Tier.PREMIUM,
            media_file=_upload('private.mp4', 2000), order=5)

        self.track = Track.objects.create(
            title='Peace Chant', audio_url='https://cdn.example/peace.mp3',
            file_size_bytes=4000)
        self.members_track = Track.objects.create(
            title='Members Chant', audience='members',
            audio_url='https://cdn.example/members.mp3')
        self.students_track = Track.objects.create(
            title='Students Chant', audience='students',
            audio_url='https://cdn.example/students.mp3')

    def auth(self, contact):
        token = MobileToken.issue(contact)
        return {'HTTP_AUTHORIZATION': f'Bearer {token.access_token}'}

    def teaching_page(self, teaching, contact=None):
        headers = self.auth(contact) if contact else {}
        res = self.client.get(f'{API}teachings/{teaching.slug}/', **headers)
        self.assertEqual(res.status_code, 200)
        return res.json()


class TeachingSizeTests(DownloadFixture):
    def test_upload_records_both_sizes(self):
        self.assertEqual(self.open_video.media_size_bytes, 1000)
        self.assertEqual(self.open_video.media_high_size_bytes, 3000)
        self.assertIsNone(self.no_file.media_size_bytes)
        self.assertIsNone(self.no_file.media_high_size_bytes)

    def test_clearing_a_file_clears_its_size(self):
        self.open_video.media_file_high = None
        self.open_video.save()
        self.open_video.refresh_from_db()
        self.assertIsNone(self.open_video.media_high_size_bytes)
        self.assertEqual(self.open_video.media_size_bytes, 1000)


class TeachingDownloadTests(DownloadFixture):
    def test_guest_is_never_offered_a_download(self):
        download = self.teaching_page(self.open_video)['download']
        self.assertEqual(download, {
            'allowed': False, 'expires_in_days': 28, 'assets': []})

    def test_member_gets_standard_and_high_for_a_video(self):
        download = self.teaching_page(self.open_video, self.member)['download']
        self.assertTrue(download['allowed'])
        self.assertEqual(download['expires_in_days'], 28)
        qualities = [a['quality'] for a in download['assets']]
        self.assertEqual(qualities, ['standard', 'high'])
        standard, high = download['assets']
        self.assertEqual(standard['size_bytes'], 1000)
        self.assertEqual(high['size_bytes'], 3000)
        self.assertTrue(standard['url'])
        self.assertTrue(high['url'])
        self.assertNotEqual(standard['url'], high['url'])

    def test_audio_teaching_has_standard_only(self):
        download = self.teaching_page(self.open_audio, self.member)['download']
        self.assertTrue(download['allowed'])
        self.assertEqual([a['quality'] for a in download['assets']],
                         ['standard'])

    def test_not_downloadable_or_fileless_is_not_allowed(self):
        for teaching in (self.not_downloadable, self.no_file):
            download = self.teaching_page(teaching, self.member)['download']
            self.assertFalse(download['allowed'], teaching.topic)
            self.assertEqual(download['assets'], [])

    def test_locked_teaching_offers_no_download(self):
        page = self.teaching_page(self.premium, self.member)
        self.assertTrue(page['locked'])
        self.assertNotIn('download', page)

    def test_student_may_download_a_private_teaching(self):
        download = self.teaching_page(self.premium, self.student)['download']
        self.assertTrue(download['allowed'])
        self.assertEqual(download['assets'][0]['size_bytes'], 2000)


class TrackDownloadTests(DownloadFixture):
    def test_track_list_rows_carry_download(self):
        guest = self.client.get(f'{API}music/tracks/').json()['results']
        row = next(r for r in guest if r['id'] == self.track.id)
        self.assertEqual(row['download'], {
            'allowed': False, 'expires_in_days': 28, 'assets': []})

        rows = self.client.get(
            f'{API}music/tracks/', **self.auth(self.member)).json()['results']
        row = next(r for r in rows if r['id'] == self.track.id)
        self.assertTrue(row['download']['allowed'])
        self.assertEqual(row['download']['assets'], [{
            'quality': 'standard', 'url': 'https://cdn.example/peace.mp3',
            'size_bytes': 4000}])

    def test_track_detail_carries_download(self):
        res = self.client.get(f'{API}music/tracks/{self.members_track.id}/',
                              **self.auth(self.member)).json()
        self.assertTrue(res['download']['allowed'])
        self.assertIsNone(res['download']['assets'][0]['size_bytes'])


class CourseDownloadTotalTests(DownloadFixture):
    def course(self, contact=None):
        headers = self.auth(contact) if contact else {}
        res = self.client.get(f'{API}series/{self.series.slug}/', **headers)
        self.assertEqual(res.status_code, 200)
        return res.json()

    def lesson_rows(self, payload):
        return [lesson for module in payload['modules']
                for lesson in module['lessons']]

    def test_guest_total_is_zero(self):
        payload = self.course()
        self.assertEqual(payload['download_total_bytes'], 0)
        self.assertEqual(payload['downloadable_count'], 0)

    def test_member_total_skips_locked_and_not_downloadable(self):
        payload = self.course(self.member)
        # Open video (1000) + open audio (500); the private one is locked.
        self.assertEqual(payload['download_total_bytes'], 1500)
        self.assertEqual(payload['downloadable_count'], 2)

    def test_student_total_includes_private(self):
        payload = self.course(self.student)
        self.assertEqual(payload['download_total_bytes'], 3500)
        self.assertEqual(payload['downloadable_count'], 3)

    def test_lesson_rows_say_whether_downloadable(self):
        rows = {r['lesson_id']: r for r in self.lesson_rows(
            self.course(self.member))}
        self.assertTrue(rows[self.open_video.id]['downloadable'])
        self.assertFalse(rows[self.not_downloadable.id]['downloadable'])
        self.assertFalse(rows[self.no_file.id]['downloadable'])
        self.assertEqual(rows[self.open_video.id]['download']['total_bytes'],
                         1000)


class DownloadsCheckTests(DownloadFixture):
    def check(self, body, contact):
        return self.client.post(CHECK, body, format='json',
                                **self.auth(contact))

    def test_guest_gets_401(self):
        res = self.client.post(CHECK, {'teachings': [self.open_video.id]},
                               format='json')
        self.assertEqual(res.status_code, 401)

    def test_returns_only_what_may_still_be_kept(self):
        body = {
            'teachings': [self.open_video.id, self.not_downloadable.id,
                          self.no_file.id, self.premium.id, 999999,
                          'junk', None, True],
            'tracks': [self.track.id, self.members_track.id,
                       self.students_track.id, 'x'],
        }
        res = self.check(body, self.member)
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual(data['teachings'], [self.open_video.id])
        self.assertEqual(sorted(data['tracks']),
                         sorted([self.track.id, self.members_track.id]))
        self.assertEqual(data['expires_in_days'], 28)
        self.assertTrue(data['checked_at'])

    def test_revoked_and_unpublished_drop_out(self):
        ids = [self.open_video.id, self.open_audio.id]
        self.assertEqual(sorted(self.check({'teachings': ids},
                                           self.member).json()['teachings']),
                         sorted(ids))
        Teaching.objects.filter(pk=self.open_video.pk).update(
            downloadable=False)
        Teaching.objects.filter(pk=self.open_audio.pk).update(
            status=Teaching.Status.ARCHIVE)
        Track.objects.filter(pk=self.track.pk).update(is_published=False)
        data = self.check({'teachings': ids, 'tracks': [self.track.id]},
                          self.member).json()
        self.assertEqual(data['teachings'], [])
        self.assertEqual(data['tracks'], [])

    def test_student_who_loses_the_path_loses_private_downloads(self):
        body = {'teachings': [self.premium.id],
                'tracks': [self.students_track.id]}
        data = self.check(body, self.student).json()
        self.assertEqual(data['teachings'], [self.premium.id])
        self.assertEqual(data['tracks'], [self.students_track.id])
        Contact.objects.filter(pk=self.student.pk).update(is_student=False)
        data = self.check(body, self.student).json()
        self.assertEqual(data['teachings'], [])
        self.assertEqual(data['tracks'], [])

    def test_empty_or_odd_body_answers_empty_lists(self):
        for body in ({}, {'teachings': 'nope', 'tracks': {'a': 1}}):
            data = self.check(body, self.member).json()
            self.assertEqual(data['teachings'], [])
            self.assertEqual(data['tracks'], [])

    def test_at_most_500_ids_are_read(self):
        ids = [999_000 + n for n in range(600)] + [self.open_video.id]
        data = self.check({'teachings': ids}, self.member).json()
        self.assertEqual(data['teachings'], [])
