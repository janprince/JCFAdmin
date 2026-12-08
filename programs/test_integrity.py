"""Programs phase 1: registration integrity (seats, rooms, 24-hour holds,
expiry, paying after expiry, receipts, cancelling) and the My registrations
endpoints (designs 7.23–7.28).

Written with the phase; run with `python manage.py test programs`.
"""
import hashlib
import hmac
import json
from datetime import date, timedelta
from decimal import Decimal
from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APITestCase

from members.models import Contact
from mobile_api.models import MobileToken

from . import services
from .models import (
    AccommodationTier, CostLineItem, Participant, Program, ReceiptCounter,
    Registration,
)

_INMEM_STORAGE = {
    'default': {'BACKEND': 'django.core.files.storage.InMemoryStorage'},
    'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
}
_SECRET = 'sk_test_programs'


def _tx(amount_ghs, reference_for=None, channel='mobile_money', last4='0824'):
    return {
        'amount': int(Decimal(str(amount_ghs)) * 100),
        'currency': 'GHS',
        'channel': channel,
        'paid_at': '2026-12-03T10:42:00Z',
        'customer': {'email': 'ama@example.com'},
        'authorization': {'channel': channel, 'last4': last4, 'bank': 'MTN'},
        'metadata': {'registration_reference': reference_for} if reference_for else '',
    }


class _Fixtures:
    def make_fixtures(self, capacity=None, total_rooms=10, beds_per_room=1, price=100):
        self.ama = Contact.objects.create(
            full_name='Ama Mensah', phone='+233200000090', email='ama@example.com',
            is_active=True, is_member=True)
        self.kofi = Contact.objects.create(
            full_name='Kofi Mensah', phone='+233200000091', email='kofi@example.com',
            is_active=True, is_member=True)
        self.program = Program.objects.create(
            title='Harmattan Silent Retreat', year=2026, audience=Program.Audience.MEMBERS,
            requires_payment=True, is_published=True, capacity=capacity,
            starts_on=timezone.localdate() + timedelta(days=30),
            ends_on=timezone.localdate() + timedelta(days=31),
            venue='Aburi Retreat House', venue_address='Aburi, Eastern Region',
            latitude=Decimal('5.848000'), longitude=Decimal('-0.175000'))
        CostLineItem.objects.create(
            program=self.program, label='Programme fee', amount=Decimal('500'),
            unit=CostLineItem.Unit.PER_PERSON)
        self.tier = AccommodationTier.objects.create(
            program=self.program, name='Twin room', price_per_person=Decimal(price),
            total_rooms=total_rooms, beds_per_room=beds_per_room)

    def register(self, people=1, contact=None, tier='default', **kw):
        return services.create_registration(
            self.program, contact or self.ama, quantity=people,
            tier=self.tier if tier == 'default' else tier, **kw)

    def auth(self, contact):
        token = MobileToken.issue(contact)
        return {'HTTP_AUTHORIZATION': f'Bearer {token.access_token}'}

    def tier_counts(self):
        self.tier.refresh_from_db()
        return self.tier.rooms_confirmed, self.tier.rooms_held


# ---------------------------------------------------------------------------
# Rooms = ceil(people / beds per room)
# ---------------------------------------------------------------------------

@override_settings(STORAGES=_INMEM_STORAGE)
class RoomAllocationTests(_Fixtures, TestCase):
    def test_rooms_needed_is_ceiling_of_people_over_beds(self):
        self.make_fixtures(beds_per_room=2)
        self.assertEqual(self.tier.rooms_needed(1), 1)
        self.assertEqual(self.tier.rooms_needed(2), 1)
        self.assertEqual(self.tier.rooms_needed(3), 2)
        self.assertEqual(self.tier.rooms_needed(6), 3)

    def test_default_one_bed_keeps_one_room_per_person(self):
        self.make_fixtures()
        reg = self.register(people=3)
        self.assertEqual(reg.rooms_reserved, 3)
        self.assertEqual(self.tier_counts(), (0, 3))

    def test_registration_holds_rooms_then_confirmation_moves_them(self):
        self.make_fixtures(beds_per_room=2)
        reg = self.register(people=3)
        self.assertEqual(self.tier_counts(), (0, 2))
        services.confirm_registration(reg, paystack_reference='PSK-1', tx=_tx(reg.amount, reg.reference))
        self.assertEqual(self.tier_counts(), (2, 0))
        reg.refresh_from_db()
        self.assertEqual(reg.rooms_reserved, 2)

    def test_group_larger_than_rooms_left_is_refused(self):
        self.make_fixtures(total_rooms=2, beds_per_room=2)
        self.register(people=2)  # 1 room
        with self.assertRaises(services.RoomSoldOut):
            self.register(people=3, contact=self.kofi)  # needs 2, 1 left
        self.assertEqual(self.tier_counts(), (0, 1))
        self.assertEqual(Registration.objects.count(), 1)

    def test_zero_total_rooms_is_unlimited(self):
        self.make_fixtures(total_rooms=0)
        reg = self.register(people=6)
        self.assertEqual(reg.rooms_reserved, 6)

    def test_confirming_twice_takes_rooms_once(self):
        self.make_fixtures(beds_per_room=2)
        reg = self.register(people=4)
        services.confirm_registration(reg, paystack_reference='PSK-2', tx=_tx(reg.amount, reg.reference))
        stale = Registration.objects.get(pk=reg.pk)
        stale.status = Registration.Status.PENDING  # a caller holding an old copy
        services.confirm_registration(stale, paystack_reference='PSK-2', tx=_tx(reg.amount, reg.reference))
        self.assertEqual(self.tier_counts(), (2, 0))

    def test_legacy_confirmed_registration_without_hold_takes_its_rooms_on_confirm(self):
        self.make_fixtures(total_rooms=1)
        reg = Registration.objects.create(
            program=self.program, contact=self.ama, quantity=1, accommodation_tier=self.tier,
            amount=Decimal('600'))
        reg.assign_reference()
        services.confirm_registration(reg)
        self.assertEqual(self.tier_counts(), (1, 0))


# ---------------------------------------------------------------------------
# Capacity, counting holds
# ---------------------------------------------------------------------------

@override_settings(STORAGES=_INMEM_STORAGE)
class CapacityTests(_Fixtures, TestCase):
    def test_capacity_counts_confirmed_and_pending_holds(self):
        self.make_fixtures(capacity=5)
        confirmed = self.register(people=2)
        services.confirm_registration(confirmed)
        self.register(people=2, contact=self.kofi)  # pending hold
        self.assertEqual(services.seats_taken(self.program), 4)
        self.assertEqual(services.seats_left(self.program), 1)
        with self.assertRaises(services.ProgramFull):
            self.register(people=2)
        self.register(people=1)  # exactly fills it
        self.assertEqual(services.seats_left(self.program), 0)

    def test_expired_holds_do_not_count(self):
        self.make_fixtures(capacity=2)
        reg = self.register(people=2)
        Registration.objects.filter(pk=reg.pk).update(expires_at=timezone.now() - timedelta(minutes=1))
        # The lazy expiry inside create_registration releases the old hold.
        again = self.register(people=2, contact=self.kofi)
        self.assertEqual(again.status, Registration.Status.PENDING)
        reg.refresh_from_db()
        self.assertEqual(reg.status, Registration.Status.EXPIRED)

    def test_cancelled_registrations_free_seats(self):
        self.make_fixtures(capacity=2)
        reg = self.register(people=2)
        services.cancel_registration(reg)
        self.register(people=2, contact=self.kofi)

    def test_max_people_per_registration(self):
        self.make_fixtures()
        self.program.max_people_per_registration = 3
        self.program.save()
        with self.assertRaises(services.TooManyPeople):
            self.register(people=4)

    def test_capacity_checked_again_when_confirming_without_hold(self):
        self.make_fixtures(capacity=2)
        late = self.register(people=2)
        Registration.objects.filter(pk=late.pk).update(expires_at=timezone.now() - timedelta(minutes=1))
        services.expire_due_registrations()
        services.confirm_registration(self.register(people=2, contact=self.kofi))
        late.refresh_from_db()
        with self.assertRaises(services.ProgramFull):
            services.confirm_registration(late, paystack_reference='PSK-L', tx=_tx(late.amount, late.reference))

    def test_register_endpoint_returns_full_code(self):
        self.make_fixtures(capacity=1)
        self.register(people=1)
        resp = self.client.post(
            reverse('mobile_api:program_register', args=[self.program.slug]),
            {'quantity': 1, 'consent': {'guidelines': True, 'cancellation_policy': True}}, content_type='application/json',
            **self.auth(self.kofi))
        self.assertEqual(resp.status_code, 409)
        self.assertEqual(resp.json()['code'], 'full')

    def test_program_detail_reports_seats_left(self):
        self.make_fixtures(capacity=3)
        self.register(people=2)
        resp = self.client.get(
            reverse('mobile_api:program_detail', args=[self.program.slug]), **self.auth(self.ama))
        self.assertEqual(resp.json()['seats_left'], 1)
        self.assertFalse(resp.json()['is_full'])
        self.assertEqual(resp.json()['venue_name'], 'Aburi Retreat House')
        self.assertIsNotNone(resp.json()['my_registration_reference'])


# ---------------------------------------------------------------------------
# Participants
# ---------------------------------------------------------------------------

@override_settings(STORAGES=_INMEM_STORAGE)
class ParticipantTests(_Fixtures, TestCase):
    def test_booker_is_participant_one_and_others_are_guests(self):
        self.make_fixtures()
        reg = self.register(people=3)
        people = list(reg.participants.all())
        self.assertEqual([p.position for p in people], [1, 2, 3])
        self.assertEqual(people[0].full_name, 'Ama Mensah')
        self.assertEqual(people[0].relationship, 'self')
        self.assertEqual(people[0].email, 'ama@example.com')
        self.assertEqual(people[1].full_name, 'Guest 2')
        self.assertEqual(people[2].code, f'{reg.reference}-3')

    def test_named_participants_are_kept(self):
        self.make_fixtures()
        reg = self.register(people=2, participants=[
            {}, {'full_name': 'Esi Mensah', 'age_group': 'child', 'relationship': 'child'}])
        esi = reg.participants.get(position=2)
        self.assertEqual(esi.full_name, 'Esi Mensah')
        self.assertEqual(esi.age_group, Participant.AgeGroup.CHILD)

    def test_codes_are_unique_across_registrations(self):
        self.make_fixtures()
        a = self.register(people=2)
        b = self.register(people=2, contact=self.kofi)
        codes = set(Participant.objects.values_list('code', flat=True))
        self.assertEqual(len(codes), 4)
        self.assertNotEqual(a.reference, b.reference)


# ---------------------------------------------------------------------------
# Expiry
# ---------------------------------------------------------------------------

@override_settings(STORAGES=_INMEM_STORAGE)
class ExpiryTests(_Fixtures, TestCase):
    def test_new_registration_is_held_for_24_hours(self):
        self.make_fixtures()
        before = timezone.now()
        reg = self.register()
        self.assertAlmostEqual(
            (reg.expires_at - before).total_seconds(), 24 * 3600, delta=60)

    def test_command_expires_overdue_and_releases_rooms(self):
        self.make_fixtures(beds_per_room=2)
        reg = self.register(people=4)
        fresh = self.register(people=1, contact=self.kofi)
        Registration.objects.filter(pk=reg.pk).update(expires_at=timezone.now() - timedelta(seconds=1))
        out = StringIO()
        call_command('expire_registrations', stdout=out)
        self.assertIn('Expired 1', out.getvalue())
        reg.refresh_from_db()
        fresh.refresh_from_db()
        self.assertEqual(reg.status, Registration.Status.EXPIRED)
        self.assertEqual(reg.rooms_reserved, 0)
        self.assertEqual(fresh.status, Registration.Status.PENDING)
        self.assertEqual(self.tier_counts(), (0, 1))

    def test_expiring_twice_releases_once(self):
        self.make_fixtures()
        reg = self.register(people=2)
        Registration.objects.filter(pk=reg.pk).update(expires_at=timezone.now() - timedelta(seconds=1))
        services.expire_due_registrations()
        services.expire_due_registrations()
        self.assertEqual(self.tier_counts(), (0, 0))

    def test_mine_endpoint_expires_lazily(self):
        self.make_fixtures()
        reg = self.register()
        Registration.objects.filter(pk=reg.pk).update(expires_at=timezone.now() - timedelta(seconds=1))
        resp = self.client.get(reverse('mobile_api:my_registrations') + '?when=past', **self.auth(self.ama))
        self.assertEqual(resp.json()['results'][0]['status'], 'expired')

    def test_initialize_refuses_expired_registration(self):
        self.make_fixtures()
        reg = self.register()
        Registration.objects.filter(pk=reg.pk).update(expires_at=timezone.now() - timedelta(seconds=1))
        resp = self.client.post(
            reverse('mobile_api:registration_initialize', args=[reg.reference]), **self.auth(self.ama))
        self.assertEqual(resp.status_code, 409)
        self.assertEqual(resp.json()['code'], 'expired')


# ---------------------------------------------------------------------------
# Paying for an expired registration (D-207)
# ---------------------------------------------------------------------------

@override_settings(STORAGES=_INMEM_STORAGE, PAYSTACK_SECRET_KEY=_SECRET)
class PaidAfterExpiryTests(_Fixtures, APITestCase):
    def setUp(self):
        self.make_fixtures(capacity=2, total_rooms=2)

    def expire(self, reg):
        Registration.objects.filter(pk=reg.pk).update(expires_at=timezone.now() - timedelta(seconds=1))
        services.expire_due_registrations()
        reg.refresh_from_db()

    def post_webhook(self, reference, tx):
        body = json.dumps({'event': 'charge.success', 'data': {**tx, 'reference': reference}}).encode()
        signature = hmac.new(_SECRET.encode(), body, hashlib.sha512).hexdigest()
        return self.client.generic('POST', '/api/webhook/paystack/', body,
                                   content_type='application/json', HTTP_X_PAYSTACK_SIGNATURE=signature)

    def test_expired_registration_is_confirmed_when_places_are_still_free(self):
        reg = self.register(people=2)
        self.expire(reg)
        self.assertEqual(self.tier_counts(), (0, 0))
        services.confirm_registration(reg, paystack_reference='PSK-E1', tx=_tx(reg.amount, reg.reference))
        reg.refresh_from_db()
        self.assertEqual(reg.status, Registration.Status.CONFIRMED)
        self.assertEqual(self.tier_counts(), (2, 0))
        self.assertEqual(reg.payment_issue, '')

    def test_expired_registration_with_places_taken_records_payment_for_staff(self):
        reg = self.register(people=2)
        self.expire(reg)
        services.confirm_registration(self.register(people=2, contact=self.kofi))
        with self.assertRaises(services.ProgramFull):
            services.confirm_registration(reg, paystack_reference='PSK-E2', tx=_tx(reg.amount, reg.reference))
        reg.refresh_from_db()
        self.assertEqual(reg.status, Registration.Status.EXPIRED)
        self.assertEqual(reg.payment_issue, Registration.PaymentIssue.PAID_AFTER_EXPIRY)
        self.assertEqual(reg.paystack_reference, 'PSK-E2')
        self.assertIsNotNone(reg.receipt_number)  # the money was received
        self.assertEqual(self.tier_counts(), (2, 0))  # no overbooking

    def test_webhook_for_expired_full_registration_records_and_returns_200(self):
        reg = self.register(people=2)
        self.expire(reg)
        services.confirm_registration(self.register(people=2, contact=self.kofi))
        with self.assertLogs('causes.services', level='ERROR'):
            resp = self.post_webhook('PSK-E3', _tx(reg.amount, reg.reference))
        self.assertEqual(resp.status_code, 200)
        reg.refresh_from_db()
        self.assertEqual(reg.status, Registration.Status.EXPIRED)
        self.assertEqual(reg.payment_issue, Registration.PaymentIssue.PAID_AFTER_EXPIRY)

    def test_app_verify_for_expired_full_registration_says_payment_recorded(self):
        reg = self.register(people=2)
        self.expire(reg)
        services.confirm_registration(self.register(people=2, contact=self.kofi))
        with patch('mobile_api.programs_api.verify_transaction', return_value=_tx(reg.amount, reg.reference)):
            resp = self.client.post(
                reverse('mobile_api:registration_verify', args=[reg.reference]),
                {'paystack_reference': 'PSK-E4'}, format='json', **self.auth(self.ama))
        self.assertEqual(resp.status_code, 409)
        self.assertTrue(resp.json()['payment_recorded'])
        self.assertEqual(resp.json()['code'], 'full')

    def test_payment_after_cancel_is_recorded_not_confirmed(self):
        reg = self.register(people=1)
        services.cancel_registration(reg)
        with self.assertRaises(services.RegistrationCancelled):
            services.confirm_registration(reg, paystack_reference='PSK-E5', tx=_tx(reg.amount, reg.reference))
        reg.refresh_from_db()
        self.assertEqual(reg.status, Registration.Status.CANCELLED)
        self.assertEqual(reg.payment_issue, Registration.PaymentIssue.PAID_AFTER_CANCEL)


# ---------------------------------------------------------------------------
# Webhook and verify still confirm exactly once
# ---------------------------------------------------------------------------

@override_settings(STORAGES=_INMEM_STORAGE, PAYSTACK_SECRET_KEY=_SECRET)
class ConfirmOnceTests(_Fixtures, APITestCase):
    def setUp(self):
        self.make_fixtures(beds_per_room=2)

    def post_webhook(self, reference, tx):
        body = json.dumps({'event': 'charge.success', 'data': {**tx, 'reference': reference}}).encode()
        signature = hmac.new(_SECRET.encode(), body, hashlib.sha512).hexdigest()
        return self.client.generic('POST', '/api/webhook/paystack/', body,
                                   content_type='application/json', HTTP_X_PAYSTACK_SIGNATURE=signature)

    def test_webhook_then_verify_confirms_once_with_one_receipt(self):
        reg = self.register(people=3)
        self.post_webhook('PSK-W1', _tx(reg.amount, reg.reference))
        reg.refresh_from_db()
        self.assertEqual(reg.status, Registration.Status.CONFIRMED)
        number = reg.receipt_number
        with patch('mobile_api.programs_api.verify_transaction', return_value=_tx(reg.amount, reg.reference)):
            resp = self.client.post(
                reverse('mobile_api:registration_verify', args=[reg.reference]),
                {'paystack_reference': 'PSK-W1'}, format='json', **self.auth(self.ama))
        self.assertEqual(resp.json()['status'], 'already_confirmed')
        reg.refresh_from_db()
        self.assertEqual(reg.receipt_number, number)
        self.assertEqual(self.tier_counts(), (2, 0))
        self.assertEqual(ReceiptCounter.objects.get().last, 1)

    def test_verify_then_webhook_confirms_once(self):
        reg = self.register(people=2)
        with patch('mobile_api.programs_api.verify_transaction', return_value=_tx(reg.amount, reg.reference)):
            resp = self.client.post(
                reverse('mobile_api:registration_verify', args=[reg.reference]),
                {'paystack_reference': 'PSK-W2'}, format='json', **self.auth(self.ama))
        self.assertEqual(resp.json()['status'], 'confirmed')
        self.post_webhook('PSK-W2', _tx(reg.amount, reg.reference))
        self.assertEqual(self.tier_counts(), (1, 0))
        self.assertEqual(ReceiptCounter.objects.get().last, 1)

    def test_payment_details_are_recorded_from_the_transaction(self):
        reg = self.register(people=1)
        self.post_webhook('PSK-W3', _tx(reg.amount, reg.reference, channel='card', last4='4081'))
        reg.refresh_from_db()
        self.assertEqual(reg.payment_channel, 'card')
        self.assertEqual(reg.card_last4, '4081')
        self.assertEqual(reg.amount_paid, reg.amount)
        self.assertEqual(reg.paid_at.year, 2026)

    def test_one_paystack_reference_cannot_pay_two_registrations(self):
        first = self.register(people=1)
        second = self.register(people=1, contact=self.ama)
        self.post_webhook('PSK-W4', _tx(first.amount, first.reference))
        with patch('mobile_api.programs_api.verify_transaction', return_value=_tx(second.amount)):
            resp = self.client.post(
                reverse('mobile_api:registration_verify', args=[second.reference]),
                {'paystack_reference': 'PSK-W4'}, format='json', **self.auth(self.ama))
        self.assertEqual(resp.status_code, 400)
        second.refresh_from_db()
        self.assertEqual(second.status, Registration.Status.PENDING)


# ---------------------------------------------------------------------------
# Receipts (D-201)
# ---------------------------------------------------------------------------

@override_settings(STORAGES=_INMEM_STORAGE)
class ReceiptTests(_Fixtures, APITestCase):
    def setUp(self):
        self.make_fixtures()

    def test_receipt_numbers_are_sequential_per_year(self):
        self.assertEqual(services.next_receipt_number(2026), 'R-2026-00001')
        self.assertEqual(services.next_receipt_number(2026), 'R-2026-00002')
        self.assertEqual(services.next_receipt_number(2027), 'R-2027-00001')
        self.assertEqual(services.format_receipt_number(2026, 123456), 'R-2026-123456')

    def test_paid_registrations_get_consecutive_receipts(self):
        a = self.register()
        b = self.register(contact=self.kofi)
        services.confirm_registration(a, paystack_reference='PSK-R1', tx=_tx(a.amount, a.reference))
        services.confirm_registration(b, paystack_reference='PSK-R2', tx=_tx(b.amount, b.reference))
        a.refresh_from_db()
        b.refresh_from_db()
        self.assertEqual(a.receipt_number, 'R-2026-00001')
        self.assertEqual(b.receipt_number, 'R-2026-00002')

    def test_free_registration_has_no_receipt(self):
        self.program.requires_payment = False
        self.program.save()
        reg = self.register(tier=None)
        services.confirm_registration(reg)
        reg.refresh_from_db()
        self.assertIsNone(reg.receipt_number)

    def test_receipt_pdf_for_owner_only(self):
        reg = self.register()
        services.confirm_registration(reg, paystack_reference='PSK-R3', tx=_tx(reg.amount, reg.reference))
        url = reverse('mobile_api:registration_receipt_pdf', args=[reg.reference])
        resp = self.client.get(url, **self.auth(self.ama))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp['Content-Type'], 'application/pdf')
        self.assertTrue(resp.content.startswith(b'%PDF'))
        self.assertEqual(self.client.get(url, **self.auth(self.kofi)).status_code, 404)

    def test_receipt_pdf_404_when_unpaid(self):
        reg = self.register()
        url = reverse('mobile_api:registration_receipt_pdf', args=[reg.reference])
        self.assertEqual(self.client.get(url, **self.auth(self.ama)).status_code, 404)

    def test_price_lines_snapshot(self):
        reg = self.register(people=2)
        labels = [(line['label'], line['quantity'], Decimal(line['amount'])) for line in reg.price_lines]
        self.assertEqual(labels, [('Programme fee', 2, Decimal('1000')), ('Twin room', 2, Decimal('200'))])
        self.assertEqual(reg.amount, Decimal('1200'))


# ---------------------------------------------------------------------------
# Cancelling (D-12)
# ---------------------------------------------------------------------------

@override_settings(STORAGES=_INMEM_STORAGE)
class CancelTests(_Fixtures, APITestCase):
    def setUp(self):
        self.make_fixtures(beds_per_room=2)

    def paid(self, people=2):
        reg = self.register(people=people)
        services.confirm_registration(reg, paystack_reference=f'PSK-C{reg.pk}', tx=_tx(reg.amount, reg.reference))
        reg.refresh_from_db()
        return reg

    def cancel(self, reg, contact=None):
        return self.client.post(
            reverse('mobile_api:registration_cancel', args=[reg.reference]), **self.auth(contact or self.ama))

    def test_unpaid_registration_can_always_be_cancelled_and_releases_hold(self):
        reg = self.register(people=3)
        self.assertEqual(self.tier_counts(), (0, 2))
        resp = self.cancel(reg)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()['status'], 'cancelled')
        self.assertEqual(self.tier_counts(), (0, 0))

    def test_paid_cancel_allowed_before_free_cancellation_date(self):
        self.program.free_cancellation_until = timezone.now() + timedelta(days=2)
        self.program.save()
        reg = self.paid()
        self.assertEqual(services.cancel_rule(reg), 'allowed')
        resp = self.cancel(reg)
        self.assertEqual(resp.status_code, 200)
        reg.refresh_from_db()
        self.assertEqual(reg.payment_issue, Registration.PaymentIssue.REFUND_DUE)
        self.assertEqual(self.tier_counts(), (0, 0))

    def test_paid_cancel_after_free_cancellation_date_says_contact_centre(self):
        self.program.free_cancellation_until = timezone.now() - timedelta(minutes=1)
        self.program.save()
        reg = self.paid()
        resp = self.cancel(reg)
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(resp.json()['code'], 'contact_centre')
        reg.refresh_from_db()
        self.assertEqual(reg.status, Registration.Status.CONFIRMED)
        self.assertEqual(self.tier_counts(), (1, 0))

    def test_paid_cancel_without_a_free_cancellation_date_says_contact_centre(self):
        reg = self.paid()
        self.assertEqual(services.cancel_rule(reg), 'contact_centre')

    def test_cannot_cancel_after_the_programme_starts(self):
        self.program.starts_on = date.today() - timedelta(days=1)
        self.program.save()
        reg = self.register()
        self.assertEqual(services.cancel_rule(reg), 'closed')

    def test_someone_else_cannot_cancel(self):
        reg = self.register()
        self.assertEqual(self.cancel(reg, contact=self.kofi).status_code, 404)

    def test_staff_cancel_releases_confirmed_rooms(self):
        reg = self.paid(people=4)
        self.assertEqual(self.tier_counts(), (2, 0))
        services.cancel_registration(reg, by_staff=True)
        self.assertEqual(self.tier_counts(), (0, 0))


# ---------------------------------------------------------------------------
# My registrations and detail (7.25–7.28)
# ---------------------------------------------------------------------------

@override_settings(STORAGES=_INMEM_STORAGE)
class MyRegistrationsTests(_Fixtures, APITestCase):
    def setUp(self):
        self.make_fixtures()
        self.past_program = Program.objects.create(
            title='Awareness Foundations Day', year=2026, audience=Program.Audience.MEMBERS,
            is_published=True, starts_on=date(2026, 6, 2), ends_on=date(2026, 6, 2))

    def test_upcoming_and_past_split_with_counts(self):
        upcoming = self.register(people=2)
        old = services.create_registration(self.past_program, self.ama)
        services.confirm_registration(old)
        url = reverse('mobile_api:my_registrations')
        up = self.client.get(url + '?when=upcoming', **self.auth(self.ama)).json()
        past = self.client.get(url + '?when=past', **self.auth(self.ama)).json()
        self.assertEqual(up['counts'], {'upcoming': 1, 'past': 1})
        self.assertEqual(up['results'][0]['reference'], upcoming.reference)
        self.assertEqual(up['results'][0]['program']['venue_name'], 'Aburi Retreat House')
        self.assertEqual(past['results'][0]['reference'], old.reference)

    def test_without_when_keeps_the_old_shape(self):
        self.register()
        resp = self.client.get(reverse('mobile_api:my_registrations'), **self.auth(self.ama)).json()
        self.assertIn('program_title', resp['results'][0])

    def test_detail_has_participants_rooms_lines_payment_and_receipt(self):
        reg = self.register(people=2)
        services.confirm_registration(reg, paystack_reference='PSK-D1', tx=_tx(reg.amount, reg.reference))
        data = self.client.get(
            reverse('mobile_api:registration_detail', args=[reg.reference]), **self.auth(self.ama)).json()
        self.assertEqual(len(data['participants']), 2)
        self.assertEqual(data['participants'][0]['code'], f'{reg.reference}-1')
        self.assertEqual(data['rooms']['count'], 2)
        self.assertEqual(data['payment']['method'], 'Mobile money ••• 0824')
        self.assertEqual(data['receipt']['number'], 'R-2026-00001')
        self.assertEqual(data['program']['latitude'], '5.848000')
        self.assertEqual(data['cancel_rule'], 'contact_centre')

    def test_detail_of_someone_elses_registration_is_404(self):
        reg = self.register()
        resp = self.client.get(
            reverse('mobile_api:registration_detail', args=[reg.reference]), **self.auth(self.kofi))
        self.assertEqual(resp.status_code, 404)
