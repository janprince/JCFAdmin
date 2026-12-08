"""Monthly partnerships (design 18.12–18.16): card-only set-up, the
subscription started from the first gift, subscription webhooks recorded
once, change / pause / resume / cancel, and failed invoices.

Written with the section 18 build; NOT run yet. Run with
`python manage.py test mobile_api.test_monthly_giving`.
"""
import hashlib
import hmac
import json
from datetime import date
from unittest import mock

from django.core.cache import cache
from django.test import override_settings
from rest_framework.test import APITestCase

from causes import monthly
from causes.models import Cause, Donation, GivingPlan, MonthlyGift, PaystackPlan
from engagement.models import Notification
from members.models import Contact

from .models import MobileToken

BASE = '/api/mobile/v1/'
WEBHOOK = '/api/webhook/paystack/'
SECRET = 'sk_test_monthly'


def first_charge(gift, reference=None, reusable=True, channel='card'):
    return {
        'reference': reference or gift.setup_reference, 'amount': int(gift.amount * 100),
        'currency': 'GHS', 'channel': channel, 'paid_at': None,
        'customer': {'email': gift.contact.email, 'customer_code': 'CUS_1'},
        'authorization': {'authorization_code': 'AUTH_1', 'reusable': reusable,
                          'channel': channel, 'last4': '2290', 'brand': 'visa'},
        'metadata': {'kind': 'monthly_gift', 'monthly_gift_id': gift.id,
                     'contact_id': gift.contact_id,
                     **({'cause_id': gift.cause_id} if gift.cause_id else {})},
    }


def subscription_charge(reference, amount=200, plan='PLN_200'):
    return {
        'reference': reference, 'amount': amount * 100, 'currency': 'GHS', 'channel': 'card',
        'paid_at': None, 'plan': {'plan_code': plan},
        'customer': {'email': 'ama-m@example.com', 'customer_code': 'CUS_1'},
        'authorization': {'authorization_code': 'AUTH_1', 'last4': '2290'},
        'metadata': '',
    }


@override_settings(PAYSTACK_SECRET_KEY=SECRET)
class MonthlyBase(APITestCase):
    def setUp(self):
        cache.clear()
        self.ama = Contact.objects.create(full_name='Ama Owusu', phone='+233200000095',
                                          email='ama-m@example.com', is_active=True, is_member=True)
        self.cause = Cause.objects.create(title='Retreat', slug='retreat-m', description='d',
                                          content='c', goal_amount=1000, is_active=True)
        PaystackPlan.objects.create(amount=200, plan_code='PLN_200')
        PaystackPlan.objects.create(amount=500, plan_code='PLN_500')
        self.sub = mock.patch('causes.paystack.create_subscription', side_effect=self._create_sub)
        self.disable = mock.patch('causes.paystack.disable_subscription', return_value=True)
        self.created = []
        self.sub.start()
        self.disabled = self.disable.start()
        self.addCleanup(self.sub.stop)
        self.addCleanup(self.disable.stop)

    def _create_sub(self, customer, plan_code, authorization, start_date=None):
        self.created.append((customer, plan_code, authorization, start_date))
        return {'subscription_code': f'SUB_{len(self.created)}', 'email_token': f'TOK_{len(self.created)}'}

    def auth(self):
        return {'HTTP_AUTHORIZATION': f'Bearer {MobileToken.issue(self.ama).access_token}'}

    def webhook(self, event, data):
        body = json.dumps({'event': event, 'data': data}).encode()
        signature = hmac.new(SECRET.encode(), body, hashlib.sha512).hexdigest()
        return self.client.generic('POST', WEBHOOK, body, content_type='application/json',
                                   HTTP_X_PAYSTACK_SIGNATURE=signature)

    def started(self, cause=None):
        """A partnership whose first gift has been paid (via the webhook)."""
        with mock.patch('causes.paystack.initialize_transaction',
                        return_value={'authorization_url': 'https://checkout', 'reference': 'x'}):
            gift, _ = monthly.start(self.ama, amount=200, day_of_month=3, cause=cause)
        self.webhook('charge.success', first_charge(gift))
        gift.refresh_from_db()
        return gift


class SetupTests(MonthlyBase):
    def test_start_is_card_only_and_carries_the_gift_in_metadata(self):
        with mock.patch('causes.paystack.initialize_transaction',
                        return_value={'authorization_url': 'https://checkout', 'reference': 'R'}) as init:
            res = self.client.post(BASE + 'giving/monthly/', {'amount': '200', 'day_of_month': 3,
                                                              'cause_id': self.cause.id}, **self.auth())
        self.assertEqual(res.status_code, 200)
        self.assertEqual(init.call_args.kwargs['channels'], ['card'])
        metadata = init.call_args.kwargs['metadata']
        self.assertEqual(metadata['kind'], 'monthly_gift')
        self.assertEqual(metadata['cause_id'], self.cause.id)

    def test_guests_cannot_start(self):
        res = self.client.post(BASE + 'giving/monthly/', {'amount': '200', 'day_of_month': 3})
        self.assertIn(res.status_code, (401, 403))

    def test_day_must_be_1_to_28(self):
        res = self.client.post(BASE + 'giving/monthly/', {'amount': '200', 'day_of_month': 31}, **self.auth())
        self.assertEqual(res.data['code'], 'bad_day')

    def test_first_gift_records_once_and_starts_subscription_next_month(self):
        gift = self.started(cause=self.cause)
        self.assertEqual(gift.status, MonthlyGift.Status.ACTIVE)
        self.assertEqual(gift.paystack_subscription_code, 'SUB_1')
        self.assertEqual(gift.card_last4, '2290')
        self.assertEqual(gift.next_charge_date, monthly.first_next_charge(3))
        d = Donation.objects.get(paystack_reference=gift.setup_reference)
        self.assertEqual((d.monthly_gift, d.cause), (gift, self.cause))
        # The webhook again, and the app's status check: still one gift, one subscription.
        self.webhook('charge.success', first_charge(gift))
        with mock.patch('mobile_api.giving_api.verify_transaction', return_value=first_charge(gift)):
            res = self.client.get(BASE + f'giving/monthly/{gift.setup_reference}/status/', **self.auth())
        self.assertTrue(res.data['monthly_started'])
        self.assertEqual(Donation.objects.filter(paystack_reference=gift.setup_reference).count(), 1)
        self.assertEqual(len(self.created), 1)

    def test_card_that_cannot_be_reused_records_gift_but_does_not_start(self):
        with mock.patch('causes.paystack.initialize_transaction',
                        return_value={'authorization_url': 'u', 'reference': 'x'}):
            gift, _ = monthly.start(self.ama, amount=200, day_of_month=3)
        self.webhook('charge.success', first_charge(gift, reusable=False))
        gift.refresh_from_db()
        self.assertEqual(gift.status, MonthlyGift.Status.CANCELLED)
        self.assertTrue(Donation.objects.filter(paystack_reference=gift.setup_reference).exists())

    def test_only_one_running_partnership(self):
        self.started()
        with self.assertRaises(monthly.MonthlyError) as raised:
            monthly.start(self.ama, amount=50, day_of_month=1)
        self.assertEqual(raised.exception.code, 'already_partner')


class WebhookTests(MonthlyBase):
    def test_subscription_charge_recorded_once_with_stored_cause(self):
        gift = self.started(cause=self.cause)
        n = Notification.objects.filter(contact=self.ama, data__type='monthly_gift_charged')
        # The first (setup) charge already told the member once.
        before = n.count()
        self.webhook('charge.success', subscription_charge('PSK-SUB-1'))
        self.webhook('charge.success', subscription_charge('PSK-SUB-1'))
        rows = Donation.objects.filter(paystack_reference='PSK-SUB-1')
        self.assertEqual(rows.count(), 1)
        self.assertEqual((rows[0].monthly_gift, rows[0].cause, rows[0].contact), (gift, self.cause, self.ama))
        self.assertEqual(n.count(), before + 1)

    def test_failed_invoice_notifies_once(self):
        gift = self.started()
        data = {'invoice_code': 'INV_1', 'subscription': {'subscription_code': gift.paystack_subscription_code}}
        self.webhook('invoice.payment_failed', data)
        self.webhook('invoice.payment_failed', data)
        gift.refresh_from_db()
        self.assertEqual(gift.failed_count, 1)
        self.assertEqual(Notification.objects.filter(data__type='monthly_gift_failed').count(), 1)

    def test_disable_we_did_not_ask_for_ends_it(self):
        gift = self.started()
        self.webhook('subscription.disable', {'subscription_code': gift.paystack_subscription_code})
        gift.refresh_from_db()
        self.assertEqual(gift.status, MonthlyGift.Status.CANCELLED)

    def test_disable_of_an_old_replaced_subscription_is_ignored(self):
        gift = self.started()
        monthly.update(gift, amount=500)
        self.webhook('subscription.disable', {'subscription_code': 'SUB_1'})
        gift.refresh_from_db()
        self.assertEqual(gift.status, MonthlyGift.Status.ACTIVE)

    def test_plain_gifts_still_recorded_as_before(self):
        self.webhook('charge.success', {'reference': 'PSK-PLAIN', 'amount': 1000, 'currency': 'GHS',
                                        'customer': {'email': 'g@example.com'}, 'metadata': ''})
        d = Donation.objects.get(paystack_reference='PSK-PLAIN')
        self.assertIsNone(d.monthly_gift)


class ManageTests(MonthlyBase):
    def test_amount_change_makes_new_subscription_then_disables_old(self):
        gift = self.started()
        res = self.client.patch(BASE + f'giving/monthly/{gift.id}/', {'amount': '500'},
                                format='json', **self.auth())
        self.assertEqual(res.status_code, 200)
        gift.refresh_from_db()
        self.assertEqual((gift.paystack_subscription_code, gift.paystack_plan_code), ('SUB_2', 'PLN_500'))
        self.disabled.assert_called_with('SUB_1', 'TOK_1')

    def test_cause_change_does_not_touch_paystack(self):
        gift = self.started()
        self.client.patch(BASE + f'giving/monthly/{gift.id}/', {'cause_id': self.cause.id},
                          format='json', **self.auth())
        gift.refresh_from_db()
        self.assertEqual(gift.cause, self.cause)
        self.assertEqual(len(self.created), 1)

    def test_failed_new_subscription_changes_nothing(self):
        gift = self.started()
        with mock.patch('causes.paystack.create_subscription', return_value=None):
            res = self.client.patch(BASE + f'giving/monthly/{gift.id}/', {'amount': '500'},
                                    format='json', **self.auth())
        self.assertEqual(res.status_code, 502)
        gift.refresh_from_db()
        self.assertEqual((gift.amount, gift.paystack_subscription_code), (200, 'SUB_1'))
        self.disabled.assert_not_called()

    def test_pause_moves_the_next_gift_and_resume_brings_it_back(self):
        gift = self.started()
        res = self.client.post(BASE + f'giving/monthly/{gift.id}/pause/', {'months': 2}, **self.auth())
        self.assertEqual(res.data['monthly']['status'], 'paused')
        gift.refresh_from_db()
        upcoming = monthly.first_next_charge(3)
        self.assertEqual(gift.paused_until, monthly.add_months(3, upcoming, 2))
        res = self.client.post(BASE + f'giving/monthly/{gift.id}/resume/', **self.auth())
        self.assertEqual(res.data['monthly']['status'], 'active')

    def test_pause_only_1_to_3_months(self):
        gift = self.started()
        res = self.client.post(BASE + f'giving/monthly/{gift.id}/pause/', {'months': 6}, **self.auth())
        self.assertEqual(res.data['code'], 'bad_months')

    def test_pause_ends_by_itself(self):
        gift = self.started()
        gift.status, gift.paused_until = MonthlyGift.Status.PAUSED, date(2020, 1, 3)
        gift.save()
        monthly.refresh_pause(gift)
        self.assertEqual(gift.status, MonthlyGift.Status.ACTIVE)

    def test_cancel_is_one_call_and_stops_at_paystack(self):
        gift = self.started()
        res = self.client.post(BASE + f'giving/monthly/{gift.id}/cancel/', {'reason': 'money_tight'},
                               **self.auth())
        self.assertEqual(res.data['monthly']['status'], 'cancelled')
        self.disabled.assert_called_with('SUB_1', 'TOK_1')
        gift.refresh_from_db()
        self.assertEqual(gift.cancel_reason, 'money_tight')

    def test_cancel_when_paystack_is_down_says_so(self):
        gift = self.started()
        self.disabled.return_value = False
        res = self.client.post(BASE + f'giving/monthly/{gift.id}/cancel/', **self.auth())
        self.assertEqual(res.status_code, 502)
        gift.refresh_from_db()
        self.assertEqual(gift.status, MonthlyGift.Status.ACTIVE)

    def test_someone_elses_partnership_is_404(self):
        gift = self.started()
        kofi = Contact.objects.create(full_name='Kofi', phone='+233200000096', email='k-m@example.com',
                                      is_active=True, is_member=True)
        token = MobileToken.issue(kofi).access_token
        res = self.client.post(BASE + f'giving/monthly/{gift.id}/cancel/',
                               HTTP_AUTHORIZATION=f'Bearer {token}')
        self.assertEqual(res.status_code, 404)


class DateTests(APITestCase):
    def test_dates(self):
        self.assertEqual(monthly.first_next_charge(3, date(2026, 12, 3)), date(2027, 1, 3))
        self.assertEqual(monthly.first_next_charge(25, date(2026, 12, 3)), date(2027, 1, 25))
        self.assertEqual(monthly.next_occurrence(15, date(2026, 12, 3)), date(2026, 12, 15))
        self.assertEqual(monthly.next_occurrence(3, date(2026, 12, 3)), date(2027, 1, 3))
        self.assertEqual(monthly.add_months(28, date(2027, 1, 1), 1), date(2027, 2, 28))

    def test_plans_seeded(self):
        self.assertEqual(list(GivingPlan.objects.values_list('name', flat=True)),
                         ['Friend', 'Partner', 'Pillar'])
