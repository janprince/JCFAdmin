"""Guidance requests (design 12): asking, the thread, read state, withdraw,
close and follow-ups, privacy (only the member and the guidance team) and
the reply notification that never carries the reply."""
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from rest_framework.test import APITestCase

from engagement.models import Notification
from guidance import services
from guidance.models import GuidanceCategory, GuidanceRequest
from members.models import Contact

from .models import MobileToken


def api(path):
    return f'/api/mobile/v1/{path}'


class GuidanceBase(APITestCase):
    def setUp(self):
        self.kofi = Contact.objects.create(
            full_name='Kofi Mensah', phone='+233200002001', email='kofi-g@example.com',
            is_member=True)
        self.esi = Contact.objects.create(
            full_name='Esi Owusu', phone='+233200002002', email='esi-g@example.com',
            is_member=True)
        self.category = GuidanceCategory.objects.get_or_create(
            name='Daily life & work', defaults={'description': 'Work, money, decisions'})[0]
        self.team = get_user_model().objects.create_user(username='team-g', email='team@example.com', password='x')
        self.team.user_permissions.add(
            Permission.objects.get(codename='view_guidancerequest'),
            Permission.objects.get(codename='change_guidancerequest'))
        self.other_staff = get_user_model().objects.create_user(
            username='desk-g', email='desk@example.com', password='x')

    def auth(self, contact):
        token = MobileToken.issue(contact)
        return {'HTTP_AUTHORIZATION': f'Bearer {token.access_token}'}

    def ask(self, contact=None, **extra):
        payload = {'kind': 'guidance', 'category_id': self.category.id,
                   'title': 'Keeping steady at work',
                   'body': 'Dear Master, I lose my calm at work.', **extra}
        return self.client.post(api('guidance/'), payload, format='json',
                                **self.auth(contact or self.kofi))


class AskTests(GuidanceBase):
    def test_guests_are_refused(self):
        self.assertEqual(self.client.get(api('guidance/')).status_code, 401)
        self.assertEqual(self.client.post(api('guidance/'), {}).status_code, 401)

    def test_options_carry_categories_and_reply_time(self):
        res = self.client.get(api('guidance/options/'), **self.auth(self.kofi))
        self.assertIn('Daily life & work', [c['name'] for c in res.data['categories']])
        self.assertEqual(res.data['reply_days'], 14)
        self.assertEqual(res.data['body_max_length'], 3000)
        self.assertFalse(res.data['attachments']['enabled'])

    def test_asking_gives_a_reference(self):
        res = self.ask()
        self.assertEqual(res.status_code, 201, res.data)
        self.assertRegex(res.data['reference'], r'^G-\d{4}-\d{4}$')
        self.assertEqual(res.data['status'], 'sent')
        self.assertEqual(res.data['messages'][0]['author'], 'member')
        self.assertTrue(res.data['can_withdraw'])

    def test_validation(self):
        self.assertEqual(self.ask(title='').data['code'], 'title_required')
        self.assertEqual(self.ask(body='x' * 3001).data['code'], 'body_too_long')
        self.assertEqual(self.ask(kind='other').data['code'], 'bad_kind')


class PrivacyTests(GuidanceBase):
    def test_another_members_thread_does_not_exist_for_them(self):
        rid = self.ask().data['id']
        for method, path in [('get', f'guidance/{rid}/'), ('post', f'guidance/{rid}/read/'),
                             ('post', f'guidance/{rid}/messages/'),
                             ('post', f'guidance/{rid}/withdraw/'),
                             ('post', f'guidance/{rid}/close/')]:
            res = getattr(self.client, method)(api(path), {'body': 'hi'}, format='json',
                                               **self.auth(self.esi))
            self.assertEqual(res.status_code, 404, path)
        self.assertEqual(
            self.client.get(api('guidance/'), **self.auth(self.esi)).data['results'], [])

    def test_follow_up_cannot_link_someone_elses_request(self):
        rid = self.ask().data['id']
        res = self.ask(self.esi, follow_up_of=rid)
        self.assertIsNone(res.data['follow_up_of'])

    def test_staff_without_the_permission_cannot_read(self):
        rid = self.ask().data['id']
        self.client.force_login(self.other_staff)
        self.assertEqual(self.client.get(f'/guidance/{rid}/').status_code, 403)
        self.assertEqual(self.client.get('/guidance/').status_code, 403)

    def test_reply_names_the_master_not_the_staff_user(self):
        rid = self.ask().data['id']
        services.staff_reply(GuidanceRequest.objects.get(pk=rid), self.team, 'Breathe.')
        detail = self.client.get(api(f'guidance/{rid}/'), **self.auth(self.kofi)).data
        self.assertEqual(detail['messages'][-1]['author'], 'master')
        self.assertNotIn('team@example.com', str(detail))


class ThreadTests(GuidanceBase):
    def test_reply_read_state_and_notification(self):
        rid = self.ask().data['id']
        self.client.force_login(self.team)
        with self.captureOnCommitCallbacks(execute=True):
            res = self.client.post(f'/guidance/{rid}/reply/', {'body': 'Rest on three breaths.'})
        self.assertEqual(res.status_code, 302)
        self.client.logout()
        note = Notification.objects.get(contact=self.kofi)
        self.assertEqual(note.title, 'A reply has arrived')
        self.assertNotIn('three breaths', note.body)
        self.assertEqual(note.data['route'], f'/guidance/{rid}')
        rows = self.client.get(api('guidance/'), {'status': 'answered'},
                               **self.auth(self.kofi)).data
        self.assertEqual(rows['results'][0]['unread_replies'], 1)
        self.client.post(api(f'guidance/{rid}/read/'), **self.auth(self.kofi))
        detail = self.client.get(api(f'guidance/{rid}/'), **self.auth(self.kofi)).data
        self.assertEqual(detail['unread_replies'], 0)
        self.assertTrue(detail['messages'][-1]['read'])
        self.assertTrue(detail['can_close'])

    def test_add_withdraw_close_and_follow_up(self):
        rid = self.ask().data['id']
        res = self.client.post(api(f'guidance/{rid}/messages/'), {'body': 'One more thing.'},
                               format='json', **self.auth(self.kofi))
        self.assertEqual(len(res.data['messages']), 2)
        res = self.client.post(api(f'guidance/{rid}/withdraw/'), **self.auth(self.kofi))
        self.assertEqual(res.data['status'], 'withdrawn')
        res = self.client.post(api(f'guidance/{rid}/messages/'), {'body': 'Again.'},
                               format='json', **self.auth(self.kofi))
        self.assertEqual(res.status_code, 409)

        rid2 = self.ask().data['id']
        services.staff_reply(GuidanceRequest.objects.get(pk=rid2), self.team, 'Return.')
        res = self.client.post(api(f'guidance/{rid2}/withdraw/'), **self.auth(self.kofi))
        self.assertEqual(res.status_code, 409)
        res = self.client.post(api(f'guidance/{rid2}/close/'), {'helpful': True},
                               format='json', **self.auth(self.kofi))
        self.assertEqual(res.data['status'], 'closed')
        self.assertTrue(res.data['helpful'])
        self.assertEqual(res.data['closed_by'], 'member')
        follow = self.ask(follow_up_of=rid2, title='Two weeks on').data
        self.assertEqual(follow['follow_up_of']['id'], rid2)
        parent = self.client.get(api(f'guidance/{rid2}/'), **self.auth(self.kofi)).data
        self.assertEqual(parent['follow_ups'][0]['id'], follow['id'])

    def test_list_filters_and_counts(self):
        self.ask()
        res = self.client.get(api('guidance/'), {'status': 'open'}, **self.auth(self.kofi))
        self.assertEqual(res.data['counts'], {'open': 1, 'answered': 0, 'closed': 0})
        self.assertEqual(len(res.data['results']), 1)
