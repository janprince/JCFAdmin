"""Payment integrity: one record per Paystack payment, recorded as the right thing.

Covers the three bugs fixed together:
1. the webhook recorded programme registration fees as donations (and never
   confirmed the registration);
2. the app and the webhook could record one payment twice;
3. the cause (and the member) were taken from whoever called verify, not from
   the transaction.
"""
import hashlib
import hmac
import json
from unittest.mock import patch

from django.db import IntegrityError, transaction
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APITestCase

from causes import services
from causes.models import Cause, Donation
from members.models import Contact
from programs.models import AccommodationTier, Program, Registration
from programs.services import confirm_registration

from .models import MobileToken

_INMEM_STORAGE = {
    'default': {'BACKEND': 'django.core.files.storage.InMemoryStorage'},
    'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
}
_SECRET = 'sk_test_integrity'
WEBHOOK_URL = '/api/webhook/paystack/'


def _tx(amount_ghs, email='donor@example.com', **metadata):
    return {
        'amount': int(amount_ghs * 100),
        'currency': 'GHS',
        'customer': {'email': email, 'first_name': 'Ama'},
        'paid_at': None,
        'metadata': metadata or '',
    }


class _Fixtures:
    def make_fixtures(self):
        self.cause_a = Cause.objects.create(
            title='Retreat House', description='d', content='c', goal_amount=1000, is_active=True,
        )
        self.cause_b = Cause.objects.create(
            title='Children', description='d', content='c', goal_amount=1000, is_active=True,
        )
        self.member = Contact.objects.create(
            full_name='Ama Owusu', phone='+233200000070',
            email='ama@example.com', is_active=True, is_member=True,
        )
        self.other = Contact.objects.create(
            full_name='Kofi Mensah', phone='+233200000071',
            email='kofi@example.com', is_active=True, is_member=True,
        )
        self.retreat = Program.objects.create(
            title='Retreat', year=2026, audience=Program.Audience.MEMBERS,
            requires_payment=True, is_published=True,
        )
        self.tier = AccommodationTier.objects.create(
            program=self.retreat, name='Lodge', price_per_person=1000,
            total_rooms=5, rooms_confirmed=0,
        )

    def make_registration(self, amount=1000, contact=None):
        reg = Registration.objects.create(
            program=self.retreat, contact=contact or self.member, quantity=1,
            accommodation_tier=self.tier, amount=amount, currency='GHS',
        )
        reg.assign_reference()
        return reg

    def auth(self, contact):
        token = MobileToken.issue(contact)
        return {'HTTP_AUTHORIZATION': f'Bearer {token.access_token}'}


@override_settings(STORAGES=_INMEM_STORAGE, PAYSTACK_SECRET_KEY=_SECRET)
class WebhookTests(_Fixtures, APITestCase):
    def setUp(self):
        self.make_fixtures()

    def post_webhook(self, reference, tx):
        body = json.dumps({'event': 'charge.success', 'data': {**tx, 'reference': reference}}).encode()
        signature = hmac.new(_SECRET.encode(), body, hashlib.sha512).hexdigest()
        return self.client.generic(
            'POST', WEBHOOK_URL, body, content_type='application/json',
            HTTP_X_PAYSTACK_SIGNATURE=signature,
        )

    def test_registration_payment_confirms_registration_not_a_donation(self):
        reg = self.make_registration(amount=1000)
        resp = self.post_webhook('PSK-R1', _tx(1000, registration_reference=reg.reference))
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(Donation.objects.exists())
        reg.refresh_from_db()
        self.assertEqual(reg.status, Registration.Status.CONFIRMED)
        self.assertEqual(reg.paystack_reference, 'PSK-R1')
        self.tier.refresh_from_db()
        self.assertEqual(self.tier.rooms_confirmed, 1)

    def test_registration_found_by_stored_reference_without_metadata(self):
        reg = self.make_registration()
        reg.paystack_reference = 'PSK-R2'
        reg.save(update_fields=['paystack_reference'])
        self.post_webhook('PSK-R2', _tx(1000))
        self.assertFalse(Donation.objects.exists())
        reg.refresh_from_db()
        self.assertEqual(reg.status, Registration.Status.CONFIRMED)

    def test_underpaid_registration_stays_pending(self):
        reg = self.make_registration(amount=1000)
        with self.assertLogs('causes.services', level='ERROR'):
            self.post_webhook('PSK-R3', _tx(500, registration_reference=reg.reference))
        reg.refresh_from_db()
        self.assertEqual(reg.status, Registration.Status.PENDING)
        self.assertFalse(Donation.objects.exists())

    def test_webhook_then_app_confirm_counts_room_once(self):
        reg = self.make_registration()
        self.post_webhook('PSK-R4', _tx(1000, registration_reference=reg.reference))
        with patch('mobile_api.programs_api.verify_transaction',
                   return_value=_tx(1000, registration_reference=reg.reference)):
            resp = self.client.post(
                reverse('mobile_api:registration_verify', args=[reg.reference]),
                {'paystack_reference': 'PSK-R4'}, **self.auth(self.member), format='json',
            )
        self.assertEqual(resp.data['status'], 'already_confirmed')
        self.tier.refresh_from_db()
        self.assertEqual(self.tier.rooms_confirmed, 1)

    def test_donation_uses_cause_and_member_stored_on_transaction(self):
        self.post_webhook('PSK-D1', _tx(200, cause_id=self.cause_a.id, contact_id=self.member.id))
        d = Donation.objects.get(paystack_reference='PSK-D1')
        self.assertEqual(d.cause, self.cause_a)
        self.assertEqual(d.contact, self.member)
        self.assertEqual(str(d.amount), '200.00')

    def test_webhook_and_app_verify_record_one_donation(self):
        tx = _tx(200, cause_id=self.cause_a.id)
        self.post_webhook('PSK-D2', tx)
        with patch('mobile_api.payments.verify_transaction', return_value=tx):
            resp = self.client.post(reverse('mobile_api:donation_verify'), {'reference': 'PSK-D2'})
        self.assertEqual(resp.data['status'], 'already_processed')
        self.assertEqual(Donation.objects.filter(paystack_reference='PSK-D2').count(), 1)

    def test_bad_signature_is_rejected(self):
        resp = self.client.generic(
            'POST', WEBHOOK_URL, b'{}', content_type='application/json',
            HTTP_X_PAYSTACK_SIGNATURE='nope',
        )
        self.assertEqual(resp.status_code, 400)


@override_settings(STORAGES=_INMEM_STORAGE)
class AppDonationTests(_Fixtures, APITestCase):
    def setUp(self):
        self.make_fixtures()

    def verify(self, tx, data, **extra):
        with patch('mobile_api.payments.verify_transaction', return_value=tx):
            return self.client.post(reverse('mobile_api:donation_verify'), data, **extra)

    def test_initialize_stores_cause_and_member_on_transaction(self):
        with patch('mobile_api.payments.initialize_transaction',
                   return_value={'authorization_url': 'u', 'reference': 'r'}) as init:
            resp = self.client.post(
                reverse('mobile_api:donation_initialize'),
                {'amount': '200', 'cause_id': self.cause_a.id}, format='json',
                **self.auth(self.member),
            )
        self.assertEqual(resp.status_code, 200)
        metadata = init.call_args.kwargs['metadata']
        self.assertEqual(metadata['cause_id'], self.cause_a.id)
        self.assertEqual(metadata['contact_id'], self.member.id)

    def test_initialize_rejects_unknown_cause(self):
        resp = self.client.post(
            reverse('mobile_api:donation_initialize'),
            {'amount': '200', 'email': 'a@b.com', 'cause_id': 99999}, format='json',
        )
        self.assertEqual(resp.status_code, 400)
        self.assertFalse(Donation.objects.exists())

    def test_cause_on_transaction_beats_cause_sent_at_verify(self):
        resp = self.verify(_tx(200, cause_id=self.cause_a.id),
                           {'reference': 'PSK-A1', 'cause_id': self.cause_b.id})
        self.assertEqual(resp.status_code, 201)
        self.assertEqual(Donation.objects.get(paystack_reference='PSK-A1').cause, self.cause_a)

    def test_cause_sent_at_verify_used_when_transaction_has_none(self):
        self.verify(_tx(200), {'reference': 'PSK-A2', 'cause_id': self.cause_b.id})
        self.assertEqual(Donation.objects.get(paystack_reference='PSK-A2').cause, self.cause_b)

    def test_member_on_transaction_is_attributed(self):
        self.verify(_tx(200, contact_id=self.member.id), {'reference': 'PSK-A3'})
        self.assertEqual(Donation.objects.get(paystack_reference='PSK-A3').contact, self.member)

    def test_signed_in_member_cannot_claim_someone_elses_payment(self):
        self.verify(_tx(200, email='stranger@example.com'), {'reference': 'PSK-A4'},
                    **self.auth(self.other))
        self.assertIsNone(Donation.objects.get(paystack_reference='PSK-A4').contact)

    def test_signed_in_member_paying_with_own_email_is_attributed(self):
        self.verify(_tx(200, email='Kofi@Example.com'), {'reference': 'PSK-A5'},
                    **self.auth(self.other))
        self.assertEqual(Donation.objects.get(paystack_reference='PSK-A5').contact, self.other)

    def test_registration_reference_is_refused(self):
        reg = self.make_registration()
        reg.paystack_reference = 'PSK-A6'
        reg.save(update_fields=['paystack_reference'])
        resp = self.verify(_tx(1000), {'reference': 'PSK-A6'})
        self.assertEqual(resp.status_code, 400)
        self.assertFalse(Donation.objects.exists())

    def test_registration_payment_by_metadata_is_refused(self):
        reg = self.make_registration()
        resp = self.verify(_tx(1000, registration_reference=reg.reference), {'reference': 'PSK-A7'})
        self.assertEqual(resp.status_code, 400)
        self.assertFalse(Donation.objects.exists())

    def test_anonymous_flag_string_false_is_false(self):
        self.verify(_tx(200), {'reference': 'PSK-A8', 'is_anonymous': 'false'})
        self.assertFalse(Donation.objects.get(paystack_reference='PSK-A8').is_anonymous)


@override_settings(STORAGES=_INMEM_STORAGE)
class WebsiteVerifyTests(_Fixtures, APITestCase):
    def setUp(self):
        self.make_fixtures()

    def test_website_verify_refuses_registration_payment(self):
        reg = self.make_registration()
        with patch('causes.paystack.verify_transaction',
                   return_value=_tx(1000, registration_reference=reg.reference)):
            resp = self.client.post('/api/donations/verify/', {'reference': 'PSK-W1'})
        self.assertEqual(resp.status_code, 400)
        self.assertFalse(Donation.objects.exists())

    def test_website_verify_records_once(self):
        with patch('causes.paystack.verify_transaction', return_value=_tx(80)):
            first = self.client.post('/api/donations/verify/', {'reference': 'PSK-W2', 'cause_id': self.cause_b.id})
            second = self.client.post('/api/donations/verify/', {'reference': 'PSK-W2'})
        self.assertEqual(first.status_code, 201)
        self.assertEqual(second.data['status'], 'already_processed')
        d = Donation.objects.get(paystack_reference='PSK-W2')
        self.assertEqual(d.cause, self.cause_b)


@override_settings(STORAGES=_INMEM_STORAGE)
class RegistrationVerifyTests(_Fixtures, APITestCase):
    def setUp(self):
        self.make_fixtures()

    def confirm(self, reg, reference, tx):
        with patch('mobile_api.programs_api.verify_transaction', return_value=tx):
            return self.client.post(
                reverse('mobile_api:registration_verify', args=[reg.reference]),
                {'paystack_reference': reference}, **self.auth(reg.contact), format='json',
            )

    def test_payment_already_recorded_as_gift_cannot_confirm(self):
        Donation.objects.create(
            donor_name='x', amount=5000, method=Donation.Method.ONLINE,
            paystack_reference='PSK-G1', donated_at=timezone.now(),
        )
        resp = self.confirm(self.make_registration(), 'PSK-G1', _tx(5000))
        self.assertEqual(resp.status_code, 400)

    def test_payment_for_another_registration_cannot_confirm(self):
        mine = self.make_registration()
        theirs = self.make_registration(contact=self.other)
        resp = self.confirm(mine, 'PSK-G2', _tx(1000, registration_reference=theirs.reference))
        self.assertEqual(resp.status_code, 400)
        mine.refresh_from_db()
        self.assertEqual(mine.status, Registration.Status.PENDING)


@override_settings(STORAGES=_INMEM_STORAGE)
class ConstraintTests(_Fixtures, TestCase):
    def setUp(self):
        self.make_fixtures()

    def test_database_refuses_second_donation_for_one_reference(self):
        Donation.objects.create(donor_name='a', amount=1, method=Donation.Method.ONLINE,
                                paystack_reference='PSK-C1', donated_at=timezone.now())
        with self.assertRaises(IntegrityError), transaction.atomic():
            Donation.objects.create(donor_name='b', amount=1, method=Donation.Method.ONLINE,
                                    paystack_reference='PSK-C1', donated_at=timezone.now())

    def test_cash_gifts_without_reference_are_unaffected(self):
        for _ in range(2):
            Donation.objects.create(donor_name='c', amount=1, method=Donation.Method.CASH,
                                    donated_at=timezone.now())
        self.assertEqual(Donation.objects.count(), 2)

    def test_record_returns_existing_when_insert_loses_the_race(self):
        winner = Donation.objects.create(donor_name='w', amount=1, method=Donation.Method.ONLINE,
                                         paystack_reference='PSK-C2', donated_at=timezone.now())
        real_filter = Donation.objects.filter
        calls = {'n': 0}

        def first_check_misses(*args, **kwargs):
            calls['n'] += 1
            qs = real_filter(*args, **kwargs)
            return qs.none() if calls['n'] == 1 else qs

        with patch.object(Donation.objects, 'filter', side_effect=first_check_misses):
            donation, created = services.record_paystack_donation(_tx(1), 'PSK-C2')
        self.assertFalse(created)
        self.assertEqual(donation.pk, winner.pk)

    def test_confirming_twice_allocates_one_room(self):
        reg = self.make_registration()
        confirm_registration(reg, paystack_reference='PSK-C3')
        stale = Registration.objects.get(pk=reg.pk)
        stale.status = Registration.Status.PENDING  # a caller holding an old copy
        confirm_registration(stale, paystack_reference='PSK-C3')
        self.tier.refresh_from_db()
        self.assertEqual(self.tier.rooms_confirmed, 1)
