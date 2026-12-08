"""Dashboard authoring for Music & chants reaches the app (5.15–5.18)."""
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse

from members.models import Contact

from .models import Playlist, PlaylistItem, Track


class MusicDashboardTests(TestCase):
    def setUp(self):
        self.staff = get_user_model().objects.create_user(
            username='staff-music', email='staff-music@jcf.org', password='x')
        self.client.force_login(self.staff)

    def test_pages_need_a_login(self):
        self.client.logout()
        for name in ('music:track_list', 'music:playlist_list'):
            res = self.client.get(reverse(name))
            self.assertEqual(res.status_code, 302)

    def test_create_track_with_upload_records_size(self):
        upload = SimpleUploadedFile('peace.mp3', b'x' * 4096,
                                    content_type='audio/mpeg')
        res = self.client.post(reverse('music:track_create'), {
            'title': 'Evening Peace Chant', 'kind': 'chant',
            'credit': 'JCF Choir · Accra', 'audio_file': upload,
            'duration_seconds': 260, 'words': 'Peace within',
            'meaning': 'Inner calm', 'language': 'english',
            'audience': 'public', 'order': 0, 'is_published': 'on',
        })
        self.assertEqual(res.status_code, 302)
        track = Track.objects.get()
        self.assertEqual(track.file_size_bytes, 4096)
        self.assertEqual(self.client.get(
            '/api/mobile/v1/music/tracks/').data['results'][0]['title'],
            'Evening Peace Chant')

    def test_track_needs_audio(self):
        res = self.client.post(reverse('music:track_create'), {
            'title': 'Silent', 'kind': 'chant', 'language': 'english',
            'audience': 'public', 'order': 0,
        })
        self.assertEqual(res.status_code, 200)
        self.assertFalse(Track.objects.exists())

    def test_playlist_with_ordered_items(self):
        a = Track.objects.create(title='A', audio_url='https://x/a.mp3')
        b = Track.objects.create(title='B', audio_url='https://x/b.mp3')
        res = self.client.post(reverse('music:playlist_create'), {
            'title': 'Morning Chants', 'description': '', 'order': 0,
            'is_published': 'on', 'is_featured': 'on',
            'items-TOTAL_FORMS': 3, 'items-INITIAL_FORMS': 0,
            'items-MIN_NUM_FORMS': 0, 'items-MAX_NUM_FORMS': 1000,
            'items-0-order': 1, 'items-0-track': b.id,
            'items-1-order': 0, 'items-1-track': a.id,
            'items-2-order': 0,
        })
        self.assertEqual(res.status_code, 302)
        playlist = Playlist.objects.get()
        self.assertTrue(playlist.is_featured)
        self.assertEqual(
            [i.track.title for i in playlist.items.order_by('order')],
            ['A', 'B'])
        home = self.client.get('/api/mobile/v1/music/home/')
        self.assertEqual(home.data['featured']['title'], 'Morning Chants')

    def test_item_needs_a_track_or_a_teaching_not_both(self):
        res = self.client.post(reverse('music:playlist_create'), {
            'title': 'Broken', 'order': 0, 'is_published': 'on',
            'items-TOTAL_FORMS': 1, 'items-INITIAL_FORMS': 0,
            'items-MIN_NUM_FORMS': 0, 'items-MAX_NUM_FORMS': 1000,
            'items-0-order': 5,
        })
        self.assertEqual(res.status_code, 200)
        self.assertFalse(Playlist.objects.exists())

    def test_member_playlists_are_not_listed_or_editable(self):
        owner = Contact.objects.create(
            full_name='Mem', phone='+233200000091', email='m91@example.com',
            is_active=True, is_member=True)
        own = Playlist.objects.create(title='Private mix', owner=owner)
        PlaylistItem.objects.create(
            playlist=own,
            track=Track.objects.create(title='C', audio_url='https://x/c'))
        res = self.client.get(reverse('music:playlist_list'))
        self.assertNotContains(res, 'Private mix')
        self.assertEqual(self.client.get(
            reverse('music:playlist_update', args=[own.pk])).status_code, 404)
