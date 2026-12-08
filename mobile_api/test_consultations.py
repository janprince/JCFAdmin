"""Consultations (design 11): slots, booking, the office's answers, moving
and cancelling with the 24-hour rule (D-23), joining, privacy and the
member's notifications."""
from datetime import datetime, time, timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APITestCase

from centres.models import Centre
from consultations import services
from consultations.models import (Consultation, ConsultationEvent,
                                  ConsultationHours)
from engagement.models import Notification
from members.models import Contact

from .models import MobileToken


def api(path):
    return f'/api/mobile/v1/{path}'


def at(day, hour, minute=0):
    return timezone.make_aware(datetime.combine(day, time(hour, minute)))


class ConsultationBase(APITestCase):
    def setUp(self):
        self.centre = Centre.objects.create(
            name='Accra Centre', slug='accra', location='East Legon',
            address='12 Lagos Avenue', description='-', leader_name='-',
            leader_title='-', contact_email='accra@example.com',
            contact_phone='+233302000000')
        for weekday in range(7):
            ConsultationHours.objects.create(
                centre=self.centre, weekday=weekday, starts=time(9), ends=time(12))
            ConsultationHours.objects.create(
                centre=None, weekday=weekday, starts=time(14), ends=time(16))
        self.ama = Contact.objects.create(
            full_name='Ama Mensah', phone='+233245555678',
            email='ama-c@example.com', is_member=True, centre=self.centre)
        self.kwame = Contact.objects.create(
            full_name='Kwame Owusu', phone='+233200001002',
            email='kwame-c@example.com', is_member=True)
        self.day = timezone.localdate() + timedelta(days=7)
        self.staff = get_user_model().objects.create_user(
            username='office-c', email='office@example.com', password='x')

    def auth(self, contact):
        token = MobileToken.issue(contact)
        return {'HTTP_AUTHORIZATION': f'Bearer {token.access_token}'}

    def book(self, contact=None, start=None, **extra):
        payload = {'mode': 'onsite', 'centre_id': self.centre.id,
                   'starts_at': (start or at(self.day, 10, 30)).isoformat(),
                   'topic': 'practice', 'note': 'Going deeper.', 'first_time': True,
                   **extra}
        return self.client.post(api('consultations/'), payload, format='json',
                                **self.auth(contact or self.ama))


class SlotTests(ConsultationBase):
    def test_guests_are_refused(self):
        self.assertEqual(self.client.get(api('consultations/options/')).status_code, 401)
        self.assertEqual(self.client.get(api('consultations/')).status_code, 401)

    def test_options_list_centres_and_preferred(self):
        res = self.client.get(api('consultations/options/'), **self.auth(self.ama))
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data['slot_minutes'], 30)
        self.assertEqual(res.data['change_cutoff_hours'], 24)
        self.assertEqual(res.data['preferred_centre_id'], self.centre.id)
        self.assertTrue(res.data['remote']['available'])
        self.assertEqual(res.data['contact_phone'], '+233 24 ••• 5678')

    def test_day_slots_cross_out_taken_times(self):
        self.book(self.kwame)
        res = self.client.get(api('consultations/slots/'), {
            'mode': 'onsite', 'centre': self.centre.id, 'date': self.day.isoformat()},
            **self.auth(self.ama))
        slots = {s['starts_at']: s['taken'] for s in res.data['slots']}
        self.assertEqual(len(slots), 6)  # 9:00 … 11:30
        self.assertTrue(slots[at(self.day, 10, 30).isoformat()])
        self.assertFalse(slots[at(self.day, 9).isoformat()])

    def test_month_days_are_free_full_or_closed(self):
        for minute_hour in [(9, 0), (9, 30), (10, 0), (10, 30), (11, 0), (11, 30)]:
            Consultation.objects.create(
                contact=self.kwame, mode='Onsite', centre=self.centre,
                scheduled_date=self.day, status='confirmed', starts_at=at(self.day, *minute_hour))
        res = self.client.get(api('consultations/availability/'), {
            'mode': 'onsite', 'centre': self.centre.id,
            'month': f'{self.day.year}-{self.day.month:02d}'}, **self.auth(self.ama))
        states = {d['date']: d['state'] for d in res.data['days']}
        self.assertEqual(states[self.day.isoformat()], 'full')
        today = timezone.localdate()
        if today.month == self.day.month:
            self.assertEqual(states[today.isoformat()], 'closed')  # inside the 24 h lead

    def test_remote_pool_is_separate(self):
        res = self.client.get(api('consultations/slots/'), {
            'mode': 'remote', 'date': self.day.isoformat()}, **self.auth(self.ama))
        self.assertEqual(len(res.data['slots']), 4)  # 14:00 … 15:30


class BookingTests(ConsultationBase):
    def test_book_creates_a_request_with_history(self):
        res = self.book()
        self.assertEqual(res.status_code, 201, res.data)
        self.assertEqual(res.data['status'], 'requested')
        self.assertFalse(res.data['confirmed'])
        self.assertEqual(res.data['starts_at'], at(self.day, 10, 30).isoformat())
        self.assertEqual(res.data['history'][0]['kind'], 'requested')
        self.assertNotIn('staff_notes', res.data)
        c = Consultation.objects.get(pk=res.data['id'])
        self.assertEqual(c.source, 'app')
        self.assertEqual(c.scheduled_date, self.day)

    def test_a_taken_slot_is_refused(self):
        self.book(self.kwame)
        res = self.book()
        self.assertEqual(res.status_code, 409)
        self.assertEqual(res.data['code'], 'slot_taken')

    def test_off_grid_and_too_soon_are_refused(self):
        self.assertEqual(self.book(start=at(self.day, 10, 15)).data['code'], 'not_a_slot')
        soon = timezone.localdate() + timedelta(days=0)
        self.assertEqual(self.book(start=at(soon, 11)).status_code, 400)

    def test_at_most_three_open(self):
        for hour, minute in [(9, 0), (9, 30), (10, 0)]:
            self.assertEqual(self.book(start=at(self.day, hour, minute)).status_code, 201)
        self.assertEqual(self.book(start=at(self.day, 11)).status_code, 429)

    def test_onsite_needs_a_centre(self):
        res = self.book(centre_id=None)
        self.assertEqual(res.data['code'], 'centre_required')


class PrivacyTests(ConsultationBase):
    def test_others_consultations_are_not_found(self):
        cid = self.book(self.kwame).data['id']
        for path in [f'consultations/{cid}/']:
            self.assertEqual(self.client.get(api(path), **self.auth(self.ama)).status_code, 404)
        for action in ['reschedule', 'cancel', 'accept', 'join']:
            res = self.client.post(api(f'consultations/{cid}/{action}/'), {}, format='json',
                                   **self.auth(self.ama))
            self.assertEqual(res.status_code, 404, action)
        listed = self.client.get(api('consultations/'), **self.auth(self.ama)).data['results']
        self.assertEqual(listed, [])


class ChangeTests(ConsultationBase):
    def confirm(self, cid):
        c = Consultation.objects.get(pk=cid)
        services.office_confirm(c, self.staff, meeting_url='', location_note='Front desk')
        return Consultation.objects.get(pk=cid)

    def test_office_confirm_notifies_without_the_topic(self):
        cid = self.book().data['id']
        with self.captureOnCommitCallbacks(execute=True):
            self.confirm(cid)
        res = self.client.get(api(f'consultations/{cid}/'), **self.auth(self.ama))
        self.assertEqual(res.data['status'], 'confirmed')
        self.assertTrue(res.data['confirmed'])
        self.assertEqual(res.data['location_note'], 'Front desk')
        note = Notification.objects.get(contact=self.ama)
        self.assertEqual(note.title, 'Consultation confirmed')
        self.assertNotIn('Going deeper', note.body)
        self.assertNotIn('practice', note.body)
        self.assertEqual(note.data['route'], f'/consultations/{cid}')

    def test_reschedule_keeps_the_confirmed_time_until_the_office_confirms(self):
        cid = self.book().data['id']
        self.confirm(cid)
        new = at(self.day + timedelta(days=1), 9, 30)
        res = self.client.post(api(f'consultations/{cid}/reschedule/'),
                               {'starts_at': new.isoformat()}, format='json', **self.auth(self.ama))
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(res.data['status'], 'confirmed')
        self.assertEqual(res.data['starts_at'], at(self.day, 10, 30).isoformat())
        self.assertEqual(res.data['pending_start'], new.isoformat())
        c = Consultation.objects.get(pk=cid)
        services.office_confirm(c, self.staff)
        c.refresh_from_db()
        self.assertEqual(c.starts_at, new)
        self.assertIsNone(c.requested_start)
        self.assertTrue(c.events.filter(kind=ConsultationEvent.Kind.RESCHEDULED).exists())

    def test_reschedule_a_request_just_moves_it(self):
        cid = self.book().data['id']
        new = at(self.day, 11)
        res = self.client.post(api(f'consultations/{cid}/reschedule/'),
                               {'starts_at': new.isoformat()}, format='json', **self.auth(self.ama))
        self.assertEqual(res.data['status'], 'requested')
        self.assertEqual(res.data['starts_at'], new.isoformat())

    def test_cancel_frees_the_slot_and_records_the_reason(self):
        cid = self.book().data['id']
        res = self.client.post(api(f'consultations/{cid}/cancel/'),
                               {'reason': 'cant_make'}, format='json', **self.auth(self.ama))
        self.assertEqual(res.data['status'], 'cancelled')
        self.assertEqual(res.data['cancelled_by'], 'member')
        self.assertEqual(res.data['cancel_reason'], 'cant_make')
        self.assertEqual(self.book(self.kwame).status_code, 201)

    def test_no_changes_within_24_hours(self):
        soon = timezone.now() + timedelta(hours=10)
        c = Consultation.objects.create(
            contact=self.ama, mode='Onsite', centre=self.centre, scheduled_date=soon.date(),
            status='confirmed', starts_at=soon)
        res = self.client.post(api(f'consultations/{c.id}/cancel/'), {}, format='json',
                               **self.auth(self.ama))
        self.assertEqual(res.status_code, 403)
        self.assertEqual(res.data['code'], 'too_late')
        detail = self.client.get(api(f'consultations/{c.id}/'), **self.auth(self.ama)).data
        self.assertFalse(detail['can_change'])

    def test_proposal_must_be_accepted(self):
        cid = self.book().data['id']
        c = Consultation.objects.get(pk=cid)
        new = at(self.day + timedelta(days=2), 11)
        with self.captureOnCommitCallbacks(execute=True):
            services.office_propose(c, self.staff, new, note='The consultant is away.')
        detail = self.client.get(api(f'consultations/{cid}/'), **self.auth(self.ama)).data
        self.assertEqual(detail['status'], 'proposed')
        self.assertEqual(detail['proposal']['starts_at'], new.isoformat())
        self.assertEqual(detail['proposal']['note'], 'The consultant is away.')
        self.assertEqual(Notification.objects.get(contact=self.ama).title, 'Your answer is needed')
        res = self.client.post(api(f'consultations/{cid}/accept/'), {}, format='json',
                               **self.auth(self.ama))
        self.assertEqual(res.data['status'], 'confirmed')
        self.assertEqual(res.data['starts_at'], new.isoformat())

    def test_unanswered_proposal_is_released(self):
        cid = self.book().data['id']
        c = Consultation.objects.get(pk=cid)
        services.office_propose(c, self.staff, at(self.day, 11),
                                answer_by=timezone.now() + timedelta(hours=1))
        Consultation.objects.filter(pk=cid).update(answer_by=timezone.now() - timedelta(minutes=1))
        detail = self.client.get(api(f'consultations/{cid}/'), **self.auth(self.ama)).data
        self.assertEqual(detail['status'], 'cancelled')
        self.assertEqual(detail['cancel_reason'], 'released')

    def test_lists_split_upcoming_and_past(self):
        cid = self.book().data['id']
        past = Consultation.objects.create(
            contact=self.ama, mode='Remote', scheduled_date=timezone.localdate() - timedelta(days=30),
            status='completed', starts_at=timezone.now() - timedelta(days=30))
        up = self.client.get(api('consultations/'), **self.auth(self.ama)).data['results']
        old = self.client.get(api('consultations/'), {'when': 'past'}, **self.auth(self.ama)).data['results']
        self.assertEqual([r['id'] for r in up], [cid])
        self.assertEqual([r['id'] for r in old], [past.id])


class JoinTests(ConsultationBase):
    def test_link_only_inside_the_window(self):
        start = timezone.now() + timedelta(minutes=10)
        c = Consultation.objects.create(
            contact=self.ama, mode='Remote', scheduled_date=start.date(), status='confirmed',
            starts_at=start, meeting_url='https://meet.google.com/abc')
        res = self.client.post(api(f'consultations/{c.id}/join/'), {}, format='json',
                               **self.auth(self.ama))
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data['url'], 'https://meet.google.com/abc')
        c.starts_at = timezone.now() + timedelta(hours=3)
        c.save()
        res = self.client.post(api(f'consultations/{c.id}/join/'), {}, format='json',
                               **self.auth(self.ama))
        self.assertEqual(res.status_code, 403)
        self.assertEqual(res.data['reason'], 'not_open_yet')
        detail = self.client.get(api(f'consultations/{c.id}/'), **self.auth(self.ama)).data
        self.assertNotIn('meeting_url', detail)


class DashboardTests(ConsultationBase):
    def test_staff_can_confirm_from_the_detail_page(self):
        cid = self.book().data['id']
        self.client.force_login(self.staff)
        page = self.client.get(f'/consultations/{cid}/')
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'Going deeper.')
        res = self.client.post(f'/consultations/{cid}/confirm/', {'location_note': 'Room 2'})
        self.assertEqual(res.status_code, 302)
        c = Consultation.objects.get(pk=cid)
        self.assertEqual(c.status, 'confirmed')
        event = c.events.get(kind='confirmed')
        self.assertEqual(event.staff_user, self.staff)

    def test_needs_action_tab_lists_requests(self):
        self.book()
        self.client.force_login(self.staff)
        page = self.client.get('/consultations/?tab=action')
        self.assertContains(page, 'Ama Mensah')


class WhenTextTests(TestCase):
    def test_reads_like_the_design(self):
        dt = timezone.make_aware(datetime(2026, 12, 17, 15, 30))
        self.assertEqual(services.when_text(dt), 'Thu 17 Dec at 3:30 PM')
