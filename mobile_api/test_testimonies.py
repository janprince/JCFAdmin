"""Testimonies (design 17): reading (guests too), anonymity, submitting
with consent, the editor's suggestion the writer must approve,
withdrawing, and the website seeing only what it may."""
from django.contrib.auth import get_user_model
from rest_framework.test import APITestCase

from centres.models import Centre
from engagement.models import Notification
from members.models import Contact
from website import testimonies
from website.models import Testimonial

from .models import MobileToken


def api(path):
    return f'/api/mobile/v1/{path}'


BODY = 'My husband and I argued most evenings. Now we sit together before dinner.'


class TestimonyBase(APITestCase):
    def setUp(self):
        self.centre = Centre.objects.create(name='Accra Centre')
        self.ama = Contact.objects.create(
            full_name='Ama Owusu', phone='+233200007001', email='ama-t@example.com',
            is_active=True, is_member=True, centre=self.centre)
        self.kofi = Contact.objects.create(
            full_name='Kofi Mensah', phone='+233200007002', email='kofi-t@example.com',
            is_active=True, is_member=True)
        self.editor = get_user_model().objects.create_user(
            username='editor', email='editor@example.com', password='x')

    def auth(self, contact):
        token = MobileToken.issue(contact)
        return {'HTTP_AUTHORIZATION': f'Bearer {token.access_token}'}

    def submit(self, contact=None, **extra):
        payload = {'title': 'Patience came back to our home', 'body': BODY, 'theme': 'family',
                   'name_display': 'short', 'website_consent': False, 'consent': True, **extra}
        return self.client.post(api('testimonies/'), payload, format='json',
                                **self.auth(contact or self.ama))


class SubmitTests(TestimonyBase):
    def test_guest_cannot_submit(self):
        res = self.client.post(api('testimonies/'), {'title': 'x'}, format='json')
        self.assertEqual(res.status_code, 401)

    def test_submit_records_choice_and_consent(self):
        res = self.submit()
        self.assertEqual(res.status_code, 201)
        self.assertEqual(res.data['status'], 'submitted')
        self.assertEqual(res.data['author_name'], 'Ama O.')
        t = Testimonial.objects.get()
        self.assertEqual((t.source, t.centre, t.is_published), ('app', self.centre, False))
        self.assertIsNotNone(t.consented_at)

    def test_consent_is_required(self):
        res = self.submit(consent=False)
        self.assertEqual(res.data['code'], 'consent_required')
        self.assertFalse(Testimonial.objects.exists())

    def test_length_limits(self):
        self.assertEqual(self.submit(body='short').data['code'], 'bad_body')
        self.assertEqual(self.submit(body='x' * 2001).data['code'], 'bad_body')
        self.assertEqual(self.submit(title='').data['code'], 'bad_title')


class ModerationTests(TestimonyBase):
    def setUp(self):
        super().setUp()
        self.submit()
        self.t = Testimonial.objects.get()

    def test_not_public_until_published(self):
        self.assertEqual(self.client.get(api('testimonies/')).data['results'], [])
        self.assertEqual(self.client.get(api(f'testimonies/{self.t.id}/')).status_code, 404)
        testimonies.publish(self.t, self.editor, health_note=True)
        res = self.client.get(api('testimonies/'))
        self.assertEqual(res.data['results'][0]['author_name'], 'Ama O.')
        self.assertTrue(res.data['results'][0]['health_note'])
        data = Notification.objects.filter(contact=self.ama).latest('id').data
        self.assertEqual(data['route'], f'/testimonies/mine/{self.t.id}')

    def test_suggested_edit_waits_for_the_writer(self):
        testimonies.suggest_edit(self.t, self.editor, 'Shorter version of it.', 'We shortened it.')
        mine = self.client.get(api(f'testimonies/mine/{self.t.id}/'), **self.auth(self.ama)).data
        self.assertEqual(mine['status'], 'changes_suggested')
        self.assertEqual(mine['suggested_body'], 'Shorter version of it.')
        self.assertEqual(mine['body'], BODY)
        # The editor can't publish over the writer's head.
        with self.assertRaises(testimonies.TestimonyError):
            testimonies.publish(self.t, self.editor)
        res = self.client.post(api(f'testimonies/mine/{self.t.id}/approve-edit/'), **self.auth(self.ama))
        self.assertEqual(res.data['status'], 'published')
        self.assertEqual(res.data['body'], 'Shorter version of it.')

    def test_keep_my_version_returns_it_to_review(self):
        testimonies.suggest_edit(self.t, self.editor, 'Shorter.', '')
        res = self.client.post(api(f'testimonies/mine/{self.t.id}/keep-original/'), **self.auth(self.ama))
        self.assertEqual(res.data['status'], 'in_review')
        self.assertEqual(res.data['body'], BODY)

    def test_withdraw_after_publishing_takes_it_down(self):
        testimonies.publish(self.t, self.editor)
        res = self.client.post(api(f'testimonies/mine/{self.t.id}/withdraw/'), **self.auth(self.ama))
        self.assertEqual(res.data['status'], 'withdrawn')
        self.assertEqual(self.client.get(api('testimonies/')).data['results'], [])

    def test_declined_reason_reaches_the_writer_only(self):
        testimonies.decline(self.t, self.editor, 'It names another person.')
        mine = self.client.get(api('testimonies/mine/'), **self.auth(self.ama)).data['results']
        self.assertEqual(mine[0]['decline_reason'], 'It names another person.')
        self.assertFalse(mine[0]['can_withdraw'])

    def test_someone_elses_testimony_is_404(self):
        res = self.client.get(api(f'testimonies/mine/{self.t.id}/'), **self.auth(self.kofi))
        self.assertEqual(res.status_code, 404)
        res = self.client.post(api(f'testimonies/mine/{self.t.id}/withdraw/'), **self.auth(self.kofi))
        self.assertEqual(res.status_code, 404)


class AnonymityTests(TestimonyBase):
    def test_anonymous_never_carries_the_name(self):
        self.submit(name_display='anonymous')
        t = Testimonial.objects.get()
        testimonies.publish(t, self.editor)
        row = self.client.get(api('testimonies/')).data['results'][0]
        self.assertIsNone(row['author_name'])
        self.assertTrue(row['anonymous'])
        self.assertEqual(row['centre'], 'Accra Centre')
        self.assertNotIn('Owusu', str(row))
        self.assertNotIn('Ama', str(row))
        self.assertEqual(t.name, 'A member')

    def test_full_name(self):
        self.submit(name_display='full')
        self.assertEqual(Testimonial.objects.get().name, 'Ama Owusu')

    def test_theme_filter(self):
        self.submit()
        testimonies.publish(Testimonial.objects.get(), self.editor)
        self.assertEqual(self.client.get(api('testimonies/?theme=peace')).data['results'], [])
        self.assertEqual(len(self.client.get(api('testimonies/?theme=family')).data['results']), 1)


class WebsiteTests(TestimonyBase):
    def test_website_shows_app_testimonies_only_with_consent(self):
        from config.api_urls import TestimonialListAPIView

        Testimonial.objects.create(name='Staff pick', role='Member', quote='Q')
        self.submit()
        self.submit(self.kofi, website_consent=True)
        for t in Testimonial.objects.filter(source='app'):
            testimonies.publish(t, self.editor)
        names = sorted(t.name for t in TestimonialListAPIView.queryset.all())
        self.assertEqual(names, ['Kofi M.', 'Staff pick'])
