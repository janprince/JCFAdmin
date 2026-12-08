"""The in-app checkout (designs 7.17–7.22): initialize with a channel and a
callback URL, the polled status endpoint, the public return page, failure
reasons from Paystack and the "your place is confirmed" notice (sent once).

Payment rules these must keep: one Paystack reference per payment; the
registration comes from the transaction's metadata; the webhook confirms
on its own; a late payment is recorded and flagged, never overbooked."""
from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APITestCase

from causes import paystack
from engagement.models import Notification
from programs.models import Registration
from programs.services import confirm_registration, notify_registration_confirmed

from .test_payment_integrity import _INMEM_STORAGE, _SECRET, _Fixtures, _tx

INIT = 'mobile_api.programs_api.initialize_transaction'
VERIFY = 'mobile_api.programs_api.verify_transaction'


def _failing(status='failed', gateway_response='Declined', channel='card'):
    """A verify_transaction stand-in for an unsuccessful attempt."""
    def fake(reference, failure=None):
        if failure is not None:
            failure.update({'status': status, 'gateway_response': gateway_response,
                            'channel': channel})
        return None
    return fake


class _CheckoutFixtures(_Fixtures):
    def held(self, amount=1000, reference='PSK-C1'):
        reg = self.make_registration(amount=amount)
        reg.expires_at = timezone.now() + timedelta(hours=24)
        reg.paystack_reference = reference
        reg.save(update_fields=['expires_at', 'paystack_reference'])
        return reg

    def status(self, reg):
        return self.client.get(
            reverse('mobile_api:registration_payment_status', args=[reg.reference]),
            **self.auth(self.member),
        )


@override_settings(STORAGES=_INMEM_STORAGE, PAYSTACK_SECRET_KEY=_SECRET, PAYMENT_RETURN_URL='')
class InitializeChannelTests(_CheckoutFixtures, APITestCase):
    def setUp(self):
        self.make_fixtures()

    def initialize(self, reg, data):
        with patch(INIT, return_value={'authorization_url': 'https://checkout.paystack.com/x',
                                       'reference': 'PSK-NEW'}) as init:
            resp = self.client.post(
                reverse('mobile_api:registration_initialize', args=[reg.reference]),
                data, format='json', **self.auth(self.member),
            )
        return resp, init

    def test_channel_becomes_paystack_channels(self):
        reg = self.held()
        resp, init = self.initialize(reg, {'channel': 'mobile_money'})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(init.call_args.kwargs['channels'], ['mobile_money'])
        self.assertEqual(init.call_args.kwargs['metadata'],
                         {'registration_reference': reg.reference})

    def test_card_channel(self):
        resp, init = self.initialize(self.held(), {'channel': 'card'})
        self.assertEqual(init.call_args.kwargs['channels'], ['card'])

    def test_no_channel_offers_every_method(self):
        resp, init = self.initialize(self.held(), {})
        self.assertEqual(resp.status_code, 200)
        self.assertIsNone(init.call_args.kwargs['channels'])

    def test_unknown_channel_is_refused_before_paystack(self):
        resp, init = self.initialize(self.held(), {'channel': 'bitcoin'})
        self.assertEqual(resp.status_code, 400)
        init.assert_not_called()

    def test_callback_url_is_the_return_page_and_is_returned(self):
        resp, init = self.initialize(self.held(), {'channel': 'card'})
        callback = init.call_args.kwargs['callback_url']
        self.assertTrue(callback.endswith(reverse('mobile_api:payment_return')))
        self.assertEqual(resp.data['callback_url'], callback)

    @override_settings(PAYMENT_RETURN_URL='https://api.example.org/return/')
    def test_configured_return_url_wins(self):
        resp, init = self.initialize(self.held(), {'channel': 'card'})
        self.assertEqual(init.call_args.kwargs['callback_url'], 'https://api.example.org/return/')

    def test_new_attempt_replaces_reference_and_forgets_failure(self):
        reg = self.held()
        Registration.objects.filter(pk=reg.pk).update(
            payment_failure_status='failed', payment_failure_reason='Declined',
            payment_checked_at=timezone.now())
        self.initialize(reg, {'channel': 'card'})
        reg.refresh_from_db()
        self.assertEqual(reg.paystack_reference, 'PSK-NEW')
        self.assertEqual(reg.payment_method_requested, 'card')
        self.assertEqual(reg.payment_failure_status, '')
        self.assertEqual(reg.payment_failure_reason, '')
        self.assertIsNone(reg.payment_checked_at)


class PaystackChannelsPayloadTests(TestCase):
    @override_settings(PAYSTACK_SECRET_KEY=_SECRET)
    def test_channels_and_callback_reach_paystack(self):
        with patch('causes.paystack.requests.post') as post:
            post.return_value.json.return_value = {'status': True, 'data': {'reference': 'r'}}
            paystack.initialize_transaction(
                'a@example.com', 1000, callback_url='https://x/return/',
                channels=['mobile_money', 'nonsense'])
        payload = post.call_args.kwargs['json']
        self.assertEqual(payload['channels'], ['mobile_money'])
        self.assertEqual(payload['callback_url'], 'https://x/return/')

    @override_settings(PAYSTACK_SECRET_KEY=_SECRET)
    def test_verify_reports_gateway_response_on_failure(self):
        with patch('causes.paystack.requests.get') as get:
            get.return_value.json.return_value = {'status': True, 'data': {
                'status': 'failed', 'gateway_response': 'Declined', 'channel': 'card'}}
            failure = {}
            self.assertIsNone(paystack.verify_transaction('r', failure=failure))
        self.assertEqual(failure, {'status': 'failed', 'gateway_response': 'Declined', 'channel': 'card'})


@override_settings(STORAGES=_INMEM_STORAGE, PAYSTACK_SECRET_KEY=_SECRET)
class StatusEndpointTests(_CheckoutFixtures, APITestCase):
    def setUp(self):
        self.make_fixtures()

    def test_pending_while_paystack_has_no_answer(self):
        reg = self.held()
        with patch(VERIFY, side_effect=_failing(status='ongoing', gateway_response='')):
            resp = self.status(reg)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data['state'], 'pending')
        self.assertTrue(resp.data['hold_active'])
        self.assertIsNotNone(resp.data['expires_at'])

    def test_abandoned_is_not_a_failure(self):
        reg = self.held()
        with patch(VERIFY, side_effect=_failing(status='abandoned', gateway_response='')):
            resp = self.status(reg)
        self.assertEqual(resp.data['state'], 'pending')

    def test_success_confirms_through_the_webhook_path(self):
        reg = self.held()
        with patch(VERIFY, return_value=_tx(1000, registration_reference=reg.reference)):
            resp = self.status(reg)
        self.assertEqual(resp.data['state'], 'confirmed')
        self.assertTrue(resp.data['receipt_number'])
        self.assertIsNotNone(resp.data['payment'])
        reg.refresh_from_db()
        self.assertEqual(reg.status, Registration.Status.CONFIRMED)

    def test_failed_card_records_reason_and_no_money_taken(self):
        reg = self.held()
        with patch(VERIFY, side_effect=_failing('failed', 'Declined', 'card')):
            resp = self.status(reg)
        self.assertEqual(resp.data['state'], 'failed')
        self.assertEqual(resp.data['failure_message'], 'Declined')
        self.assertTrue(resp.data['no_money_taken'])
        reg.refresh_from_db()
        self.assertEqual(reg.payment_failure_reason, 'Declined')

    def test_failed_mobile_money_never_claims_no_money_taken(self):
        reg = self.held()
        with patch(VERIFY, side_effect=_failing('failed', 'Timed out', 'mobile_money')):
            resp = self.status(reg)
        self.assertEqual(resp.data['state'], 'failed')
        self.assertFalse(resp.data['no_money_taken'])

    def test_expired_hold_reports_expired(self):
        reg = self.held()
        Registration.objects.filter(pk=reg.pk).update(expires_at=timezone.now() - timedelta(minutes=1))
        with patch(VERIFY, side_effect=_failing(status='abandoned', gateway_response='')):
            resp = self.status(reg)
        self.assertEqual(resp.data['state'], 'expired')

    def test_late_payment_is_recorded_and_flagged_not_overbooked(self):
        self.retreat.capacity = 1
        self.retreat.save(update_fields=['capacity'])
        reg = self.held()
        Registration.objects.filter(pk=reg.pk).update(
            status=Registration.Status.EXPIRED, expires_at=timezone.now() - timedelta(hours=1))
        other = self.make_registration(contact=self.other)
        confirm_registration(other)
        with patch(VERIFY, return_value=_tx(1000, registration_reference=reg.reference)):
            resp = self.status(reg)
        self.assertEqual(resp.data['state'], 'paid_not_confirmed')
        reg.refresh_from_db()
        self.assertTrue(reg.receipt_number)
        self.assertEqual(reg.payment_issue, Registration.PaymentIssue.PAID_AFTER_EXPIRY)

    def test_paystack_is_asked_at_most_once_per_interval(self):
        reg = self.held()
        with patch(VERIFY, side_effect=_failing(status='ongoing', gateway_response='')) as verify:
            self.status(reg)
            self.status(reg)
            self.status(reg)
        self.assertEqual(verify.call_count, 1)

    def test_payment_for_another_registration_is_not_confirmed(self):
        reg = self.held()
        with patch(VERIFY, return_value=_tx(1000, registration_reference='JCF-2026-99999')):
            resp = self.status(reg)
        self.assertEqual(resp.data['state'], 'pending')

    def test_confirmed_does_not_call_paystack(self):
        reg = self.held()
        confirm_registration(reg, paystack_reference='PSK-C1',
                             tx=_tx(1000, registration_reference=reg.reference))
        with patch(VERIFY) as verify:
            resp = self.status(reg)
        verify.assert_not_called()
        self.assertEqual(resp.data['state'], 'confirmed')

    def test_status_is_the_owners_only(self):
        reg = self.held()
        resp = self.client.get(
            reverse('mobile_api:registration_payment_status', args=[reg.reference]),
            **self.auth(self.other))
        self.assertEqual(resp.status_code, 404)

    def test_verify_records_failure_reason(self):
        reg = self.held()
        with patch(VERIFY, side_effect=_failing('failed', 'Insufficient funds', 'card')):
            resp = self.client.post(
                reverse('mobile_api:registration_verify', args=[reg.reference]),
                {}, format='json', **self.auth(self.member))
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.data['payment_status']['state'], 'failed')
        reg.refresh_from_db()
        self.assertEqual(reg.payment_failure_reason, 'Insufficient funds')


class ReturnPageTests(TestCase):
    def test_public_and_confirms_nothing(self):
        resp = self.client.get(reverse('mobile_api:payment_return') + '?trxref=x&reference=x')
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b'return to the', resp.content)


@override_settings(STORAGES=_INMEM_STORAGE, PAYSTACK_SECRET_KEY=_SECRET)
class ConfirmationNoticeTests(_CheckoutFixtures, TestCase):
    def setUp(self):
        self.make_fixtures()

    def test_paid_confirmation_notifies_once(self):
        reg = self.held()
        tx = _tx(1000, registration_reference=reg.reference)
        with patch('engagement.push.send_push') as push, \
                self.captureOnCommitCallbacks(execute=True):
            confirm_registration(reg, paystack_reference='PSK-C1', tx=tx)
        with patch('engagement.push.send_push') as push_again, \
                self.captureOnCommitCallbacks(execute=True):
            confirm_registration(reg, paystack_reference='PSK-C1', tx=tx)  # webhook after app
        self.assertEqual(push.call_count, 1)
        push_again.assert_not_called()
        self.assertEqual(Notification.objects.filter(
            contact=self.member, data__type='program_registration_confirmed').count(), 1)
        self.assertFalse(notify_registration_confirmed(reg.pk))

    def test_free_confirmation_sends_nothing(self):
        reg = self.make_registration(amount=0)
        with self.captureOnCommitCallbacks(execute=True):
            confirm_registration(reg)
        self.assertFalse(Notification.objects.filter(
            data__type='program_registration_confirmed').exists())

    def test_no_double_confirm(self):
        reg = self.held()
        tx = _tx(1000, registration_reference=reg.reference)
        confirm_registration(reg, paystack_reference='PSK-C1', tx=tx)
        confirm_registration(reg, paystack_reference='PSK-C1', tx=tx)
        self.tier.refresh_from_db()
        self.assertEqual(self.tier.rooms_confirmed, 1)
        reg.refresh_from_db()
        receipt = reg.receipt_number
        confirm_registration(reg, paystack_reference='PSK-C1', tx=tx)
        reg.refresh_from_db()
        self.assertEqual(reg.receipt_number, receipt)
