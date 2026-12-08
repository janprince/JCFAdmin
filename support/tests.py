"""Settings & system screens (designs 21–22): contact & support and About
(D-324), report a problem (D-325), data export (D-326), account deletion
(D-327), the FAQ (D-328), what others see (D-329) and the office's queues.

Written with the feature; not run in that build (owner instruction).
"""
import io
import shutil
import tempfile
from datetime import time, timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APITestCase

from centres.models import Centre
from engagement import notify
from engagement.models import DeviceToken, Notification
from groups.models import Group, GroupMembership
from members.models import Contact
from mobile_api.models import MobileToken
from profiles.models import MemberProfile
from teachings.models import Teaching

from . import services
from .models import (AccountDeletionRequest, DataExportRequest, FaqEntry,
                     ProblemReport, SupportSettings)

API = '/api/mobile/v1/'
SHOT_ROOT = tempfile.mkdtemp(prefix='jcf-private-shots-')


def image_bytes(size=(40, 40), fmt='JPEG', exif=False):
    from PIL import Image

    out = io.BytesIO()
    image = Image.new('RGB', size, (20, 120, 200))
    kwargs = {}
    if exif:
        data = Image.Exif()
        data[0x010F] = 'CameraMaker'  # Make
        kwargs['exif'] = data.tobytes()
    image.save(out, format=fmt, **kwargs)
    return out.getvalue()


def make_centre(name, **kwargs):
    defaults = dict(name=name, location='Accra', address='12 Lagos Avenue',
                    description='A quiet hall.', contact_email='centre@example.com',
                    contact_phone='+233201234567', leader_name='Leader',
                    leader_title='Centre Director',
                    whatsapp_link='https://chat.whatsapp.com/xyz')
    defaults.update(kwargs)
    return Centre.objects.create(**defaults)


@override_settings(PROFILE_PHOTOS_LOCAL=True, PROFILE_PHOTO_BUCKET='',
                   PROFILE_PHOTOS_ROOT=SHOT_ROOT, DEBUG=False)
class SupportBase(APITestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(SHOT_ROOT, ignore_errors=True)

    def setUp(self):
        from django.utils.functional import empty

        from profiles.storage import private_photo_storage

        private_photo_storage._wrapped = empty
        cache.clear()  # throttle counters
        self.accra = make_centre('Accra Centre')
        self.ama = Contact.objects.create(
            full_name='Ama Owusu', phone='+233200019001', email='ama-s@example.com',
            is_active=True, is_member=True, centre=self.accra)
        self.kofi = Contact.objects.create(
            full_name='Kofi Mensah', phone='+233200019002', email='kofi-s@example.com',
            is_active=True, is_member=True)
        self.staff = get_user_model().objects.create_user(
            username='office-s', email='office-s@example.com', password='x')

    def auth(self, contact=None):
        token = MobileToken.issue(contact or self.ama)
        return {'HTTP_AUTHORIZATION': f'Bearer {token.access_token}'}


# --- GET support/ ---------------------------------------------------------------

class SupportInfoTests(SupportBase):
    def test_guest_gets_channels_and_about_without_centre(self):
        cfg = SupportSettings.load()
        cfg.whatsapp, cfg.email, cfg.phone = '+233201111111', 'help@jcf.org', '+233302222222'
        cfg.office_days = '1,2,3,4,5'
        cfg.office_opens, cfg.office_closes = time(9, 0), time(17, 0)
        cfg.website, cfg.story_url = 'https://jcf.org', 'https://jcf.org/story'
        cfg.social = [{'name': 'YouTube', 'url': 'https://youtube.com/jcf'}, {'bad': 1}]
        cfg.save()
        make_centre('Closed Centre', is_active=False)
        Teaching.objects.create(topic='A', status='published', language='english')
        Teaching.objects.create(topic='B', status='published', language='twi')
        Teaching.objects.create(topic='C', status='pending', language='english')

        res = self.client.get(API + 'support/')
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual(data['channels'], {'whatsapp': '+233201111111', 'email': 'help@jcf.org',
                                            'phone': '+233302222222'})
        self.assertEqual(data['office_days'], [1, 2, 3, 4, 5])
        self.assertEqual(data['office_opens'], '09:00')
        self.assertEqual(data['office_closes'], '17:00')
        self.assertEqual(data['about']['centres'], 1)
        self.assertEqual(data['about']['teachings'], 2)
        self.assertEqual(data['about']['languages'], 2)
        self.assertEqual(data['about']['social'], [{'name': 'YouTube', 'url': 'https://youtube.com/jcf'}])
        self.assertIsNone(data['centre'])

    def test_defaults_are_blank_and_languages_at_least_one(self):
        data = self.client.get(API + 'support/').json()
        self.assertEqual(data['channels'], {'whatsapp': '', 'email': '', 'phone': ''})
        self.assertEqual(data['about']['languages'], 1)
        self.assertEqual(data['about']['teachings'], 0)

    def test_signed_in_member_gets_their_centre(self):
        data = self.client.get(API + 'support/', **self.auth()).json()
        self.assertEqual(data['centre'], {
            'id': self.accra.id, 'name': 'Accra Centre', 'phone': '+233201234567',
            'email': 'centre@example.com', 'whatsapp_link': 'https://chat.whatsapp.com/xyz'})
        self.assertIsNone(self.client.get(API + 'support/', **self.auth(self.kofi)).json()['centre'])

    def test_stale_token_is_treated_as_guest(self):
        res = self.client.get(API + 'support/', HTTP_AUTHORIZATION='Bearer nope')
        self.assertEqual(res.status_code, 200)
        self.assertIsNone(res.json()['centre'])


# --- FAQ ------------------------------------------------------------------------

class FaqTests(SupportBase):
    def setUp(self):
        super().setUp()
        self.en_app = FaqEntry.objects.create(
            category='app', question='How do I download?', answer='Tap the arrow.', order=1)
        self.en_account = FaqEntry.objects.create(
            category='account', question='How do I sign in?', answer='Use the code we send.', order=2)
        self.en_account_first = FaqEntry.objects.create(
            category='account', question='Is it free?', answer='Yes.', order=1)
        FaqEntry.objects.create(category='app', question='Hidden', answer='x', is_published=False)
        self.fr = FaqEntry.objects.create(
            category='account', question='Comment me connecter ?', answer='Avec le code.', language='fr')

    def test_english_ordered_by_category_then_order(self):
        data = self.client.get(API + 'support/faq/', HTTP_ACCEPT_LANGUAGE='en').json()
        self.assertEqual(data['language'], 'en')
        self.assertFalse(data['fallback'])
        self.assertEqual([r['id'] for r in data['results']],
                         [self.en_account_first.id, self.en_account.id, self.en_app.id])
        self.assertEqual(set(data['results'][0]), {'id', 'category', 'question', 'answer'})

    def test_requested_language(self):
        data = self.client.get(API + 'support/faq/', HTTP_ACCEPT_LANGUAGE='fr-FR,fr;q=0.9').json()
        self.assertEqual(data['language'], 'fr')
        self.assertFalse(data['fallback'])
        self.assertEqual([r['id'] for r in data['results']], [self.fr.id])

    def test_falls_back_to_english(self):
        data = self.client.get(API + 'support/faq/', HTTP_ACCEPT_LANGUAGE='de').json()
        self.assertEqual(data['language'], 'en')
        self.assertTrue(data['fallback'])
        self.assertEqual(len(data['results']), 3)

    def test_unpublished_language_falls_back(self):
        self.fr.is_published = False
        self.fr.save()
        data = self.client.get(API + 'support/faq/', HTTP_ACCEPT_LANGUAGE='fr').json()
        self.assertTrue(data['fallback'])

    def test_search_and_category(self):
        data = self.client.get(API + 'support/faq/?q=  code ', HTTP_ACCEPT_LANGUAGE='en').json()
        self.assertEqual([r['id'] for r in data['results']], [self.en_account.id])
        data = self.client.get(API + 'support/faq/?category=app', HTTP_ACCEPT_LANGUAGE='en').json()
        self.assertEqual([r['id'] for r in data['results']], [self.en_app.id])
        data = self.client.get(API + 'support/faq/?q=' + 'z' * 300, HTTP_ACCEPT_LANGUAGE='en')
        self.assertEqual(data.status_code, 200)
        self.assertEqual(data.json()['results'], [])

    def test_helpful_counts(self):
        url = API + f'support/faq/{self.en_app.id}/helpful/'
        self.assertEqual(self.client.post(url, {'helpful': True}, format='json').status_code, 204)
        self.assertEqual(self.client.post(url, {'helpful': False}, format='json').status_code, 204)
        self.assertEqual(self.client.post(url, {'helpful': True}, format='json').status_code, 204)
        self.en_app.refresh_from_db()
        self.assertEqual((self.en_app.helpful_yes, self.en_app.helpful_no), (2, 1))

    def test_helpful_rejects_non_bool_and_unpublished(self):
        url = API + f'support/faq/{self.en_app.id}/helpful/'
        res = self.client.post(url, {'helpful': 'yes'}, format='json')
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.json()['code'], 'invalid_value')
        hidden = FaqEntry.objects.get(question='Hidden')
        self.assertEqual(self.client.post(API + f'support/faq/{hidden.id}/helpful/',
                                          {'helpful': True}, format='json').status_code, 404)
        self.assertEqual(self.client.post(API + 'support/faq/99999/helpful/',
                                          {'helpful': True}, format='json').status_code, 404)


# --- Report a problem -----------------------------------------------------------

class ProblemReportTests(SupportBase):
    URL = API + 'support/problems/'

    def body(self, **extra):
        data = {'category': 'broken', 'details': 'The player stops after a minute.',
                'include_context': True, 'app_version': '1.4.0', 'platform': 'android',
                'os_version': '14', 'device_model': 'Pixel 7', 'locale': 'en_GH',
                'screen': '/learn/teachings/awareness'}
        data.update(extra)
        return data

    def test_guest_can_report(self):
        res = self.client.post(self.URL, self.body(), format='json')
        self.assertEqual(res.status_code, 201)
        data = res.json()
        report = ProblemReport.objects.get()
        self.assertIsNone(report.contact)
        self.assertEqual(data['reference'], f'JCF-PR-{report.pk:06d}')
        self.assertEqual(data['status'], 'open')
        self.assertEqual(set(data), {'id', 'reference', 'status', 'created_at'})
        self.assertEqual(report.device_model, 'Pixel 7')

    def test_signed_in_report_is_linked(self):
        self.client.post(self.URL, self.body(), format='json', **self.auth())
        self.assertEqual(ProblemReport.objects.get().contact, self.ama)

    def test_context_dropped_when_not_included(self):
        self.client.post(self.URL, self.body(include_context=False), format='json')
        report = ProblemReport.objects.get()
        self.assertFalse(report.include_context)
        for field in services.CONTEXT_FIELDS:
            self.assertEqual(getattr(report, field), '', field)

    def test_context_string_flag_in_multipart(self):
        res = self.client.post(self.URL, self.body(include_context='false'), format='multipart')
        self.assertEqual(res.status_code, 201)
        self.assertEqual(ProblemReport.objects.get().app_version, '')

    def test_context_is_truncated(self):
        self.client.post(self.URL, self.body(device_model='x' * 500), format='json')
        self.assertEqual(len(ProblemReport.objects.get().device_model), 120)

    def test_validation_codes(self):
        cases = [
            (self.body(category='nope'), 'invalid_category', 'category'),
            (self.body(details='   '), 'details_required', 'details'),
            (self.body(details='x' * 1001), 'details_too_long', 'details'),
        ]
        for body, code, field in cases:
            res = self.client.post(self.URL, body, format='json')
            self.assertEqual(res.status_code, 400)
            self.assertEqual(res.json(), {'code': code, 'field': field})
        self.assertEqual(self.client.post(self.URL, self.body(details='x' * 1000),
                                          format='json').status_code, 201)

    def test_screenshot_is_reencoded_resized_and_private(self):
        from PIL import Image

        upload = SimpleUploadedFile('s.png', image_bytes((3200, 1000), 'PNG'), 'image/png')
        res = self.client.post(self.URL, {**self.body(), 'screenshot': upload}, format='multipart')
        self.assertEqual(res.status_code, 201)
        report = ProblemReport.objects.get()
        self.assertTrue(report.screenshot.name.startswith('problem-screenshots/'))
        self.assertTrue(report.screenshot.name.endswith('.jpg'))
        with report.screenshot.storage.open(report.screenshot.name, 'rb') as handle:
            image = Image.open(handle)
            self.assertEqual(image.format, 'JPEG')
            self.assertLessEqual(max(image.size), 1600)
            self.assertFalse(image.getexif())

    def test_screenshot_metadata_stripped(self):
        from PIL import Image

        upload = SimpleUploadedFile('s.jpg', image_bytes(exif=True), 'image/jpeg')
        self.client.post(self.URL, {**self.body(), 'screenshot': upload}, format='multipart')
        report = ProblemReport.objects.get()
        with report.screenshot.storage.open(report.screenshot.name, 'rb') as handle:
            self.assertFalse(Image.open(handle).getexif())

    def test_bad_screenshot_refused(self):
        upload = SimpleUploadedFile('s.jpg', b'not an image', 'image/jpeg')
        res = self.client.post(self.URL, {**self.body(), 'screenshot': upload}, format='multipart')
        self.assertEqual(res.json(), {'code': 'invalid_screenshot', 'field': 'screenshot'})
        self.assertFalse(ProblemReport.objects.exists())

    def test_huge_screenshot_refused(self):
        with patch.object(services, 'SCREENSHOT_MAX_BYTES', 10):
            upload = SimpleUploadedFile('s.jpg', image_bytes(), 'image/jpeg')
            res = self.client.post(self.URL, {**self.body(), 'screenshot': upload}, format='multipart')
        self.assertEqual(res.json()['code'], 'invalid_screenshot')

    @override_settings(PROFILE_PHOTOS_LOCAL=False, PROFILE_PHOTO_BUCKET='')
    def test_screenshots_off_without_private_storage(self):
        upload = SimpleUploadedFile('s.jpg', image_bytes(), 'image/jpeg')
        res = self.client.post(self.URL, {**self.body(), 'screenshot': upload}, format='multipart')
        self.assertEqual(res.json(), {'code': 'screenshots_off', 'field': 'screenshot'})
        # Without a screenshot a report still goes through.
        self.assertEqual(self.client.post(self.URL, self.body(), format='json').status_code, 201)

    def test_my_reports_need_sign_in_and_show_only_mine(self):
        self.assertEqual(self.client.get(self.URL).status_code, 401)
        mine = services.create_problem_report(self.ama, self.body())
        services.create_problem_report(self.kofi, self.body())
        services.create_problem_report(None, self.body())
        services.reply_to_report(mine, 'Fixed in 1.4.1.', 'resolved', self.staff)
        data = self.client.get(self.URL, **self.auth()).json()
        self.assertEqual(len(data['results']), 1)
        row = data['results'][0]
        self.assertEqual(row['reference'], mine.reference)
        self.assertEqual(row['reply'], 'Fixed in 1.4.1.')
        self.assertEqual(row['status'], 'resolved')
        self.assertIsNotNone(row['replied_at'])
        self.assertEqual(set(row), {'id', 'reference', 'category', 'details', 'status',
                                    'created_at', 'reply', 'replied_at'})

    def test_my_reports_capped_newest_first(self):
        for _ in range(32):
            services.create_problem_report(self.ama, self.body())
        rows = self.client.get(self.URL, **self.auth()).json()['results']
        self.assertEqual(len(rows), 30)
        self.assertGreater(rows[0]['id'], rows[-1]['id'])


# --- Data & privacy -------------------------------------------------------------

class PrivacyTests(SupportBase):
    def test_needs_sign_in(self):
        for method, path in (('get', 'privacy/'), ('post', 'privacy/data-export/'),
                             ('post', 'privacy/account-deletion/'),
                             ('post', 'privacy/account-deletion/cancel/')):
            self.assertEqual(getattr(self.client, method)(API + path).status_code, 401, path)

    def test_empty_state(self):
        data = self.client.get(API + 'privacy/', **self.auth()).json()
        self.assertEqual(data, {'data_export': None, 'account_deletion': None})

    def test_data_export_is_idempotent(self):
        res = self.client.post(API + 'privacy/data-export/', **self.auth())
        self.assertEqual(res.status_code, 201)
        first = res.json()
        self.assertEqual(first['status'], 'pending')
        self.assertIsNone(first['completed_at'])
        row = DataExportRequest.objects.get()
        self.assertEqual(first['due_by'], (row.created_at + timedelta(days=30)).isoformat())
        again = self.client.post(API + 'privacy/data-export/', **self.auth())
        self.assertEqual(again.status_code, 200)
        self.assertEqual(again.json()['id'], first['id'])
        self.assertEqual(DataExportRequest.objects.count(), 1)
        # Once completed, a new one can be asked for.
        services.set_export_status(row, 'completed', self.staff)
        self.assertEqual(self.client.post(API + 'privacy/data-export/', **self.auth()).status_code, 201)

    def test_deletion_needs_confirm(self):
        for body in ({}, {'confirm': False}, {'confirm': 'true'}):
            res = self.client.post(API + 'privacy/account-deletion/', body, format='json', **self.auth())
            self.assertEqual(res.status_code, 400)
            self.assertEqual(res.json()['code'], 'confirm_required')
        self.assertFalse(AccountDeletionRequest.objects.exists())

    def test_deletion_is_idempotent_and_keeps_reason(self):
        res = self.client.post(API + 'privacy/account-deletion/',
                               {'confirm': True, 'reason': 'Moving away. ' + 'x' * 600},
                               format='json', **self.auth())
        self.assertEqual(res.status_code, 201)
        row = AccountDeletionRequest.objects.get()
        self.assertEqual(len(row.reason), 500)
        again = self.client.post(API + 'privacy/account-deletion/', {'confirm': True},
                                 format='json', **self.auth())
        self.assertEqual(again.status_code, 200)
        self.assertEqual(again.json()['id'], row.id)
        data = self.client.get(API + 'privacy/', **self.auth()).json()
        self.assertEqual(data['account_deletion']['id'], row.id)

    def test_cancel_rules(self):
        res = self.client.post(API + 'privacy/account-deletion/cancel/', **self.auth())
        self.assertEqual(res.status_code, 404)
        self.assertEqual(res.json()['code'], 'not_found')

        self.client.post(API + 'privacy/account-deletion/', {'confirm': True}, format='json', **self.auth())
        res = self.client.post(API + 'privacy/account-deletion/cancel/', **self.auth())
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()['status'], 'cancelled')
        # A cancelled request is not shown as the current one.
        self.assertIsNone(self.client.get(API + 'privacy/', **self.auth()).json()['account_deletion'])
        self.assertEqual(self.client.post(API + 'privacy/account-deletion/cancel/',
                                          **self.auth()).status_code, 404)

        self.client.post(API + 'privacy/account-deletion/', {'confirm': True}, format='json', **self.auth())
        row = AccountDeletionRequest.objects.exclude(status='cancelled').get()
        services.set_deletion_status(row, 'in_progress', self.staff)
        res = self.client.post(API + 'privacy/account-deletion/cancel/', **self.auth())
        self.assertEqual(res.status_code, 409)
        self.assertEqual(res.json()['code'], 'not_cancellable')

    def test_cancel_after_completion_refused(self):
        row = AccountDeletionRequest.objects.create(
            contact=self.ama, status='completed', completed_at=timezone.now())
        res = self.client.post(API + 'privacy/account-deletion/cancel/', **self.auth())
        self.assertEqual(res.status_code, 409)
        row.refresh_from_db()
        self.assertEqual(row.status, 'completed')


# --- Office side ----------------------------------------------------------------

class DashboardTests(SupportBase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.staff)

    def test_pages_need_login(self):
        self.client.logout()
        for path in ('/support/problems/', '/support/requests/', '/support/faq/',
                     '/support/settings/'):
            self.assertEqual(self.client.get(path).status_code, 302, path)

    def test_pages_render(self):
        report = services.create_problem_report(None, {'category': 'other', 'details': 'Hi'})
        export, _ = services.request_data_export(self.ama)
        deletion, _ = services.request_account_deletion(self.ama)
        for path in ('/support/problems/', f'/support/problems/{report.pk}/',
                     '/support/requests/', '/support/requests/?tab=deletions&status=all',
                     f'/support/requests/exports/{export.pk}/',
                     f'/support/requests/deletions/{deletion.pk}/',
                     '/support/faq/', '/support/faq/add/', '/support/settings/'):
            self.assertEqual(self.client.get(path).status_code, 200, path)

    def test_reply_sends_problem_report_reply(self):
        report = services.create_problem_report(self.ama, {'category': 'payment', 'details': 'Charged twice'})
        res = self.client.post(f'/support/problems/{report.pk}/',
                               {'reply': 'We refunded the second charge.', 'status': 'resolved'})
        self.assertEqual(res.status_code, 302)
        report.refresh_from_db()
        self.assertEqual(report.status, 'resolved')
        self.assertEqual(report.replied_by, self.staff)
        self.assertIsNotNone(report.replied_at)
        note = Notification.objects.get(contact=self.ama)
        self.assertEqual(note.data, {'type': 'problem_report_reply', 'report_id': report.pk,
                                     'route': '/settings/help/reports'})
        # Saving the same reply again does not notify twice.
        self.client.post(f'/support/problems/{report.pk}/',
                         {'reply': 'We refunded the second charge.', 'status': 'closed'})
        self.assertEqual(Notification.objects.filter(contact=self.ama).count(), 1)

    def test_guest_reply_notifies_no_one(self):
        report = services.create_problem_report(None, {'category': 'other', 'details': 'Hi'})
        self.client.post(f'/support/problems/{report.pk}/', {'reply': 'Thanks', 'status': 'closed'})
        self.assertFalse(Notification.objects.exists())

    def test_screenshot_view_is_staff_only_and_not_cached(self):
        upload = SimpleUploadedFile('s.jpg', image_bytes(), 'image/jpeg')
        report = services.create_problem_report(
            None, {'category': 'broken', 'details': 'See picture'}, upload)
        res = self.client.get(f'/support/problems/{report.pk}/screenshot/')
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res['Cache-Control'], 'private, no-store')
        self.client.logout()
        self.assertEqual(self.client.get(f'/support/problems/{report.pk}/screenshot/').status_code, 302)

    def test_completing_export_sends_data_export_ready(self):
        row, _ = services.request_data_export(self.ama)
        self.client.post(f'/support/requests/exports/{row.pk}/', {'action': 'completed'})
        row.refresh_from_db()
        self.assertEqual(row.status, 'completed')
        self.assertIsNotNone(row.completed_at)
        self.assertEqual(row.handled_by, self.staff)
        note = Notification.objects.get(contact=self.ama)
        self.assertEqual(note.data, {'type': 'data_export_ready', 'route': '/settings/privacy'})

    def test_decline_needs_a_note_and_notifies(self):
        row, _ = services.request_account_deletion(self.ama)
        self.client.post(f'/support/requests/deletions/{row.pk}/', {'action': 'declined'})
        row.refresh_from_db()
        self.assertEqual(row.status, 'pending')
        self.client.post(f'/support/requests/deletions/{row.pk}/',
                         {'action': 'declined', 'note': 'Please settle your open order first.'})
        row.refresh_from_db()
        self.assertEqual(row.status, 'declined')
        note = Notification.objects.get(contact=self.ama)
        self.assertEqual(note.data['type'], 'account_deletion_update')
        self.assertEqual(note.body, 'Please settle your open order first.')

    def test_in_progress_notifies(self):
        row, _ = services.request_account_deletion(self.ama)
        self.client.post(f'/support/requests/deletions/{row.pk}/', {'action': 'in_progress'})
        row.refresh_from_db()
        self.assertEqual(row.status, 'in_progress')
        self.assertEqual(Notification.objects.get(contact=self.ama).data['route'], '/settings/privacy')

    def test_completing_deletion_removes_tokens_and_keeps_contact(self):
        MobileToken.issue(self.ama)
        MobileToken.issue(self.kofi)
        DeviceToken.objects.create(contact=self.ama, token='fcm-ama', platform='android')
        DeviceToken.objects.create(contact=self.kofi, token='fcm-kofi', platform='ios')
        profile = MemberProfile.objects.create(contact=self.ama)
        profile.photo.save('p.jpg', SimpleUploadedFile('p.jpg', image_bytes()), save=True)
        row, _ = services.request_account_deletion(self.ama)

        self.client.post(f'/support/requests/deletions/{row.pk}/', {'action': 'completed'})
        row.refresh_from_db()
        self.assertEqual(row.status, 'completed')
        self.assertIsNotNone(row.completed_at)
        self.assertFalse(MobileToken.objects.filter(contact=self.ama).exists())
        self.assertFalse(DeviceToken.objects.filter(contact=self.ama).exists())
        self.assertTrue(MobileToken.objects.filter(contact=self.kofi).exists())
        self.assertTrue(DeviceToken.objects.filter(contact=self.kofi).exists())
        profile.refresh_from_db()
        self.assertFalse(profile.photo)
        self.assertTrue(Contact.objects.filter(pk=self.ama.pk).exists())

    def test_closed_request_cannot_change(self):
        row, _ = services.request_data_export(self.ama)
        services.set_export_status(row, 'declined', self.staff, 'Duplicate')
        self.client.post(f'/support/requests/exports/{row.pk}/', {'action': 'completed'})
        row.refresh_from_db()
        self.assertEqual(row.status, 'declined')

    def test_overdue(self):
        row, _ = services.request_data_export(self.ama)
        DataExportRequest.objects.filter(pk=row.pk).update(
            created_at=timezone.now() - timedelta(days=31))
        row.refresh_from_db()
        self.assertTrue(row.is_overdue)
        self.assertContains(self.client.get('/support/requests/'), 'Overdue')

    def test_faq_crud(self):
        res = self.client.post('/support/faq/add/', {
            'language': 'FR', 'category': 'app', 'question': 'Q?', 'answer': 'A.',
            'order': 1, 'is_published': 'on'})
        self.assertEqual(res.status_code, 302)
        entry = FaqEntry.objects.get()
        self.assertEqual(entry.language, 'fr')
        self.client.post(f'/support/faq/{entry.pk}/edit/', {
            'language': 'fr', 'category': 'app', 'question': 'Q2?', 'answer': 'A.', 'order': 1})
        entry.refresh_from_db()
        self.assertEqual(entry.question, 'Q2?')
        self.assertFalse(entry.is_published)
        self.client.post(f'/support/faq/{entry.pk}/delete/')
        self.assertFalse(FaqEntry.objects.exists())

    def test_settings_form(self):
        res = self.client.post('/support/settings/', {
            'whatsapp': '+233201111111', 'email': 'help@jcf.org', 'phone': '',
            'office_days': '5,1,2', 'office_opens': '08:30', 'office_closes': '16:00',
            'website': 'https://jcf.org', 'story_url': '',
            'social_text': 'YouTube | https://youtube.com/jcf\n'})
        self.assertEqual(res.status_code, 302)
        cfg = SupportSettings.load()
        self.assertEqual(cfg.office_days, '1,2,5')
        self.assertEqual(cfg.social, [{'name': 'YouTube', 'url': 'https://youtube.com/jcf'}])
        self.assertEqual(SupportSettings.objects.count(), 1)


# --- Notifications contract -----------------------------------------------------

class NotificationTypeTests(TestCase):
    def test_routes(self):
        self.assertEqual(notify.notification_data('data_export_ready')['route'], '/settings/privacy')
        self.assertEqual(notify.notification_data('account_deletion_update')['route'], '/settings/privacy')
        self.assertEqual(notify.notification_data('problem_report_reply', report_id=3)['route'],
                         '/settings/help/reports')
        with self.assertRaises(ValueError):
            notify.notification_data('problem_report_reply')

    def test_data_rights_answers_are_always_sent(self):
        self.assertIn('data_export_ready', notify.ALWAYS_SENT)
        self.assertIn('account_deletion_update', notify.ALWAYS_SENT)
        self.assertNotIn('problem_report_reply', notify.ALWAYS_SENT)


# --- What others see (D-329) ----------------------------------------------------

class WhatOthersSeeTests(SupportBase):
    def test_profile_returns_and_patches_preferences(self):
        data = self.client.get(API + 'profile/', **self.auth()).json()
        self.assertTrue(data['show_name_in_groups'])
        self.assertFalse(data['show_name_on_testimonies'])
        res = self.client.patch(API + 'profile/preferences/',
                                {'show_name_in_groups': False, 'show_name_on_testimonies': True},
                                format='json', **self.auth())
        self.assertEqual(res.status_code, 200)
        self.assertFalse(res.json()['show_name_in_groups'])
        self.assertTrue(res.json()['show_name_on_testimonies'])
        self.assertTrue(res.json()['leader_may_contact'])

    def test_preferences_validation(self):
        res = self.client.patch(API + 'profile/preferences/', {}, format='json', **self.auth())
        self.assertEqual(res.json()['code'], 'invalid_value')
        res = self.client.patch(API + 'profile/preferences/',
                                {'show_name_in_groups': 'no', 'leader_may_contact': False},
                                format='json', **self.auth())
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.json(), {'code': 'invalid_value', 'field': 'show_name_in_groups'})
        profile = MemberProfile.objects.filter(contact=self.ama).first()
        self.assertTrue(profile is None or profile.leader_may_contact)
        res = self.client.patch(API + 'profile/preferences/', {'leader_may_contact': False},
                                format='json', **self.auth())
        self.assertFalse(res.json()['leader_may_contact'])

    def test_group_members_hide_names(self):
        group = Group.objects.create(name='Study Circle', centre=self.accra)
        yaa = Contact.objects.create(full_name='Yaa Asantewaa', phone='+233200019003',
                                     is_active=True, is_member=True)
        for contact in (self.ama, self.kofi, yaa):
            GroupMembership.objects.create(group=group, contact=contact,
                                           status=GroupMembership.Status.APPROVED)
        MemberProfile.objects.create(contact=self.kofi, show_name_in_groups=False)
        MemberProfile.objects.create(contact=yaa, show_name_in_groups=True)
        rows = self.client.get(API + f'groups/{group.id}/members/', **self.auth()).json()['results']
        by_name = {r['first_name']: r for r in rows}
        self.assertFalse(by_name['Ama']['hidden'])  # no profile: shown
        self.assertFalse(by_name['Yaa']['hidden'])
        self.assertTrue(by_name['']['hidden'])
        self.assertNotIn('Kofi', str(rows))
