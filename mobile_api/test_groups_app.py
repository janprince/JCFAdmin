"""Groups in the app (design 15): directory, detail, join / withdraw /
leave, place-open follows, members' privacy and leaders' decisions."""
from datetime import datetime, time, timezone as dt_timezone
from unittest import mock

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.exceptions import PermissionDenied
from rest_framework.test import APITestCase

from centres.models import Centre
from engagement.models import Notification
from groups import services
from groups.models import Group, GroupMembership, GroupNote, GroupWatch
from members.models import Contact

from .groups_api import next_meeting
from .models import MobileToken


def api(path):
    return f'/api/mobile/v1/{path}'


class GroupsBase(APITestCase):
    def setUp(self):
        self.centre = Centre.objects.create(name='Accra Centre', timezone_name='Africa/Accra')
        self.ama = Contact.objects.create(
            full_name='Ama Owusu', phone='+233200009001', email='ama-g@example.com',
            is_active=True, is_member=True, centre=self.centre)
        self.kofi = Contact.objects.create(
            full_name='Kofi Mensah', phone='+233200009002', email='kofi-g@example.com',
            is_active=True, is_student=True, is_member=True)
        self.guest_like = Contact.objects.create(
            full_name='No Flags', phone='+233200009003', is_active=True)
        self.group = Group.objects.create(
            name='Awareness Study Circle', kind=Group.Kind.STUDY, centre=self.centre,
            capacity=20, meeting_weekday=3, meeting_start=time(17, 30),
            meeting_end=time(18, 30), leader_name='Sister Ama Owusu',
            whatsapp_link='https://chat.whatsapp.com/abc')
        self.staff = get_user_model().objects.create_user(
            username='lead', email='lead@example.com', password='x')

    def auth(self, contact):
        token = MobileToken.issue(contact)
        return {'HTTP_AUTHORIZATION': f'Bearer {token.access_token}'}

    def join(self, contact, group=None, message=''):
        group = group or self.group
        return self.client.post(api(f'groups/{group.id}/join/'), {'message': message},
                                format='json', **self.auth(contact))


class AccessTests(GroupsBase):
    def test_guests_are_refused(self):
        self.assertEqual(self.client.get(api('groups/')).status_code, 401)
        self.assertEqual(self.client.get(api(f'groups/{self.group.id}/')).status_code, 401)

    def test_members_and_students_may_use_groups(self):
        # D-49: tiers.is_signed_in — member or student.
        for contact in (self.ama, self.kofi):
            self.assertEqual(self.client.get(api('groups/'), **self.auth(contact)).status_code, 200)

    def test_contact_without_member_or_student_flag_is_refused(self):
        res = self.client.get(api('groups/'), **self.auth(self.guest_like))
        self.assertEqual(res.status_code, 403)


class DirectoryTests(GroupsBase):
    def test_list_carries_meeting_facts_and_my_status(self):
        Group.objects.create(name='Hidden', is_active=False)
        res = self.client.get(api('groups/'), **self.auth(self.ama))
        row = res.data['results'][0]
        self.assertEqual([r['name'] for r in res.data['results']], ['Awareness Study Circle'])
        self.assertEqual(row['kind'], 'study')
        self.assertEqual(row['meeting_weekday'], 3)
        self.assertEqual(row['meeting_start'], '17:30')
        self.assertEqual(row['places_left'], 20)
        self.assertIsNone(row['my_status'])
        self.assertIsNotNone(row['next_meeting'])

    def test_next_meeting_is_in_the_centre_zone(self):
        # Wednesday 2 Dec 2026, 18:00 UTC = 18:00 Accra: today's meeting has begun.
        now = datetime(2026, 12, 2, 18, 0, tzinfo=dt_timezone.utc)
        start = next_meeting(self.group, now)
        self.assertEqual(start.date().isoformat(), '2026-12-09')
        self.assertEqual(start.hour, 17)

    def test_kind_filter_and_search(self):
        Group.objects.create(name='Choir & Chants', kind=Group.Kind.MUSIC)
        res = self.client.get(api('groups/?kind=music'), **self.auth(self.ama))
        self.assertEqual([r['name'] for r in res.data['results']], ['Choir & Chants'])
        res = self.client.get(api('groups/?q=aware'), **self.auth(self.ama))
        self.assertEqual(len(res.data['results']), 1)


class JoinTests(GroupsBase):
    def test_join_with_note_is_pending_and_listed_under_requests(self):
        res = self.join(self.ama, message='I come on Sundays')
        self.assertEqual(res.status_code, 201)
        self.assertEqual(res.data['my_status'], 'pending')
        self.assertEqual(res.data['my_request']['message'], 'I come on Sundays')
        mine = self.client.get(api('groups/mine/'), **self.auth(self.ama)).data
        self.assertEqual(mine['results'], [])
        self.assertEqual(mine['requests'][0]['my_status'], 'pending')

    def test_note_is_cut_to_255(self):
        self.join(self.ama, message='x' * 400)
        self.assertEqual(len(GroupMembership.objects.get().message), 255)

    def test_withdraw_while_waiting(self):
        self.join(self.ama)
        res = self.client.delete(api(f'groups/{self.group.id}/join/'), **self.auth(self.ama))
        self.assertEqual(res.status_code, 200)
        self.assertFalse(GroupMembership.objects.exists())
        res = self.client.delete(api(f'groups/{self.group.id}/join/'), **self.auth(self.ama))
        self.assertEqual(res.data['code'], 'not_waiting')

    def test_declined_shows_the_leaders_note_and_can_ask_again(self):
        self.join(self.ama)
        services.decline_request(GroupMembership.objects.get(), self.staff,
                                 'Please finish Level 1 first.')
        detail = self.client.get(api(f'groups/{self.group.id}/'), **self.auth(self.ama)).data
        self.assertEqual(detail['my_status'], 'declined')
        self.assertEqual(detail['my_request']['decision_note'], 'Please finish Level 1 first.')
        res = self.join(self.ama, message='Done now')
        self.assertEqual(res.status_code, 201)
        m = GroupMembership.objects.get()
        self.assertEqual((m.status, m.decision_note, m.message), ('pending', '', 'Done now'))

    def test_full_group_refuses_and_offers_similar(self):
        self.group.capacity = 1
        self.group.save()
        GroupMembership.objects.create(group=self.group, contact=self.kofi,
                                       status=GroupMembership.Status.APPROVED)
        Group.objects.create(name='Saturday Scripture Study', kind=Group.Kind.STUDY)
        res = self.join(self.ama)
        self.assertEqual((res.status_code, res.data['code']), (400, 'full'))
        detail = self.client.get(api(f'groups/{self.group.id}/'), **self.auth(self.ama)).data
        self.assertTrue(detail['is_full'])
        self.assertEqual([g['name'] for g in detail['similar']], ['Saturday Scripture Study'])

    def test_unknown_group_is_404(self):
        res = self.client.get(api('groups/9999/'), **self.auth(self.ama))
        self.assertEqual(res.status_code, 404)


class BelongingTests(GroupsBase):
    def setUp(self):
        super().setUp()
        self.join(self.ama)
        services.approve_request(GroupMembership.objects.get(contact=self.ama), self.staff)

    def test_member_gets_link_note_and_member_since(self):
        services.post_note(self.group, 'Read chapter 3 before Friday.', self.staff, 'Brother Kojo')
        detail = self.client.get(api(f'groups/{self.group.id}/'), **self.auth(self.ama)).data
        self.assertEqual(detail['whatsapp_link'], 'https://chat.whatsapp.com/abc')
        self.assertEqual(detail['latest_note']['author_name'], 'Brother Kojo')
        self.assertIsNotNone(detail['member_since'])
        self.assertEqual(detail['similar'], [])

    def test_non_member_never_gets_the_link_or_notes(self):
        GroupNote.objects.create(group=self.group, body='Private')
        detail = self.client.get(api(f'groups/{self.group.id}/'), **self.auth(self.kofi)).data
        self.assertEqual(detail['whatsapp_link'], '')
        self.assertIsNone(detail['latest_note'])

    def test_members_list_is_first_names_and_centres_only(self):
        GroupMembership.objects.create(group=self.group, contact=self.kofi,
                                       status=GroupMembership.Status.APPROVED)
        res = self.client.get(api(f'groups/{self.group.id}/members/'), **self.auth(self.ama))
        self.assertEqual(res.data['results'][0], {'first_name': 'Ama', 'hidden': False,
                                                  'centre': 'Accra Centre', 'is_you': True})
        self.assertNotIn('Owusu', str(res.data))
        self.assertNotIn('phone', str(res.data))

    def test_members_list_is_hidden_from_non_members(self):
        res = self.client.get(api(f'groups/{self.group.id}/members/'), **self.auth(self.kofi))
        self.assertEqual(res.status_code, 404)

    def test_leave_removes_membership_and_tells_followers(self):
        self.group.capacity = 1
        self.group.save()
        GroupWatch.objects.create(group=self.group, contact=self.kofi)
        res = self.client.post(api(f'groups/{self.group.id}/leave/'), **self.auth(self.ama))
        self.assertEqual(res.status_code, 200)
        self.assertFalse(GroupMembership.objects.filter(contact=self.ama).exists())
        note = Notification.objects.filter(contact=self.kofi).latest('id')
        self.assertEqual(note.data['route'], f'/groups/{self.group.id}')
        self.assertFalse(GroupWatch.objects.exists())

    def test_leave_when_not_a_member(self):
        res = self.client.post(api(f'groups/{self.group.id}/leave/'), **self.auth(self.kofi))
        self.assertEqual(res.data['code'], 'not_member')


class WatchTests(GroupsBase):
    def test_follow_and_unfollow(self):
        res = self.client.post(api(f'groups/{self.group.id}/watch/'), **self.auth(self.ama))
        self.assertTrue(res.data['watching'])
        res = self.client.delete(api(f'groups/{self.group.id}/watch/'), **self.auth(self.ama))
        self.assertFalse(res.data['watching'])


class LeaderTests(GroupsBase):
    def test_only_leaders_or_permitted_staff_decide(self):
        m = GroupMembership.objects.create(group=self.group, contact=self.ama)
        with self.assertRaises(PermissionDenied):
            services.approve_request(m, self.staff, check_permission=True)
        self.group.leaders.add(self.staff)
        services.approve_request(m, self.staff, check_permission=True)
        m.refresh_from_db()
        self.assertEqual(m.status, 'approved')

    def test_permission_holder_decides_any_group(self):
        other = get_user_model().objects.create_user(username='desk', email='d@example.com', password='x')
        other.user_permissions.add(Permission.objects.get(codename='change_groupmembership'))
        other = get_user_model().objects.get(pk=other.pk)
        self.assertTrue(services.can_decide(other, self.group))

    def test_decision_notification_opens_the_group(self):
        m = GroupMembership.objects.create(group=self.group, contact=self.ama)
        with mock.patch('engagement.push.send_push'):
            services.decline_request(m, self.staff, 'Not this term')
        data = Notification.objects.filter(contact=self.ama).latest('id').data
        self.assertEqual(data, {'type': 'group', 'group_id': self.group.id,
                                'route': f'/groups/{self.group.id}'})
