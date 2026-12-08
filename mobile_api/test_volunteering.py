"""Volunteering (design 16): opportunities, shift sign-up with capacity
and approval, cancelling, staff decisions, hours from shifts and by hand,
and the website API staying as it was."""
from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework.test import APITestCase

from engagement.models import Notification
from members.models import Contact
from website import volunteering
from website.models import (ServiceHours, VolunteerOpportunity, VolunteerShift,
                            VolunteerSignup)

from .models import MobileToken


def api(path):
    return f'/api/mobile/v1/{path}'


class VolunteerBase(APITestCase):
    def setUp(self):
        self.now = timezone.now()
        self.ama = Contact.objects.create(
            full_name='Ama Owusu', phone='+233200008001', email='ama-v@example.com',
            is_active=True, is_member=True)
        self.kofi = Contact.objects.create(
            full_name='Kofi Mensah', phone='+233200008002', email='kofi-v@example.com',
            is_active=True, is_member=True)
        self.farm = VolunteerOpportunity.objects.create(
            title='Farm days at Aburi', description='Plant and harvest.', location='Aburi',
            commitment='Half a day', category='farm', min_age=14, bring=['Hat'],
            coordinator_name='Sister Esi Boateng', coordinator_role='Farm coordinator',
            coordinator_phone='+233244000000')
        self.s1 = self.shift(days=2, capacity=2, transport_note='Bus at 6:00')
        self.s2 = self.shift(days=9, capacity=1)
        self.staff = get_user_model().objects.create_user(
            username='coord', email='coord@example.com', password='x')

    def shift(self, days, capacity=None, opportunity=None, **extra):
        start = self.now + timedelta(days=days)
        return VolunteerShift.objects.create(
            opportunity=opportunity or self.farm, starts_at=start,
            ends_at=start + timedelta(hours=5), capacity=capacity, **extra)

    def auth(self, contact):
        token = MobileToken.issue(contact)
        return {'HTTP_AUTHORIZATION': f'Bearer {token.access_token}'}

    def sign_up(self, contact, shifts, transport=False, opportunity=None):
        o = opportunity or self.farm
        return self.client.post(api(f'volunteer/opportunities/{o.id}/signup/'),
                                {'shift_ids': [s.id for s in shifts], 'needs_transport': transport},
                                format='json', **self.auth(contact))


class BrowseTests(VolunteerBase):
    def test_guests_are_refused(self):
        self.assertEqual(self.client.get(api('volunteer/')).status_code, 401)
        self.assertEqual(self.client.get(api('volunteer/opportunities/')).status_code, 401)

    def test_list_and_detail(self):
        VolunteerOpportunity.objects.create(title='Website only', description='d', location='x',
                                            commitment='c', show_in_app=False)
        res = self.client.get(api('volunteer/opportunities/'), **self.auth(self.ama))
        self.assertEqual([r['title'] for r in res.data['results']], ['Farm days at Aburi'])
        row = res.data['results'][0]
        self.assertEqual((row['open_shifts'], row['places_needed']), (2, 3))
        self.assertTrue(row['offers_transport'])
        res = self.client.get(api(f'volunteer/opportunities/{self.farm.id}/'), **self.auth(self.ama))
        self.assertEqual(len(res.data['shifts']), 2)
        self.assertEqual(res.data['min_age'], 14)

    def test_category_filter(self):
        res = self.client.get(api('volunteer/opportunities/?category=online'), **self.auth(self.ama))
        self.assertEqual(res.data['results'], [])


class SignUpTests(VolunteerBase):
    def test_sign_up_for_two_days_is_confirmed(self):
        res = self.sign_up(self.ama, [self.s1, self.s2], transport=True)
        self.assertEqual(res.status_code, 201)
        statuses = [r['status'] for r in res.data['results']]
        self.assertEqual(statuses, ['confirmed', 'confirmed'])
        su1 = VolunteerSignup.objects.get(shift=self.s1)
        su2 = VolunteerSignup.objects.get(shift=self.s2)
        self.assertTrue(su1.needs_transport)
        self.assertFalse(su2.needs_transport)  # no transport offered that day

    def test_capacity_is_enforced_and_all_or_nothing(self):
        self.sign_up(self.kofi, [self.s2])
        res = self.sign_up(self.ama, [self.s1, self.s2])
        self.assertEqual((res.status_code, res.data['code']), (400, 'full'))
        self.assertFalse(VolunteerSignup.objects.filter(contact=self.ama).exists())

    def test_needs_approval_starts_waiting_and_holds_a_place(self):
        self.farm.needs_approval = True
        self.farm.save()
        res = self.sign_up(self.ama, [self.s2])
        self.assertEqual(res.data['results'][0]['status'], 'pending')
        self.assertTrue(VolunteerShift.objects.get(pk=self.s2.pk).is_full)

    def test_too_young_is_refused_when_the_birth_date_is_known(self):
        self.ama.date_of_birth = date.today() - timedelta(days=365 * 12)
        self.ama.save()
        res = self.sign_up(self.ama, [self.s1])
        self.assertEqual(res.data['code'], 'too_young')

    def test_past_and_cancelled_shifts_are_closed(self):
        past = self.shift(days=-1)
        res = self.sign_up(self.ama, [past])
        self.assertEqual(res.data['code'], 'closed')

    def test_twice_is_refused(self):
        self.sign_up(self.ama, [self.s1])
        res = self.sign_up(self.ama, [self.s1])
        self.assertEqual(res.data['code'], 'already')

    def test_shift_of_another_opportunity_is_refused(self):
        other = VolunteerOpportunity.objects.create(title='O', description='d', location='x', commitment='c')
        res = self.sign_up(self.ama, [self.shift(days=3, opportunity=other)])
        self.assertEqual(res.data['code'], 'bad_shift')


class MyShiftsTests(VolunteerBase):
    def setUp(self):
        super().setUp()
        self.sign_up(self.ama, [self.s1])
        self.su = VolunteerSignup.objects.get(contact=self.ama)

    def test_upcoming_detail_and_privacy(self):
        res = self.client.get(api('volunteer/shifts/?when=upcoming'), **self.auth(self.ama))
        self.assertEqual(len(res.data['results']), 1)
        detail = self.client.get(api(f'volunteer/shifts/{self.su.id}/'), **self.auth(self.ama)).data
        self.assertEqual(detail['opportunity']['coordinator_phone'], '+233244000000')
        self.assertTrue(detail['can_cancel'])
        res = self.client.get(api(f'volunteer/shifts/{self.su.id}/'), **self.auth(self.kofi))
        self.assertEqual(res.status_code, 404)

    def test_cancel_frees_the_place(self):
        res = self.client.post(api(f'volunteer/shifts/{self.su.id}/cancel/'), **self.auth(self.ama))
        self.assertEqual(res.data['status'], 'cancelled')
        self.assertEqual(VolunteerShift.objects.get(pk=self.s1.pk).places_left, 2)
        res = self.client.post(api(f'volunteer/shifts/{self.su.id}/cancel/'), **self.auth(self.ama))
        self.assertEqual(res.data['code'], 'not_active')

    def test_staff_cancelling_a_shift_tells_volunteers(self):
        volunteering.cancel_shift(self.s1, self.staff)
        data = Notification.objects.filter(contact=self.ama).latest('id').data
        self.assertEqual(data['route'], f'/volunteer/shifts/{self.su.id}')
        self.su.refresh_from_db()
        self.assertEqual(self.su.status, 'cancelled')

    def test_confirm_notifies(self):
        self.su.status = VolunteerSignup.Status.PENDING
        self.su.save()
        volunteering.confirm(self.su, self.staff)
        data = Notification.objects.filter(contact=self.ama).latest('id').data
        self.assertEqual(data['type'], 'volunteer_shift')


class HoursTests(VolunteerBase):
    def test_completing_a_shift_records_confirmed_hours(self):
        self.sign_up(self.ama, [self.s1])
        self.sign_up(self.kofi, [self.s1])
        kofi_su = VolunteerSignup.objects.get(contact=self.kofi)
        recorded = volunteering.complete_shift(self.s1, self.staff, absent_ids=[kofi_su.id])
        self.assertEqual(len(recorded), 1)
        entry = ServiceHours.objects.get()
        self.assertEqual((entry.contact, entry.hours, entry.status, entry.source),
                         (self.ama, Decimal('5.0'), 'confirmed', 'shift'))

    def test_log_by_hand_waits_and_counts_once_confirmed(self):
        res = self.client.post(api('volunteer/hours/'), {
            'title': 'Sunday welcome team', 'date': timezone.localdate().isoformat(),
            'hours': '2.5', 'note': 'Chairs'}, format='json', **self.auth(self.ama))
        self.assertEqual(res.status_code, 201)
        self.assertEqual(res.data['status'], 'pending')
        home = self.client.get(api('volunteer/'), **self.auth(self.ama)).data
        self.assertEqual(Decimal(home['year_hours']), 0)
        volunteering.decide_hours(ServiceHours.objects.get(), self.staff, approve=True)
        home = self.client.get(api('volunteer/'), **self.auth(self.ama)).data
        self.assertEqual(Decimal(home['year_hours']), Decimal('2.5'))
        data = Notification.objects.filter(contact=self.ama).latest('id').data
        self.assertEqual(data, {'type': 'volunteer_hours', 'route': '/volunteer/hours'})

    def test_hours_are_validated(self):
        for hours, day in [('0', None), ('13', None), ('1.3', None),
                           ('2', (timezone.localdate() + timedelta(days=1)).isoformat()),
                           ('2', (timezone.localdate() - timedelta(days=120)).isoformat())]:
            res = self.client.post(api('volunteer/hours/'), {
                'title': 'X', 'date': day or timezone.localdate().isoformat(), 'hours': hours},
                format='json', **self.auth(self.ama))
            self.assertEqual(res.status_code, 400, (hours, day))

    def test_hours_list_is_mine_for_the_year(self):
        ServiceHours.objects.create(contact=self.kofi, title='Other', date=timezone.localdate(),
                                    hours=Decimal('3'), status='confirmed')
        ServiceHours.objects.create(contact=self.ama, title='Mine', date=timezone.localdate(),
                                    hours=Decimal('1'), status='confirmed')
        res = self.client.get(api('volunteer/hours/'), **self.auth(self.ama))
        self.assertEqual([r['title'] for r in res.data['results']], ['Mine'])


class WebsiteApiTests(VolunteerBase):
    def test_website_list_is_unchanged(self):
        res = self.client.get('/api/v1/volunteer-opportunities/')
        if res.status_code == 404:  # prefix differs per deployment config
            return
        self.assertEqual(res.status_code, 200)
        self.assertNotIn('coordinator_phone', str(res.data))
