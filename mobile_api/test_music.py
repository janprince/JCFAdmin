"""Learn phase 4 (designs 5.15–5.18, 5.22): Music & chants, JCF and
member playlists, and the unified Saved list (D-124, D-125, D-147)."""
from datetime import timedelta

from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone
from rest_framework.test import APITestCase

from activities.live_models import LiveSave, LiveSession
from activities.models import Activity, ActivitySave
from engagement.models import DailyInspiration, InspirationSave
from members.models import Contact
from music.models import Playlist, PlaylistItem, Track, TrackPlay
from teachings.models import Teaching

from .models import MobileToken, SavedItem

API = '/api/mobile/v1/'
SAVED = API + 'saved/'
TOGGLE = API + 'saved/toggle/'


class MusicFixture(APITestCase):
    def setUp(self):
        self.member = Contact.objects.create(
            full_name='Mem Ber', phone='+233200000081',
            email='mem-music@example.com', is_active=True, is_member=True)
        self.student = Contact.objects.create(
            full_name='Stu Dent', phone='+233200000082',
            email='stu-music@example.com', is_active=True, is_member=True,
            is_student=True)
        self.other = Contact.objects.create(
            full_name='Oth Er', phone='+233200000083',
            email='other-music@example.com', is_active=True, is_member=True)

        def track(title, kind='chant', **kw):
            kw.setdefault('audio_url', f'https://cdn.example/{title}.mp3')
            return Track.objects.create(title=title, kind=kind, **kw)

        self.peace = track('Evening Peace Chant', credit='JCF Choir · Accra',
                           duration_seconds=260, file_size_bytes=4_000_000,
                           words='Peace within', meaning='Inner calm',
                           order=1)
        self.awaken = track('Awakening Chant', duration_seconds=365,
                            file_size_bytes=6_000_000, order=2)
        self.song = track('Gratitude Song', kind='song', duration_seconds=228)
        self.members_only = track('Members Chant', audience='members')
        self.private = track('Students Chant', audience='students')
        self.hidden = track('Draft Chant', is_published=False)

        self.audio_teaching = Teaching.objects.create(
            topic='Listening Without Judgement', status='published',
            media_kind='audio', duration_seconds=600)
        self.premium = Teaching.objects.create(
            topic='The Observer Within', status='published', tier='premium',
            media_kind='video', duration_seconds=1800)

        self.morning = Playlist.objects.create(
            title='Morning Chants', is_featured=True, order=1)
        for order, item in enumerate([self.peace, self.awaken,
                                      self.private]):
            PlaylistItem.objects.create(playlist=self.morning, track=item,
                                        order=order)
        PlaylistItem.objects.create(playlist=self.morning,
                                    teaching=self.premium, order=9)
        self.rest = Playlist.objects.create(title='Deep Rest', order=2)
        PlaylistItem.objects.create(playlist=self.rest, track=self.song)

    def auth(self, contact):
        token = MobileToken.issue(contact)
        return {'HTTP_AUTHORIZATION': f'Bearer {token.access_token}'}


class TrackModelTests(MusicFixture):
    def test_upload_records_its_size_and_slugs_are_unique(self):
        upload = SimpleUploadedFile('c.mp3', b'x' * 2048,
                                    content_type='audio/mpeg')
        track = Track(title='Evening Peace Chant', audio_file=upload)
        track.save()
        self.assertEqual(track.file_size_bytes, 2048)
        self.assertEqual(track.slug, 'evening-peace-chant-2')

    def test_one_featured_playlist_and_never_a_members(self):
        Playlist.objects.create(title='New Week', is_featured=True)
        self.morning.refresh_from_db()
        self.assertFalse(self.morning.is_featured)
        own = Playlist.objects.create(title='Mine', owner=self.member,
                                      is_featured=True)
        self.assertFalse(own.is_featured)


class TrackApiTests(MusicFixture):
    def titles(self, res):
        return [r['title'] for r in res.data['results']]

    def test_guest_sees_public_published_tracks_by_kind(self):
        res = self.client.get(API + 'music/tracks/', {'kind': 'chant'})
        self.assertEqual(self.titles(res),
                         ['Evening Peace Chant', 'Awakening Chant'])
        self.assertEqual(self.client.get(
            API + 'music/tracks/', {'kind': 'opera'}).status_code, 400)

    def test_tiers_open_members_and_students_tracks(self):
        member = self.client.get(API + 'music/tracks/', {'kind': 'chant'},
                                 **self.auth(self.member))
        self.assertIn('Members Chant', self.titles(member))
        self.assertNotIn('Students Chant', self.titles(member))
        student = self.client.get(API + 'music/tracks/', {'kind': 'chant'},
                                  **self.auth(self.student))
        self.assertIn('Students Chant', self.titles(student))

    def test_search_matches_title_credit_and_words(self):
        res = self.client.get(API + 'music/tracks/', {'search': 'accra'})
        self.assertEqual(self.titles(res), ['Evening Peace Chant'])
        res = self.client.get(API + 'music/tracks/', {'search': 'within'})
        self.assertEqual(self.titles(res), ['Evening Peace Chant'])

    def test_detail_has_words_meaning_share_and_saved(self):
        auth = self.auth(self.member)
        SavedItem.objects.create(contact=self.member, kind='track',
                                 object_id=self.peace.id)
        res = self.client.get(API + f'music/tracks/{self.peace.id}/', **auth)
        self.assertEqual(res.data['words'], 'Peace within')
        self.assertEqual(res.data['meaning'], 'Inner calm')
        self.assertTrue(res.data['share_url'].endswith(
            '/music/evening-peace-chant'))
        self.assertTrue(res.data['saved'])
        self.assertEqual(self.client.get(
            API + f'music/tracks/{self.hidden.id}/').status_code, 404)
        self.assertEqual(self.client.get(
            API + f'music/tracks/{self.private.id}/').status_code, 404)

    def test_played_feeds_recently_played(self):
        auth = self.auth(self.member)
        url = API + f'music/tracks/{self.awaken.id}/played/'
        self.assertEqual(self.client.post(url).status_code, 401)
        self.client.post(url, **auth)
        res = self.client.post(url, **auth)
        self.assertEqual(res.data['play_count'], 2)
        home = self.client.get(API + 'music/home/', **auth)
        self.assertEqual([r['title'] for r in home.data['recent']],
                         ['Awakening Chant'])

    def test_home_has_featured_and_kind_counts(self):
        res = self.client.get(API + 'music/home/')
        self.assertEqual(res.data['featured']['title'], 'Morning Chants')
        counts = {k['value']: k['count'] for k in res.data['kinds']}
        self.assertEqual(counts, {'chant': 2, 'song': 1,
                                  'instrumental': 0, 'sleep': 0})
        self.assertEqual(res.data['recent'], [])


class PlaylistApiTests(MusicFixture):
    def test_curated_list_featured_first_with_totals(self):
        res = self.client.get(API + 'playlists/')
        self.assertEqual([p['title'] for p in res.data['results']],
                         ['Morning Chants', 'Deep Rest'])
        morning = res.data['results'][0]
        # A guest sees the two public chants only: the students chant and
        # the private teaching are left out.
        self.assertEqual(morning['item_count'], 2)
        self.assertEqual(morning['total_duration_seconds'], 625)
        self.assertEqual(morning['total_size_bytes'], 10_000_000)
        self.assertTrue(morning['size_complete'])
        self.assertTrue(morning['is_curated'])

    def test_detail_shows_locked_teaching_to_a_member_with_a_path(self):
        res = self.client.get(API + f'playlists/{self.morning.id}/',
                              **self.auth(self.member))
        kinds = [i['kind'] for i in res.data['items']]
        self.assertEqual(kinds, ['track', 'track', 'teaching'])
        self.assertTrue(res.data['items'][2]['teaching']['is_locked'])
        self.assertEqual(res.data['items'][2]['teaching']['media_url'], '')
        self.assertFalse(res.data['size_complete'])

    def test_member_playlist_crud(self):
        auth = self.auth(self.member)
        self.assertEqual(self.client.post(
            API + 'playlists/mine/', {'title': 'x'}).status_code, 401)
        self.assertEqual(self.client.post(
            API + 'playlists/mine/', {'title': '  '}, format='json',
            **auth).status_code, 400)
        created = self.client.post(API + 'playlists/mine/',
                                   {'title': 'Before sleep'},
                                   format='json', **auth)
        self.assertEqual(created.status_code, 201)
        pk = created.data['id']
        self.assertTrue(created.data['is_mine'])

        items = API + f'playlists/{pk}/items/'
        a = self.client.post(items, {'kind': 'track',
                                     'object_id': self.peace.id},
                             format='json', **auth)
        self.assertEqual(a.status_code, 201)
        again = self.client.post(items, {'kind': 'track',
                                         'object_id': self.peace.id},
                                 format='json', **auth)
        self.assertFalse(again.data['added'])
        b = self.client.post(items, {'kind': 'teaching',
                                     'object_id': self.audio_teaching.id},
                             format='json', **auth)
        self.assertEqual(b.data['item_count'], 2)
        self.assertTrue(b.data['items'][1]['teaching']['media_url'] == '')

        ids = [i['id'] for i in b.data['items']]
        order = self.client.put(API + f'playlists/{pk}/items/order/',
                                {'item_ids': list(reversed(ids))},
                                format='json', **auth)
        self.assertEqual([i['id'] for i in order.data['items']],
                         list(reversed(ids)))
        bad = self.client.put(API + f'playlists/{pk}/items/order/',
                              {'item_ids': ids[:1]}, format='json', **auth)
        self.assertEqual(bad.status_code, 400)

        removed = self.client.delete(
            API + f'playlists/{pk}/items/{ids[0]}/', **auth)
        self.assertEqual(removed.data['item_count'], 1)

        renamed = self.client.patch(API + f'playlists/{pk}/',
                                    {'title': 'Night'}, format='json', **auth)
        self.assertEqual(renamed.data['title'], 'Night')
        mine = self.client.get(API + 'playlists/mine/', **auth)
        self.assertEqual([p['title'] for p in mine.data['results']],
                         ['Night'])
        self.assertEqual(self.client.delete(
            API + f'playlists/{pk}/', **auth).status_code, 204)
        self.assertFalse(Playlist.objects.filter(pk=pk).exists())

    def test_member_playlists_are_private(self):
        own = Playlist.objects.create(title='Mine', owner=self.member)
        other = self.auth(self.other)
        self.assertEqual(self.client.get(
            API + f'playlists/{own.id}/', **other).status_code, 404)
        self.assertEqual(self.client.get(
            API + f'playlists/{own.id}/').status_code, 404)
        self.assertEqual(self.client.patch(
            API + f'playlists/{own.id}/', {'title': 'Hacked'},
            format='json', **other).status_code, 404)
        self.assertEqual(self.client.delete(
            API + f'playlists/{self.morning.id}/',
            **self.auth(self.member)).status_code, 404)
        self.assertNotIn('Mine', [p['title'] for p in self.client.get(
            API + 'playlists/', **other).data['results']])


class SavedUnifiedTests(MusicFixture):
    def setUp(self):
        super().setUp()
        self.inspiration = DailyInspiration.objects.create(
            date=timezone.localdate(), title='Freedom begins within',
            quote='Freedom begins within.')
        self.activity = Activity.objects.create(
            title='Sunday Satsang', kind='live', audience='public',
            starts_at=timezone.now() - timedelta(days=2),
            duration_minutes=60)
        self.session = LiveSession.objects.create(
            activity=self.activity, playback_url='https://x/live.m3u8')

    def test_toggle_writes_every_kind_to_its_table(self):
        auth = self.auth(self.member)
        for kind, object_id in [('track', self.peace.id),
                                ('playlist', self.morning.id),
                                ('inspiration', self.inspiration.id),
                                ('activity', self.activity.id),
                                ('replay', self.activity.id)]:
            res = self.client.post(TOGGLE, {'kind': kind,
                                            'object_id': object_id,
                                            'saved': True},
                                   format='json', **auth)
            self.assertEqual(res.status_code, 200, kind)
            self.assertTrue(res.data['saved'])
        self.assertEqual(SavedItem.objects.filter(
            contact=self.member).count(), 2)
        self.assertTrue(InspirationSave.objects.filter(
            contact=self.member).exists())
        self.assertTrue(ActivitySave.objects.filter(
            contact=self.member).exists())
        self.assertTrue(LiveSave.objects.filter(
            contact=self.member).exists())
        # 'chant' (the old name) still means a track.
        res = self.client.post(TOGGLE, {'kind': 'chant',
                                        'object_id': self.peace.id,
                                        'saved': False},
                               format='json', **auth)
        self.assertEqual(res.data['kind'], 'track')
        self.assertFalse(SavedItem.objects.filter(kind='track').exists())

    def test_list_merges_kinds_newest_first_with_counts(self):
        SavedItem.objects.create(contact=self.member, kind='teaching',
                                 object_id=self.audio_teaching.id)
        SavedItem.objects.create(contact=self.member, kind='track',
                                 object_id=self.awaken.id)
        InspirationSave.objects.create(contact=self.member,
                                       inspiration=self.inspiration)
        LiveSave.objects.create(contact=self.member, session=self.session)
        # A track the member may no longer open is skipped.
        SavedItem.objects.create(contact=self.member, kind='track',
                                 object_id=self.private.id)
        res = self.client.get(SAVED, **self.auth(self.member))
        self.assertEqual([r['kind'] for r in res.data['results']],
                         ['replay', 'inspiration', 'track', 'teaching'])
        self.assertEqual(res.data['counts']['track'], 1)
        self.assertEqual(res.data['counts']['activity'], 0)
        self.assertEqual(res.data['total'], 4)
        self.assertEqual(res.data['results'][2]['title'], 'Awakening Chant')
        only = self.client.get(SAVED, {'kind': 'inspiration'},
                               **self.auth(self.member))
        self.assertEqual(only.data['count'], 1)
        self.assertEqual(only.data['total'], 4)

    def test_saved_is_signed_in_only(self):
        self.assertEqual(self.client.get(SAVED).status_code, 401)
        self.assertEqual(self.client.post(TOGGLE, {
            'kind': 'track', 'object_id': self.peace.id}).status_code, 401)

    def test_saved_playlist_row_and_trackplay_cleanup(self):
        SavedItem.objects.create(contact=self.member, kind='playlist',
                                 object_id=self.rest.id)
        res = self.client.get(SAVED, **self.auth(self.member))
        row = res.data['results'][0]
        self.assertEqual(row['playlist']['item_count'], 1)
        TrackPlay.objects.create(contact=self.member, track=self.song,
                                 last_played_at=timezone.now())
        self.song.delete()
        self.assertFalse(TrackPlay.objects.exists())
