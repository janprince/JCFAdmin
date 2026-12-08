"""Wallpapers and the media kit (D-126): the app's lists and the
dashboard pages staff upload them from."""
import io

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from PIL import Image
from rest_framework.test import APITestCase

from media_library.models import MediaKitAsset, Wallpaper
from members.models import Contact

from .models import MobileToken

API = '/api/mobile/v1/'
WALLPAPERS = API + 'wallpapers/'
MEDIA_KIT = API + 'media-kit/'

_INMEM_STORAGE = {
    'default': {'BACKEND': 'django.core.files.storage.InMemoryStorage'},
    'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
}


def png(name, width, height):
    buffer = io.BytesIO()
    Image.new('RGB', (width, height), (20, 30, 90)).save(buffer, 'PNG')
    return SimpleUploadedFile(name, buffer.getvalue(),
                              content_type='image/png')


@override_settings(STORAGES=_INMEM_STORAGE)
class WallpaperFixture(APITestCase):
    def setUp(self):
        self.member = Contact.objects.create(
            full_name='Mem Ber', phone='+233200000191',
            email='mem-wp@example.com', is_active=True, is_member=True)
        # Has a token but is not a member by tiers' rules (inactive).
        self.lapsed = Contact.objects.create(
            full_name='Lap Sed', phone='+233200000192',
            email='lapsed-wp@example.com', is_active=False, is_member=True)

        self.cosmic = Wallpaper.objects.create(
            title='Cosmic Dawn', category='cosmic', order=1,
            image_phone=png('p.png', 12, 26),
            image_desktop=png('d.png', 32, 18))
        self.nature = Wallpaper.objects.create(
            title='Forest Light', category='nature', order=2,
            image_phone=png('n.png', 10, 20))
        self.members_only = Wallpaper.objects.create(
            title='Members Sky', category='symbols', audience='members',
            order=3, image_phone=png('m.png', 10, 20),
            image_tablet=png('t.png', 20, 28))
        self.hidden = Wallpaper.objects.create(
            title='Draft', category='light', is_published=False,
            image_phone=png('h.png', 10, 20))

        self.logo = MediaKitAsset.objects.create(
            title='JCF logo', kind='logo', order=1,
            file=SimpleUploadedFile('logo.svg', b'<svg/>' * 10,
                                    content_type='image/svg+xml'))
        self.draft_asset = MediaKitAsset.objects.create(
            title='Old brochure', kind='document', is_published=False,
            file=SimpleUploadedFile('b.pdf', b'%PDF' * 5))

    def auth(self, contact):
        token = MobileToken.issue(contact)
        return {'HTTP_AUTHORIZATION': f'Bearer {token.access_token}'}


class WallpaperModelTests(WallpaperFixture):
    def test_dimensions_are_recorded(self):
        self.assertEqual((self.cosmic.phone_width, self.cosmic.phone_height),
                         (12, 26))
        self.assertEqual(
            (self.cosmic.desktop_width, self.cosmic.desktop_height), (32, 18))
        self.assertIsNone(self.cosmic.tablet_width)

    def test_media_kit_records_its_size(self):
        self.assertEqual(self.logo.size_bytes, len(b'<svg/>' * 10))


class WallpaperListTests(WallpaperFixture):
    def test_guest_sees_public_only(self):
        res = self.client.get(WALLPAPERS)
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual([w['id'] for w in data['results']],
                         [self.cosmic.id, self.nature.id])
        self.assertEqual(data['categories'], [
            {'value': 'cosmic', 'label': 'Cosmic', 'count': 1},
            {'value': 'nature', 'label': 'Nature', 'count': 1},
        ])
        self.assertFalse(data['media_kit_allowed'])

    def test_member_also_sees_members_wallpapers(self):
        data = self.client.get(WALLPAPERS, **self.auth(self.member)).json()
        self.assertEqual([w['id'] for w in data['results']],
                         [self.cosmic.id, self.nature.id,
                          self.members_only.id])
        self.assertIn({'value': 'symbols', 'label': 'Symbols', 'count': 1},
                      data['categories'])
        self.assertTrue(data['media_kit_allowed'])

    def test_category_filter_keeps_every_chip(self):
        data = self.client.get(WALLPAPERS + '?category=nature').json()
        self.assertEqual([w['id'] for w in data['results']],
                         [self.nature.id])
        self.assertEqual(len(data['categories']), 2)

    def test_sizes_only_when_uploaded(self):
        data = self.client.get(WALLPAPERS, **self.auth(self.member)).json()
        rows = {w['id']: w for w in data['results']}
        cosmic = rows[self.cosmic.id]
        self.assertEqual(set(cosmic['sizes']), {'phone', 'desktop'})
        self.assertEqual(cosmic['sizes']['phone']['width'], 12)
        self.assertEqual(cosmic['sizes']['phone']['height'], 26)
        self.assertEqual(cosmic['sizes']['desktop']['width'], 32)
        self.assertEqual(cosmic['thumbnail_url'],
                         cosmic['sizes']['phone']['url'])
        self.assertEqual(cosmic['audience'], 'public')
        self.assertEqual(set(rows[self.nature.id]['sizes']), {'phone'})
        self.assertEqual(set(rows[self.members_only.id]['sizes']),
                         {'phone', 'tablet'})


class MediaKitTests(WallpaperFixture):
    def test_guest_gets_401(self):
        self.assertEqual(self.client.get(MEDIA_KIT).status_code, 401)

    def test_non_member_gets_403_members_only(self):
        res = self.client.get(MEDIA_KIT, **self.auth(self.lapsed))
        self.assertEqual(res.status_code, 403)
        self.assertEqual(res.json()['code'], 'members_only')

    def test_non_member_sees_public_wallpapers_only(self):
        data = self.client.get(WALLPAPERS, **self.auth(self.lapsed)).json()
        self.assertNotIn(self.members_only.id,
                         [w['id'] for w in data['results']])
        self.assertFalse(data['media_kit_allowed'])

    def test_member_gets_published_assets(self):
        res = self.client.get(MEDIA_KIT, **self.auth(self.member))
        self.assertEqual(res.status_code, 200)
        results = res.json()['results']
        self.assertEqual([a['id'] for a in results], [self.logo.id])
        asset = results[0]
        self.assertEqual(asset['kind'], 'logo')
        self.assertTrue(asset['file_url'])
        self.assertEqual(asset['thumbnail_url'], '')
        self.assertEqual(asset['size_bytes'], self.logo.size_bytes)


@override_settings(STORAGES=_INMEM_STORAGE)
class MediaLibraryDashboardTests(TestCase):
    PAGES = ('media_library:wallpaper_list', 'media_library:wallpaper_create',
             'media_library:mediakit_list', 'media_library:mediakit_create')

    def setUp(self):
        users = get_user_model().objects
        self.staff = users.create_user(
            username='staff-media', email='staff-media@jcf.org',
            password='x', is_staff=True)
        self.plain = users.create_user(
            username='plain-media', email='plain-media@jcf.org',
            password='x')

    def test_pages_need_a_login(self):
        for name in self.PAGES:
            res = self.client.get(reverse(name))
            self.assertEqual(res.status_code, 302, name)
            self.assertIn('/login/', res['Location'])

    def test_pages_need_staff(self):
        self.client.force_login(self.plain)
        for name in self.PAGES:
            self.assertEqual(self.client.get(reverse(name)).status_code,
                             403, name)

    def test_staff_can_list_create_edit_and_delete(self):
        self.client.force_login(self.staff)
        for name in self.PAGES:
            self.assertEqual(self.client.get(reverse(name)).status_code,
                             200, name)
        res = self.client.post(reverse('media_library:wallpaper_create'), {
            'title': 'New Sky', 'category': 'light', 'audience': 'public',
            'order': 0, 'is_published': 'on',
            'image_phone': png('new.png', 9, 19),
        })
        self.assertEqual(res.status_code, 302)
        wallpaper = Wallpaper.objects.get(title='New Sky')
        self.assertEqual(wallpaper.phone_width, 9)

        res = self.client.post(
            reverse('media_library:wallpaper_update', args=[wallpaper.pk]), {
                'title': 'New Sky II', 'category': 'light',
                'audience': 'members', 'order': 1, 'is_published': 'on',
            })
        self.assertEqual(res.status_code, 302)
        wallpaper.refresh_from_db()
        self.assertEqual(wallpaper.audience, 'members')

        res = self.client.post(reverse('media_library:mediakit_create'), {
            'title': 'Photo', 'kind': 'photo', 'order': 0,
            'is_published': 'on', 'file': png('photo.png', 5, 5),
        })
        self.assertEqual(res.status_code, 302)
        asset = MediaKitAsset.objects.get(title='Photo')
        self.assertTrue(asset.size_bytes)

        self.client.post(
            reverse('media_library:wallpaper_delete', args=[wallpaper.pk]))
        self.client.post(
            reverse('media_library:mediakit_delete', args=[asset.pk]))
        self.assertFalse(Wallpaper.objects.filter(pk=wallpaper.pk).exists())
        self.assertFalse(MediaKitAsset.objects.filter(pk=asset.pk).exists())
