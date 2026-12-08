"""Profile & membership (design 20): change requests before → after with
office approval (D-80), office-only fields (D-79), the sign-in email change
with a code to the new address (S-09), private photos (D-81, D-316),
membership numbers (D-82, D-314), the signed revocable QR (D-83), My
activity with hide rules (D-85) and the dashboard review queue."""
import io
import shutil
import tempfile
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APITestCase

from centres.models import Centre
from engagement.models import Notification
from members.models import Contact
from mobile_api.models import MobileToken

from . import services
from .models import (ActivityHide, EmailChangeCode, MemberProfile, ProfileChangeRequest)

API = '/api/mobile/v1/'
PHOTO_ROOT = tempfile.mkdtemp(prefix='jcf-private-photos-')


def jpeg_bytes(size=(40, 40)):
    from PIL import Image

    out = io.BytesIO()
    Image.new('RGB', size, (200, 120, 80)).save(out, format='JPEG')
    return out.getvalue()


def make_centre(name, **kwargs):
    defaults = dict(name=name, location='Accra', address='12 Lagos Avenue',
                    description='A quiet hall.', contact_email='c@example.com',
                    contact_phone='+233201234567')
    defaults.update(kwargs)
    return Centre.objects.create(**defaults)


@override_settings(PROFILE_PHOTOS_LOCAL=True, PROFILE_PHOTO_BUCKET='',
                   PROFILE_PHOTOS_ROOT=PHOTO_ROOT, DEBUG=False)
class ProfileBase(APITestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(PHOTO_ROOT, ignore_errors=True)

    def setUp(self):
        from django.utils.functional import empty

        from .storage import private_photo_storage

        # Re-read the settings above (the store is built lazily, once).
        private_photo_storage._wrapped = empty
        self.accra = make_centre('Accra Centre')
        self.tema = make_centre('Tema Centre')
        self.ama = Contact.objects.create(
            full_name='Ama Owusu', phone='+233200009001', email='ama-p@example.com',
            profession='Teacher', residence='Madina, Accra', religion='Christian',
            father_name='Kwame Owusu', is_active=True, is_member=True, centre=self.accra)
        self.staff = get_user_model().objects.create_user(
            username='office', email='office@example.com', password='x')

    def auth(self, contact=None):
        token = MobileToken.issue(contact or self.ama)
        return {'HTTP_AUTHORIZATION': f'Bearer {token.access_token}'}

    def send(self, changes, **extra):
        return self.client.post(API + 'profile/changes/', {'changes': changes, **extra},
                                format='json', **self.auth())


class ProfileReadTests(ProfileBase):
    def test_profile_needs_sign_in(self):
        self.assertEqual(self.client.get(API + 'profile/').status_code, 401)

    def test_profile_shows_record_without_office_only_fields(self):
        res = self.client.get(API + 'profile/', **self.auth())
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual(data['full_name'], 'Ama Owusu')
        self.assertEqual(data['centre'], {'id': self.accra.id, 'name': 'Accra Centre'})
        for field in services.OFFICE_ONLY_FIELDS:
            self.assertNotIn(field, data)
            self.assertNotIn(field, data['editable_fields'])
        self.assertTrue(data['membership_number'].startswith('JCF-M-'))
        self.assertEqual(data['on_record_since'],
                         timezone.localtime(self.ama.created_at).date().isoformat())
        self.assertIsNone(data['photo_url'])
        self.assertTrue(data['photos_enabled'])

    @override_settings(PROFILE_PHOTOS_LOCAL=False, PROFILE_PHOTO_BUCKET='')
    def test_photos_off_without_private_storage(self):
        data = self.client.get(API + 'profile/', **self.auth()).json()
        self.assertFalse(data['photos_enabled'])
        res = self.client.post(API + 'profile/changes/', {
            'changes': '{}', 'photo': SimpleUploadedFile('a.jpg', jpeg_bytes(), 'image/jpeg'),
        }, format='multipart', **self.auth())
        self.assertEqual(res.json()['code'], 'photos_unavailable')


class ChangeRequestTests(ProfileBase):
    def test_request_records_before_and_after_and_leaves_record(self):
        res = self.send({'profession': 'Head teacher', 'residence': 'East Legon, Accra'},
                        note='Promoted and moved house.')
        self.assertEqual(res.status_code, 201)
        body = res.json()
        self.assertEqual(body['status'], 'pending')
        items = {c['field']: c for c in body['changes']}
        self.assertEqual(items['profession']['before'], 'Teacher')
        self.assertEqual(items['profession']['after'], 'Head teacher')
        self.ama.refresh_from_db()
        self.assertEqual(self.ama.profession, 'Teacher')  # nothing changes yet
        data = self.client.get(API + 'profile/', **self.auth()).json()
        self.assertEqual(sorted(data['pending_fields']), ['profession', 'residence'])

    def test_office_only_fields_refused(self):
        for field in ('father_name', 'mother_name', 'religion', 'referral', 'is_member'):
            res = self.send({field: 'x'})
            self.assertEqual(res.status_code, 400)
            self.assertEqual(res.json()['code'], 'field_not_editable')
        self.assertFalse(ProfileChangeRequest.objects.exists())

    def test_unchanged_values_refused(self):
        res = self.send({'profession': 'Teacher'})
        self.assertEqual(res.json()['code'], 'nothing_changed')

    def test_field_already_waiting_refused(self):
        self.send({'profession': 'Head teacher'})
        res = self.send({'profession': 'Principal'})
        self.assertEqual(res.json()['code'], 'field_pending')

    def test_invalid_values(self):
        future = (timezone.localdate() + timedelta(days=3)).isoformat()
        for field, value in [('date_of_birth', future), ('gender', 'Other'),
                             ('phone', '12'), ('full_name', 'A'), ('centre', 999999)]:
            res = self.send({field: value})
            self.assertEqual(res.json()['code'], 'invalid_value', field)

    def test_phone_is_a_contact_detail_without_a_code(self):
        res = self.send({'phone': '0244123456'})
        self.assertEqual(res.status_code, 201)
        self.assertEqual(res.json()['changes'][0]['after'], '+233244123456')

    def test_preferred_centre_change_carries_names(self):
        res = self.send({'centre': self.tema.id})
        item = res.json()['changes'][0]
        self.assertEqual(item['before_label'], 'Accra Centre')
        self.assertEqual(item['after_label'], 'Tema Centre')

    def test_withdraw(self):
        req_id = self.send({'profession': 'Head teacher'}).json()['id']
        res = self.client.post(API + f'profile/changes/{req_id}/withdraw/', **self.auth())
        self.assertEqual(res.json()['status'], 'withdrawn')
        self.assertEqual(res.json()['changes'][0]['status'], 'withdrawn')
        again = self.client.post(API + f'profile/changes/{req_id}/withdraw/', **self.auth())
        self.assertEqual(again.status_code, 409)

    def test_cannot_touch_someone_elses_request(self):
        kofi = Contact.objects.create(full_name='Kofi', phone='+233200009002',
                                      email='kofi-p@example.com', is_member=True)
        req_id = self.send({'profession': 'Head teacher'}).json()['id']
        res = self.client.post(API + f'profile/changes/{req_id}/withdraw/', **self.auth(kofi))
        self.assertEqual(res.status_code, 404)


class ReviewTests(ProfileBase):
    def test_partial_review_applies_approved_and_explains_declined(self):
        req = services.create_request(self.ama, {'profession': 'Head teacher',
                                                 'residence': 'East Legon, Accra'})
        services.review(req, {'profession': ('approve', ''),
                              'residence': ('decline', 'Please give the full area.')}, self.staff)
        req.refresh_from_db()
        self.ama.refresh_from_db()
        self.assertEqual(self.ama.profession, 'Head teacher')
        self.assertEqual(self.ama.residence, 'Madina, Accra')
        self.assertEqual(req.status, 'partly_approved')
        self.assertEqual(req.item('residence')['reason'], 'Please give the full area.')
        types = set(Notification.objects.filter(contact=self.ama)
                    .values_list('data__type', flat=True))
        self.assertIn('profile_change_approved', types)
        self.assertIn('profile_change_declined', types)
        listed = self.client.get(API + 'profile/changes/', **self.auth()).json()['results'][0]
        declined = next(c for c in listed['changes'] if c['field'] == 'residence')
        self.assertEqual(declined['status'], 'declined')
        self.assertEqual(declined['reason'], 'Please give the full area.')

    def test_partly_reviewed_request_stays_pending(self):
        req = services.create_request(self.ama, {'profession': 'Head teacher',
                                                 'hometown': 'Akropong'})
        services.review(req, {'hometown': ('approve', '')}, self.staff)
        req.refresh_from_db()
        self.assertEqual(req.status, 'pending')
        self.assertEqual(req.pending_fields, ['profession'])

    def test_dashboard_review_requires_reason_to_decline(self):
        req = services.create_request(self.ama, {'profession': 'Head teacher'})
        self.client.force_login(self.staff)
        url = reverse('profiles:change_review', args=[req.pk])
        self.assertEqual(self.client.get(url).status_code, 200)
        self.client.post(url, {'action_profession': 'decline', 'reason_profession': ''})
        req.refresh_from_db()
        self.assertEqual(req.status, 'pending')
        self.client.post(url, {'action_profession': 'approve'})
        req.refresh_from_db()
        self.assertEqual(req.status, 'approved')

    def test_dashboard_needs_login(self):
        res = self.client.get(reverse('profiles:change_queue'))
        self.assertEqual(res.status_code, 302)


class EmailChangeTests(ProfileBase):
    def test_code_to_new_email_then_verified_change(self):
        res = self.client.post(API + 'profile/email/request-code/',
                               {'email': 'ama.new@example.com'}, format='json', **self.auth())
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()['masked_destination'], 'a•••@example.com')
        row = EmailChangeCode.objects.get(contact=self.ama)
        self.assertEqual(row.email, 'ama.new@example.com')
        # Without the confirmed code the change is refused.
        self.assertEqual(self.send({'email': 'ama.new@example.com'}).json()['code'],
                         'email_not_verified')
        _, code = EmailChangeCode.issue(self.ama, 'ama.new@example.com')
        bad = self.client.post(API + 'profile/email/confirm/',
                               {'email': 'ama.new@example.com', 'code': '000000' if code != '000000' else '111111'},
                               format='json', **self.auth())
        self.assertEqual(bad.json()['code'], 'invalid_code')
        ok = self.client.post(API + 'profile/email/confirm/',
                              {'email': 'ama.new@example.com', 'code': code},
                              format='json', **self.auth())
        token = ok.json()['email_verification']
        res = self.send({'email': 'ama.new@example.com'}, email_verification=token)
        self.assertEqual(res.status_code, 201)
        self.ama.refresh_from_db()
        self.assertEqual(self.ama.email, 'ama-p@example.com')  # still waits for the office

    def test_email_used_by_another_contact_refused(self):
        Contact.objects.create(full_name='Kofi', phone='+233200009003',
                               email='taken@example.com', is_member=True)
        res = self.client.post(API + 'profile/email/request-code/',
                               {'email': 'taken@example.com'}, format='json', **self.auth())
        self.assertEqual(res.json()['code'], 'email_in_use')

    def test_token_for_another_email_does_not_count(self):
        _, code = EmailChangeCode.issue(self.ama, 'one@example.com')
        token = services.confirm_email_code(self.ama, 'one@example.com', code)
        res = self.send({'email': 'two@example.com'}, email_verification=token)
        self.assertEqual(res.json()['code'], 'email_not_verified')


class PhotoTests(ProfileBase):
    def upload(self):
        return self.client.post(API + 'profile/changes/', {
            'changes': '{}',
            'photo': SimpleUploadedFile('me.jpg', jpeg_bytes(), 'image/jpeg'),
        }, format='multipart', **self.auth())

    def test_photo_goes_to_private_storage_and_office_check(self):
        res = self.upload()
        self.assertEqual(res.status_code, 201)
        item = res.json()['changes'][0]
        self.assertEqual(item['field'], 'photo')
        self.assertIn('/profile/photo/file/', item['photo_url'])
        req = ProfileChangeRequest.objects.get()
        self.assertTrue(req.photo.name.startswith('profile-photos/'))
        self.assertNotIn('ama', req.photo.name.lower())
        # The signed link streams it; a forged one does not.
        path = item['photo_url'].split('testserver')[-1]
        self.assertEqual(self.client.get(path).status_code, 200)
        self.assertEqual(self.client.get(API + 'profile/photo/file/forged/').status_code, 404)
        services.review(req, {'photo': ('approve', '')}, self.staff)
        profile = MemberProfile.objects.get(contact=self.ama)
        self.assertTrue(profile.photo)
        data = self.client.get(API + 'profile/', **self.auth()).json()
        self.assertIn('/profile/photo/file/', data['photo_url'])

    def test_not_an_image_refused(self):
        res = self.client.post(API + 'profile/changes/', {
            'changes': '{}', 'photo': SimpleUploadedFile('x.jpg', b'not an image', 'image/jpeg'),
        }, format='multipart', **self.auth())
        self.assertEqual(res.json()['code'], 'invalid_photo')

    def test_expired_link_refused(self):
        self.upload()
        req = ProfileChangeRequest.objects.get()
        from .storage import photo_link

        url = photo_link(None, 'request', req.pk)
        with self.settings():
            from unittest import mock

            later = timezone.now() + timedelta(minutes=30)
            with mock.patch('django.core.signing.time.time', return_value=later.timestamp()):
                self.assertEqual(self.client.get(url).status_code, 404)

    def test_remove_photo_is_immediate(self):
        self.upload()
        services.review(ProfileChangeRequest.objects.get(), {'photo': ('approve', '')}, self.staff)
        res = self.client.delete(API + 'profile/photo/', **self.auth())
        self.assertIsNone(res.json()['photo_url'])

    def test_staff_photo_view_needs_login(self):
        self.upload()
        req = ProfileChangeRequest.objects.get()
        url = reverse('profiles:request_photo', args=[req.pk])
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(url).status_code, 200)


class MembershipNumberTests(ProfileBase):
    def test_numbers_are_sequential_and_once(self):
        a = services.issue_membership_number(self.ama)
        self.assertEqual(services.issue_membership_number(self.ama), a)
        kofi = Contact.objects.create(full_name='Kofi', phone='+233200009004', is_member=True)
        b = services.issue_membership_number(kofi)
        self.assertRegex(a, r'^JCF-M-\d{5}$')
        self.assertEqual(int(b[-5:]), int(a[-5:]) + 1)

    def test_not_issued_to_a_contact_who_is_neither(self):
        esi = Contact.objects.create(full_name='Esi', phone='+233200009005')
        self.assertIsNone(services.issue_membership_number(esi))

    def test_becoming_a_member_issues_and_tells(self):
        esi = Contact.objects.create(full_name='Esi', phone='+233200009006')
        esi.is_member = True
        with self.captureOnCommitCallbacks(execute=True):
            esi.save()
        self.assertTrue(MemberProfile.objects.get(contact=esi).membership_number)
        self.assertTrue(Notification.objects.filter(
            contact=esi, data__type='membership_number_issued').exists())


class CardTests(ProfileBase):
    def test_card_has_signed_code_without_personal_details(self):
        card = self.client.get(API + 'profile/card/', **self.auth()).json()
        self.assertEqual(card['status'], 'active')
        self.assertNotIn('200009001', card['qr'])
        self.assertNotIn('ama-p', card['qr'])
        code = card['qr'].rstrip('/').split('/')[-1]
        profile, reason = services.verify_card_code(code)
        self.assertEqual(profile.contact, self.ama)
        self.assertIsNone(reason)

    def test_reissue_stops_old_code(self):
        old = self.client.get(API + 'profile/card/', **self.auth()).json()['qr']
        new = self.client.post(API + 'profile/card/reissue/', **self.auth()).json()['qr']
        self.assertNotEqual(old, new)
        self.assertEqual(services.verify_card_code(old.rstrip('/').split('/')[-1])[1], 'revoked')

    def test_staff_scan_page_shows_status_now(self):
        code = self.client.get(API + 'profile/card/', **self.auth()).json()['qr'].rstrip('/').split('/')[-1]
        url = reverse('profiles:card_verify', args=[code])
        self.assertEqual(self.client.get(url).status_code, 302)  # staff only
        self.client.force_login(self.staff)
        page = self.client.get(url).content.decode()
        self.assertIn('Ama Owusu', page)
        self.assertIn('Active', page)
        self.assertNotIn('ama-p@example.com', page)
        self.assertNotIn('200009001', page)
        self.ama.is_active = False
        self.ama.save()
        self.assertIn('Not active', self.client.get(url).content.decode())
        self.assertIn('Not a JCF membership card',
                      self.client.get(reverse('profiles:card_verify', args=['forged'])).content.decode())


class ActivityTests(ProfileBase):
    def setUp(self):
        super().setUp()
        from causes.models import Donation
        from practices.models import Practice, PracticeLog

        self.practice = Practice.objects.create(title='Morning meditation', category='meditation',
                                                minutes=20, audience='members')
        today = timezone.localdate()
        self.log = PracticeLog.objects.create(contact=self.ama, practice=self.practice,
                                              date=today, minutes=20, note='Calmer.')
        self.gift = Donation.objects.create(contact=self.ama, donor_name='Ama', amount=Decimal('200'),
                                            method='online', donated_at=timezone.now())

    def test_feed_merges_sources_newest_first_and_filters(self):
        res = self.client.get(API + 'profile/activity/', **self.auth()).json()
        kinds = {i['kind'] for i in res['results']}
        self.assertTrue({'practice', 'giving'} <= kinds)
        only = self.client.get(API + 'profile/activity/?kind=giving', **self.auth()).json()
        self.assertEqual({i['kind'] for i in only['results']}, {'giving'})
        gift = only['results'][0]
        self.assertEqual(gift['route'], f'/give/mine/gifts/{self.gift.pk}')
        self.assertFalse(gift['hideable'])

    def test_practice_detail_has_note_week_and_streak(self):
        res = self.client.get(API + f'profile/activity/practice/{self.log.pk}/', **self.auth()).json()
        self.assertEqual(res['note'], 'Calmer.')
        self.assertEqual(res['week_sessions'], 1)
        self.assertEqual(res['streak_days'], 1)

    def test_hide_practice_but_not_giving(self):
        res = self.client.post(API + f'profile/activity/practice/{self.log.pk}/hide/', **self.auth())
        self.assertEqual(res.status_code, 204)
        self.assertTrue(ActivityHide.objects.filter(kind='practice', object_id=self.log.pk).exists())
        feed = self.client.get(API + 'profile/activity/', **self.auth()).json()['results']
        self.assertNotIn(f'practice:{self.log.pk}', [i['id'] for i in feed])
        from practices.models import PracticeLog

        self.assertTrue(PracticeLog.objects.filter(pk=self.log.pk).exists())  # record kept
        refused = self.client.post(API + f'profile/activity/giving/{self.gift.pk}/hide/', **self.auth())
        self.assertEqual(refused.status_code, 403)
        self.client.delete(API + f'profile/activity/practice/{self.log.pk}/hide/', **self.auth())
        feed = self.client.get(API + 'profile/activity/', **self.auth()).json()['results']
        self.assertIn(f'practice:{self.log.pk}', [i['id'] for i in feed])

    def test_someone_elses_entry_is_not_found(self):
        kofi = Contact.objects.create(full_name='Kofi', phone='+233200009007', is_member=True)
        res = self.client.get(API + f'profile/activity/practice/{self.log.pk}/', **self.auth(kofi))
        self.assertEqual(res.status_code, 404)


class PreferencesTests(ProfileBase):
    def test_leader_contact_switch_changes_at_once(self):
        res = self.client.patch(API + 'profile/preferences/', {'leader_may_contact': False},
                                format='json', **self.auth())
        self.assertFalse(res.json()['leader_may_contact'])
        self.assertFalse(MemberProfile.objects.get(contact=self.ama).leader_may_contact)
