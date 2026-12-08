"""Design 13: the notification data contract (D-271) on every creator,
the inbox endpoints (read-all + undo, delete, detail), preferences
(D-86) and announcements' detail and pin expiry (D-40).

Written for sections 13–14; not run in that build (owner instruction).
"""
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone

from engagement import notify
from engagement.models import (Announcement, DeviceToken, Notification,
                               NotificationPreference)
from members.models import Contact
from mobile_api.models import MobileToken

API = '/api/mobile/v1'


def make_contact(phone='+233200000101', **flags):
    return Contact.objects.create(
        full_name=f'Test {phone}', phone=phone,
        email=f'{phone.strip("+")}@example.com', is_active=True,
        is_member=True, **flags)


class Authed(TestCase):
    def setUp(self):
        self.ama = make_contact()

    def auth(self, contact=None):
        token = MobileToken.issue(contact or self.ama)
        return {'HTTP_AUTHORIZATION': f'Bearer {token.access_token}'}


class ContractTests(TestCase):
    EXPECTED = {
        'announcement': ({'id': 4}, '/announcements/4'),
        'centre_update': ({'centre_id': 2}, '/centres/2'),
        'level_open': ({'module_id': 9}, '/practice/journey/levels/9'),
        'certificate_issued': ({'code': 'JCF-C-2026-0007'},
                               '/practice/certificates/JCF-C-2026-0007'),
        'program_registration_confirmed': (
            {'reference': 'JCF-R-AB12'}, '/programs/registrations/JCF-R-AB12'),
        'program_payment': (
            {'reference': 'JCF-R-AB12'},
            '/programs/registrations/JCF-R-AB12/receipt'),
        'program_waitlist': ({'program_slug': 'retreat-2027'},
                             '/programs/retreat-2027'),
        'consultation': ({'id': 5}, '/consultations/5'),
        'guidance': ({'id': 6}, '/guidance/6'),
        'session_question': ({'id': 7}, '/sessions/questions/7'),
        'group': ({'group_id': 3}, '/groups/3'),
        'volunteer_shift': ({'signup_id': 8}, '/volunteer/shifts/8'),
        'volunteer_hours': ({}, '/volunteer/hours'),
        'testimony': ({'id': 12}, '/testimonies/mine/12'),
        'donation_receipt': ({'donation_id': 31},
                             '/give/mine/gifts/31/receipt'),
        'monthly_gift_charged': ({'donation_id': 32}, '/give/mine/gifts/32'),
        'monthly_gift_failed': ({}, '/give/monthly/manage'),
        'order_paid': ({'reference': 'JCF-SHOP-2026-0042'}, '/shop/orders/JCF-SHOP-2026-0042'),
        'order_ready_for_pickup': ({'reference': 'JCF-SHOP-2026-0042'},
                                   '/shop/orders/JCF-SHOP-2026-0042'),
        'order_out_for_delivery': ({'reference': 'JCF-SHOP-2026-0042'},
                                   '/shop/orders/JCF-SHOP-2026-0042/track'),
        'order_delivered': ({'reference': 'JCF-SHOP-2026-0042'}, '/shop/orders/JCF-SHOP-2026-0042'),
        'order_refund': ({'reference': 'JCF-SHOP-2026-0042'}, '/shop/orders/JCF-SHOP-2026-0042'),
        'profile_change_approved': ({'request_id': 4}, '/profile/changes'),
        'profile_change_declined': ({'request_id': 4}, '/profile/changes'),
        'membership_number_issued': ({}, '/profile/card'),
        'data_export_ready': ({}, '/settings/privacy'),
        'account_deletion_update': ({}, '/settings/privacy'),
        'problem_report_reply': ({'report_id': 9}, '/settings/help/reports'),
        'message': ({}, None),
    }

    def test_every_type_builds_its_route(self):
        self.assertEqual(set(self.EXPECTED), set(notify.TYPES))
        for type_, (ids, route) in self.EXPECTED.items():
            data = notify.notification_data(type_, **ids)
            self.assertEqual(data['type'], type_)
            self.assertEqual(data.get('route'), route, type_)
            for key, value in ids.items():
                self.assertEqual(data[key], value)

    def test_unknown_type_and_missing_ids_are_refused(self):
        with self.assertRaises(ValueError):
            notify.notification_data('open_anything', route='https://evil')
        with self.assertRaises(ValueError):
            notify.notification_data('guidance')

    def test_push_payload_is_strings(self):
        self.assertEqual(notify.push_payload({'type': 'guidance', 'id': 3}),
                         {'type': 'guidance', 'id': '3'})


class CreatorTests(TestCase):
    """Every existing creator now carries `type` and (when it has a screen)
    `route`."""

    def setUp(self):
        self.ama = make_contact()

    def latest(self):
        return Notification.objects.filter(contact=self.ama).latest('id')

    def test_certificate_issued(self):
        from studies.certificates import notify_certificate_issued

        notify_certificate_issued(SimpleNamespace(
            pk=1, contact=self.ama, title='Level 1 · Breath',
            code='JCF-C-2026-0001'))
        data = self.latest().data
        self.assertEqual(data['type'], 'certificate_issued')
        self.assertEqual(data['route'], '/practice/certificates/JCF-C-2026-0001')

    def test_session_question_answered(self):
        from activities.views import _notify_answered

        _notify_answered(SimpleNamespace(
            id=11, activity_id=4, contact=self.ama,
            activity=SimpleNamespace(title='Open Q&A')))
        data = self.latest().data
        self.assertEqual(data['type'], 'session_question')
        self.assertEqual(data['route'], '/sessions/questions/11')

    def test_group_decision_opens_the_group(self):
        from groups.models import Group, GroupMembership
        from groups.services import approve_request

        group = Group.objects.create(name='Accra Prayer Circle')
        membership = GroupMembership.objects.create(group=group, contact=self.ama)
        approve_request(membership, None)
        data = self.latest().data
        self.assertEqual(data, {'type': 'group', 'group_id': group.id,
                                'route': f'/groups/{group.id}'})

    def test_registration_confirmed_and_waitlist(self):
        from programs.models import AccommodationTier, Program, Registration, TierWaitlist
        from programs.services import notify_registration_confirmed, notify_waitlist

        program = Program.objects.create(
            title='Retreat', year=2027, audience=Program.Audience.MEMBERS,
            requires_payment=True, is_published=True)
        tier = AccommodationTier.objects.create(
            program=program, name='Lodge', price_per_person=1000,
            total_rooms=5, rooms_confirmed=0)
        reg = Registration.objects.create(
            program=program, contact=self.ama, quantity=1,
            accommodation_tier=tier, amount=1000, currency='GHS')
        reg.assign_reference()
        Registration.objects.filter(pk=reg.pk).update(
            status=Registration.Status.CONFIRMED)
        self.assertTrue(notify_registration_confirmed(reg.pk))
        data = self.latest().data
        self.assertEqual(data['type'], 'program_registration_confirmed')
        self.assertEqual(data['route'],
                         f'/programs/registrations/{reg.reference}')

        TierWaitlist.objects.create(tier=tier, contact=self.ama, people=1)
        self.assertEqual(notify_waitlist(tier.id), 1)
        data = self.latest().data
        self.assertEqual(data['type'], 'program_waitlist')
        self.assertEqual(data['route'], f'/programs/{program.slug}')

    def test_announcement_broadcast_targets_members(self):
        from engagement.push import broadcast_announcement

        a = Announcement.objects.create(title='T', body='b', audience='members')
        broadcast_announcement(a)
        data = self.latest().data
        self.assertEqual(data, {'type': 'announcement', 'id': a.id,
                                'route': f'/announcements/{a.id}'})

    def test_staff_message_is_typed(self):
        notify.deliver_many([self.ama], 'Hello', 'x',
                            notify.notification_data('message'))
        self.assertEqual(self.latest().data, {'type': 'message'})


class PreferenceGateTests(TestCase):
    def setUp(self):
        self.ama = make_contact()
        DeviceToken.objects.create(contact=self.ama, token='tok-1',
                                   platform='android')

    @patch('engagement.push.send_push', return_value=1)
    def test_switched_off_topic_keeps_the_inbox_but_skips_push(self, send):
        NotificationPreference.objects.create(contact=self.ama, replies=False)
        notify.deliver(self.ama, 'Reply', 'x',
                       notify.notification_data('guidance', id=1))
        self.assertEqual(Notification.objects.filter(contact=self.ama).count(), 1)
        send.assert_not_called()

    @patch('engagement.push.send_push', return_value=1)
    def test_booking_changes_are_always_pushed(self, send):
        NotificationPreference.objects.create(
            contact=self.ama, replies=False, reminders=False)
        notify.deliver(self.ama, 'Confirmed', 'x',
                       notify.notification_data('consultation', id=1))
        send.assert_called_once()

    @patch('engagement.push.send_push', return_value=1)
    def test_defaults_without_a_row(self, send):
        notify.deliver(self.ama, 'Reply', 'x',
                       notify.notification_data('guidance', id=1))
        send.assert_called_once()


class InboxApiTests(Authed):
    def make(self, n=3, **kw):
        return [Notification.objects.create(
            contact=self.ama, title=f'N{i}', data={'type': 'message'}, **kw)
            for i in range(n)]

    def test_list_carries_data_and_filters_unread(self):
        rows = self.make(2)
        Notification.objects.filter(pk=rows[0].pk).update(read_at=timezone.now())
        res = self.client.get(f'{API}/notifications/', **self.auth()).json()
        self.assertEqual(res['results'][0]['data'], {'type': 'message'})
        res = self.client.get(f'{API}/notifications/?unread=1', **self.auth()).json()
        self.assertEqual([r['id'] for r in res['results']], [rows[1].pk])

    def test_read_all_then_undo(self):
        rows = self.make(3)
        res = self.client.post(f'{API}/notifications/read-all/', **self.auth()).json()
        self.assertEqual(res['marked'], 3)
        self.assertEqual(sorted(res['ids']), sorted(r.pk for r in rows))
        self.assertFalse(Notification.objects.filter(read_at__isnull=True).exists())
        res = self.client.post(
            f'{API}/notifications/mark-unread/', {'ids': res['ids']},
            content_type='application/json', **self.auth()).json()
        self.assertEqual(res['updated'], 3)
        self.assertEqual(Notification.objects.filter(read_at__isnull=True).count(), 3)

    def test_undo_never_touches_someone_else(self):
        other = make_contact('+233200000102')
        theirs = Notification.objects.create(contact=other, title='x',
                                             read_at=timezone.now())
        self.client.post(f'{API}/notifications/mark-unread/', {'ids': [theirs.pk]},
                         content_type='application/json', **self.auth())
        theirs.refresh_from_db()
        self.assertIsNotNone(theirs.read_at)

    def test_detail_and_delete_are_own_only(self):
        mine = self.make(1)[0]
        other = make_contact('+233200000103')
        theirs = Notification.objects.create(contact=other, title='x')
        self.assertEqual(self.client.get(
            f'{API}/notifications/{mine.pk}/', **self.auth()).status_code, 200)
        self.assertEqual(self.client.get(
            f'{API}/notifications/{theirs.pk}/', **self.auth()).status_code, 404)
        self.assertEqual(self.client.delete(
            f'{API}/notifications/{theirs.pk}/', **self.auth()).status_code, 404)
        self.assertEqual(self.client.delete(
            f'{API}/notifications/{mine.pk}/', **self.auth()).status_code, 204)
        self.assertFalse(Notification.objects.filter(pk=mine.pk).exists())

    def test_inbox_needs_sign_in(self):
        self.assertEqual(self.client.get(f'{API}/notifications/').status_code, 401)


class PreferencesApiTests(Authed):
    def test_defaults_then_patch(self):
        res = self.client.get(f'{API}/notifications/preferences/', **self.auth()).json()
        self.assertEqual(res['announcements'], True)
        self.assertEqual(res['daily_inspiration'], False)
        self.assertEqual(res['quiet_start'], '22:00')
        res = self.client.patch(
            f'{API}/notifications/preferences/',
            {'giving': True, 'quiet_end': '07:30'},
            content_type='application/json', **self.auth()).json()
        self.assertTrue(res['giving'])
        self.assertEqual(res['quiet_end'], '07:30')
        self.assertTrue(NotificationPreference.objects.get(contact=self.ama).giving)


class AnnouncementDetailAndPinTests(Authed):
    def test_detail_and_hidden_ones_are_404(self):
        public = Announcement.objects.create(title='P', body='b')
        students = Announcement.objects.create(title='S', body='b',
                                               audience='students')
        self.assertEqual(self.client.get(
            f'{API}/announcements/{public.pk}/').json()['title'], 'P')
        self.assertEqual(self.client.get(
            f'{API}/announcements/{students.pk}/', **self.auth()).status_code, 404)

    def test_expired_pin_is_not_pinned(self):
        now = timezone.now()
        live = Announcement.objects.create(
            title='Live', body='b', pinned=True,
            pinned_until=now + timedelta(days=3))
        Announcement.objects.create(
            title='Old', body='b', pinned=True,
            pinned_until=now - timedelta(days=1))
        res = self.client.get(f'{API}/announcements/?pinned=1').json()
        self.assertEqual([r['id'] for r in res['results']], [live.pk])
        self.assertIsNotNone(res['results'][0]['pinned_until'])
        rows = self.client.get(f'{API}/announcements/').json()['results']
        old = next(r for r in rows if r['title'] == 'Old')
        self.assertFalse(old['pinned'])
