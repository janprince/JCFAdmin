"""Announcements (design 4.10): centre audience (D-98), summaries,
server-side audience filters and "Mark all read"."""
from django.contrib.auth import get_user_model
from django.urls import reverse
from rest_framework.test import APITestCase

from centres.models import Centre
from engagement.models import Announcement, AnnouncementRead
from members.models import Contact

from .models import MobileToken

LIST = '/api/mobile/v1/announcements/'
READ_ALL = '/api/mobile/v1/announcements/read-all/'


def _centre(name, slug):
    return Centre.objects.create(
        name=name, slug=slug, location='Accra', address='1 Cosmic Way',
        description='A centre.', leader_name='Ama', leader_title='Director',
        contact_email=f'{slug}@jcf.org')


class AnnouncementAudienceTests(APITestCase):
    def setUp(self):
        self.accra = _centre('Accra Centre', 'accra')
        self.kumasi = _centre('Kumasi Centre', 'kumasi')
        self.member = Contact.objects.create(
            full_name='Ama Member', phone='+233200000901',
            email='ama-ann@example.com', is_active=True, is_member=True,
            centre=self.accra)
        self.student = Contact.objects.create(
            full_name='Kofi Student', phone='+233200000902',
            email='kofi-ann@example.com', is_active=True, is_member=True,
            is_student=True)
        self.everyone = Announcement.objects.create(
            title='Everyone news', body='For all.', audience='public')
        self.members = Announcement.objects.create(
            title='Members news', body='For members.', audience='members')
        self.students = Announcement.objects.create(
            title='Students news', body='For students.', audience='students')
        self.accra_news = Announcement.objects.create(
            title='Accra closed', body='Closed on the 25th.',
            audience='members', centre=self.accra)
        self.kumasi_news = Announcement.objects.create(
            title='Kumasi sitting', body='Sunday sitting.',
            audience='members', centre=self.kumasi)

    def _auth(self, contact):
        token = MobileToken.issue(contact)
        return {'HTTP_AUTHORIZATION': f'Bearer {token.access_token}'}

    def _titles(self, res):
        return {a['title'] for a in res.data['results']}

    def test_centre_announcement_reaches_only_that_centres_members(self):
        member = self._titles(self.client.get(LIST, **self._auth(self.member)))
        self.assertIn('Accra closed', member)
        self.assertNotIn('Kumasi sitting', member)

        # A student with no centre sees neither centre's news.
        student = self._titles(
            self.client.get(LIST, **self._auth(self.student)))
        self.assertNotIn('Accra closed', student)
        self.assertNotIn('Kumasi sitting', student)
        self.assertIn('Students news', student)

        guest = self._titles(self.client.get(LIST))
        self.assertEqual(guest, {'Everyone news'})

    def test_centre_name_and_summary_are_exposed(self):
        self.accra_news.summary = 'Sunday sittings resume on the 28th.'
        self.accra_news.save()
        res = self.client.get(LIST, **self._auth(self.member))
        rows = {a['title']: a for a in res.data['results']}
        self.assertEqual(rows['Accra closed']['centre_name'], 'Accra Centre')
        self.assertEqual(rows['Accra closed']['summary'],
                         'Sunday sittings resume on the 28th.')
        self.assertEqual(rows['Everyone news']['centre_name'], '')
        # No authored summary: the body stands in.
        self.assertEqual(rows['Everyone news']['summary'], 'For all.')

    def test_summary_falls_back_to_a_trimmed_body(self):
        long = Announcement(title='Long', body='word ' * 80)
        self.assertLessEqual(len(long.summary_text), 141)
        self.assertTrue(long.summary_text.endswith('…'))
        self.assertNotIn('  ', long.summary_text)

    def test_audience_filters_apply_on_the_server(self):
        auth = self._auth(self.member)

        def titles(audience):
            return self._titles(
                self.client.get(LIST, {'audience': audience}, **auth))

        self.assertEqual(titles('everyone'), {'Everyone news'})
        self.assertEqual(titles('members'), {'Members news'})
        self.assertEqual(titles('centre'), {'Accra closed'})
        # A filter never widens what the caller may see.
        self.assertEqual(titles('students'), set())
        # An unknown filter is ignored, not an error.
        res = self.client.get(LIST, {'audience': 'nonsense'}, **auth)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(len(res.data['results']), 3)

    def test_filtered_count_covers_every_page(self):
        for i in range(25):
            Announcement.objects.create(
                title=f'Bulk {i}', body='x', audience='members')
        res = self.client.get(
            LIST, {'audience': 'members'}, **self._auth(self.member))
        self.assertEqual(res.data['count'], 26)
        self.assertIsNotNone(res.data['next'])

    def test_read_all_marks_only_what_the_caller_can_see(self):
        AnnouncementRead.objects.create(
            contact=self.member, announcement=self.everyone)
        res = self.client.post(READ_ALL, **self._auth(self.member))
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data['marked'], 2)
        read = set(AnnouncementRead.objects.filter(
            contact=self.member).values_list('announcement_id', flat=True))
        self.assertEqual(
            read, {self.everyone.id, self.members.id, self.accra_news.id})

        listing = self.client.get(LIST, **self._auth(self.member))
        self.assertTrue(all(a['is_read'] for a in listing.data['results']))

        # Idempotent: a second call marks nothing new.
        again = self.client.post(READ_ALL, **self._auth(self.member))
        self.assertEqual(again.data['marked'], 0)

    def test_read_all_requires_sign_in(self):
        res = self.client.post(READ_ALL)
        self.assertEqual(res.status_code, 401)

    def test_dashboard_form_offers_centre_and_summary(self):
        staff = get_user_model().objects.create_user(
            username='staff-ann', email='staff-ann@jcf.org', password='x')
        self.client.force_login(staff)
        res = self.client.post(reverse('engagement:announcement_create'), {
            'title': 'Accra retreat', 'summary': 'Short line.',
            'body': 'The full message.', 'audience': 'members',
            'centre': self.accra.pk, 'is_published': 'on',
        })
        self.assertEqual(res.status_code, 302)
        created = Announcement.objects.get(title='Accra retreat')
        self.assertEqual(created.centre, self.accra)
        self.assertEqual(created.summary, 'Short line.')
