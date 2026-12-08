"""Giving (design 18): causes, one-time gifts through the shared checkout,
receipts (DR- sequence), My giving maths, history filters and the yearly
summary. The existing donation rules (causes.services) are re-checked here
for the new endpoints.

Written with the section 18 build; NOT run yet. Run with
`python manage.py test mobile_api.test_giving`.
"""
from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.core import mail
from django.core.cache import cache
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APITestCase

from causes import receipts, services
from causes.models import Cause, CauseUpdate, Donation, GivingPlan
from engagement.models import Notification
from members.models import Contact
from programs.models import AccommodationTier, Program, Registration

from .models import MobileToken

BASE = '/api/mobile/v1/'
_INMEM_STORAGE = {
    'default': {'BACKEND': 'django.core.files.storage.InMemoryStorage'},
    'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
}


def tx(amount, reference='PSK-1', email='guest@example.com', channel='mobile_money', **metadata):
    return {
        'reference': reference, 'amount': int(amount * 100), 'currency': 'GHS',
        'channel': channel, 'paid_at': None,
        'customer': {'email': email}, 'authorization': {'last4': '4417'},
        'metadata': metadata or '',
    }


@override_settings(STORAGES=_INMEM_STORAGE)
class GivingBase(APITestCase):
    def setUp(self):
        cache.clear()
        self.retreat = Cause.objects.create(
            title='Aburi Retreat House', slug='aburi', description='Rooms', content='<p>Twelve rooms</p>',
            goal_amount=150000, is_active=True, is_featured=True,
            suggested_amounts=[50, 100, 200], amount_impacts=[{'amount': 200, 'text': 'one night of bedding'}])
        self.children = Cause.objects.create(
            title='Children’s programme', slug='children', description='Saturdays', content='c',
            type=Cause.CauseType.ONGOING, goal_amount=0, is_active=True)
        self.ama = Contact.objects.create(full_name='Ama Owusu', phone='+233200000091',
                                          email='ama-give@example.com', is_active=True, is_member=True)
        self.kofi = Contact.objects.create(full_name='Kofi Mensah', phone='+233200000092',
                                           email='kofi-give@example.com', is_active=True, is_member=True)

    def auth(self, contact):
        token = MobileToken.issue(contact)
        return {'HTTP_AUTHORIZATION': f'Bearer {token.access_token}'}

    def gift(self, contact, amount, *, cause=None, status=Donation.Status.COMPLETED, when=None,
             method=Donation.Method.ONLINE, **extra):
        return Donation.objects.create(
            contact=contact, cause=cause, donor_name=contact.full_name if contact else 'Guest',
            amount=amount, method=method, status=status,
            donated_at=when or timezone.now(), **extra)


class CauseTests(GivingBase):
    def test_home_has_featured_and_member_year_total(self):
        self.gift(self.ama, 200, cause=self.retreat)
        self.gift(self.ama, 100, cause=self.retreat, status=Donation.Status.REFUNDED)
        res = self.client.get(BASE + 'giving/home/', **self.auth(self.ama))
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data['featured']['slug'], 'aburi')
        self.assertEqual(Decimal(res.data['me']['year_total']), Decimal('200'))

    def test_guest_home_has_no_me(self):
        res = self.client.get(BASE + 'giving/home/')
        self.assertIsNone(res.data['me'])

    def test_detail_has_givers_update_amounts_and_impacts(self):
        self.gift(self.ama, 200, cause=self.retreat)
        self.gift(self.ama, 50, cause=self.retreat)
        self.gift(None, 20, cause=self.retreat, donor_email='x@example.com')
        CauseUpdate.objects.create(cause=self.retreat, body='Roof on', posted_at=timezone.now())
        CauseUpdate.objects.create(cause=self.retreat, body='Hidden', posted_at=timezone.now(),
                                   is_published=False)
        res = self.client.get(BASE + 'giving/causes/aburi/')
        self.assertEqual(res.data['givers_count'], 2)
        self.assertEqual(res.data['latest_update']['body'], 'Roof on')
        self.assertEqual(res.data['suggested_amounts'], ['50', '100', '200'])
        self.assertEqual(res.data['amount_impacts'][0]['amount'], '200')
        self.assertEqual(res.data['content'], 'Twelve rooms')

    def test_standard_amounts_when_cause_sets_none(self):
        res = self.client.get(BASE + 'giving/causes/children/')
        self.assertEqual(res.data['suggested_amounts'], ['50', '100', '200', '500', '1000'])

    def test_plans_come_from_the_server(self):
        GivingPlan.objects.all().delete()
        GivingPlan.objects.create(name='Partner', amount=200, is_highlighted=True)
        res = self.client.get(BASE + 'giving/plans/')
        self.assertEqual(res.data['plans'][0]['name'], 'Partner')
        self.assertTrue(res.data['plans'][0]['highlighted'])


class GiveStartTests(GivingBase):
    def start(self, data, **extra):
        with mock.patch('mobile_api.giving_api.initialize_transaction',
                        return_value={'authorization_url': 'https://checkout', 'reference': 'PSK-9'}) as init:
            res = self.client.post(BASE + 'giving/give/', data, format='json', **extra)
        return res, init

    def test_guest_details_travel_in_metadata(self):
        res, init = self.start({'amount': '200', 'cause_id': self.retreat.id, 'channel': 'mobile_money',
                                'email': 'kofi@example.com', 'name': 'Kofi Asante',
                                'phone': '0244123456', 'is_anonymous': True})
        self.assertEqual(res.status_code, 200)
        metadata = init.call_args.kwargs['metadata']
        self.assertEqual(metadata['cause_id'], self.retreat.id)
        self.assertEqual(metadata['donor_name'], 'Kofi Asante')
        self.assertEqual(metadata['donor_phone'], '+233244123456')
        self.assertTrue(metadata['is_anonymous'])
        self.assertNotIn('contact_id', metadata)
        self.assertEqual(init.call_args.kwargs['channels'], ['mobile_money'])

    def test_guest_needs_name_and_email(self):
        res, _ = self.start({'amount': '200', 'email': 'nope'})
        self.assertEqual(res.data['code'], 'bad_email')
        res, _ = self.start({'amount': '200', 'email': 'a@example.com'})
        self.assertEqual(res.data['code'], 'bad_name')

    def test_member_email_and_contact_come_from_the_record(self):
        res, init = self.start({'amount': '50', 'email': 'other@example.com'}, **self.auth(self.ama))
        self.assertEqual(init.call_args.args[0], 'ama-give@example.com')
        self.assertEqual(init.call_args.kwargs['metadata']['contact_id'], self.ama.id)

    def test_closed_cause_and_bad_amount_refused(self):
        self.children.is_active = False
        self.children.save()
        res, _ = self.start({'amount': '50', 'cause_id': self.children.id, 'email': 'a@example.com', 'name': 'A'})
        self.assertEqual(res.data['code'], 'cause_closed')
        res, _ = self.start({'amount': '0', 'email': 'a@example.com', 'name': 'A'})
        self.assertEqual(res.data['code'], 'bad_amount')


class GiveStatusTests(GivingBase):
    def status(self, reference, verify_returns, failure=None, **extra):
        def fake_verify(ref, failure=None, _value=verify_returns, _fail=failure):
            if _fail and failure is not None:
                failure.update(_fail)
            return _value
        with mock.patch('mobile_api.giving_api.verify_transaction', side_effect=fake_verify):
            return self.client.get(BASE + f'giving/give/{reference}/status/', **extra)

    def test_paid_gift_is_recorded_once_with_metadata_cause_and_receipt(self):
        paid = tx(200, 'PSK-A', cause_id=self.retreat.id, donor_name='Kofi Asante')
        res = self.status('PSK-A', paid)
        self.assertEqual(res.data['state'], 'confirmed')
        self.assertTrue(res.data['receipt_number'].startswith('DR-'))
        self.assertEqual(res.data['cause']['id'], self.retreat.id)
        cache.clear()
        self.status('PSK-A', paid)
        self.assertEqual(Donation.objects.filter(paystack_reference='PSK-A').count(), 1)
        d = Donation.objects.get(paystack_reference='PSK-A')
        self.assertEqual(d.donor_name, 'Kofi Asante')
        self.assertEqual(d.payment_channel, 'mobile_money')
        self.assertEqual(d.card_last4, '4417')

    def test_caller_cannot_choose_the_cause_or_claim_the_member(self):
        paid = tx(200, 'PSK-B', email='kofi-give@example.com', cause_id=self.children.id)
        self.status('PSK-B', paid, **self.auth(self.ama))
        d = Donation.objects.get(paystack_reference='PSK-B')
        self.assertEqual(d.cause, self.children)
        self.assertIsNone(d.contact)  # paid with someone else's email

    def test_registration_payment_is_never_a_gift(self):
        program = Program.objects.create(title='Retreat', year=2026, audience=Program.Audience.MEMBERS,
                                         requires_payment=True, is_published=True)
        tier = AccommodationTier.objects.create(program=program, name='Lodge', price_per_person=100,
                                                total_rooms=2, rooms_confirmed=0)
        reg = Registration.objects.create(program=program, contact=self.ama, quantity=1,
                                          accommodation_tier=tier, amount=100, currency='GHS')
        reg.assign_reference()
        res = self.status('PSK-R', tx(100, 'PSK-R', registration_reference=reg.reference))
        self.assertEqual(res.status_code, 404)
        self.assertFalse(Donation.objects.filter(paystack_reference='PSK-R').exists())

    def test_declined_card_says_no_money_taken_mobile_money_does_not(self):
        res = self.status('PSK-C', None, failure={'status': 'failed', 'channel': 'card',
                                                   'gateway_response': 'Declined'})
        self.assertEqual(res.data['state'], 'failed')
        self.assertTrue(res.data['no_money_taken'])
        cache.clear()
        res = self.status('PSK-D', None, failure={'status': 'failed', 'channel': 'mobile_money'})
        self.assertFalse(res.data['no_money_taken'])

    def test_abandoned_is_still_pending(self):
        res = self.status('PSK-E', None, failure={'status': 'abandoned'})
        self.assertEqual(res.data['state'], 'pending')

    def test_member_gift_sends_a_receipt_notification(self):
        self.status('PSK-F', tx(50, 'PSK-F', contact_id=self.ama.id))
        n = Notification.objects.get(contact=self.ama)
        self.assertEqual(n.data['type'], 'donation_receipt')


class ReceiptTests(GivingBase):
    def test_numbers_are_own_sequence_per_year(self):
        a = self.gift(self.ama, 10)
        b = self.gift(self.ama, 20)
        year = timezone.localdate().year
        self.assertEqual(receipts.issue_number(a), f'DR-{year}-00001')
        self.assertEqual(receipts.issue_number(b), f'DR-{year}-00002')
        self.assertEqual(receipts.issue_number(a), f'DR-{year}-00001')  # once

    def test_pending_gift_has_no_number(self):
        d = self.gift(self.ama, 10, status=Donation.Status.PENDING)
        self.assertEqual(receipts.issue_number(d), '')

    def test_guest_receipt_by_reference_but_member_receipt_only_for_member(self):
        self.gift(None, 30, paystack_reference='PSK-G')
        self.assertEqual(self.client.get(BASE + 'giving/receipts/PSK-G/').status_code, 200)
        self.gift(self.ama, 30, paystack_reference='PSK-M')
        self.assertEqual(self.client.get(BASE + 'giving/receipts/PSK-M/').status_code, 404)
        self.assertEqual(self.client.get(BASE + 'giving/receipts/PSK-M/', **self.auth(self.kofi)).status_code, 404)
        self.assertEqual(self.client.get(BASE + 'giving/receipts/PSK-M/', **self.auth(self.ama)).status_code, 200)

    def test_receipt_pdf(self):
        d = self.gift(self.ama, 200, cause=self.retreat)
        res = self.client.get(BASE + f'giving/mine/gifts/{d.id}/receipt.pdf', **self.auth(self.ama))
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res['Content-Type'], 'application/pdf')

    def test_no_tax_wording(self):
        self.assertNotIn('tax', receipts.FOR_YOUR_RECORDS.lower())


class MyGivingTests(GivingBase):
    def setUp(self):
        super().setUp()
        now = timezone.now()
        self.gift(self.ama, 200, cause=self.retreat, when=now)
        self.gift(self.ama, 100, cause=self.retreat, when=now - timedelta(minutes=5))
        self.gift(self.ama, 300, cause=self.children, method=Donation.Method.CASH, when=now - timedelta(minutes=9))
        self.gift(self.ama, 100, cause=self.retreat, status=Donation.Status.REFUNDED, when=now)
        self.gift(self.ama, 999, status=Donation.Status.PENDING, when=now)
        self.gift(self.ama, 50, when=now - timedelta(days=400))
        self.gift(self.kofi, 5000, cause=self.retreat, when=now)

    def test_summary_maths(self):
        res = self.client.get(BASE + 'giving/mine/summary/', **self.auth(self.ama))
        self.assertEqual(Decimal(res.data['total']), Decimal('600'))
        self.assertEqual(res.data['count'], 3)
        self.assertEqual(res.data['causes_count'], 2)
        top = res.data['by_cause'][0]
        self.assertEqual((top['label'], Decimal(top['amount']), top['count']),
                         ('Aburi Retreat House', Decimal('300'), 2))
        self.assertEqual(len(res.data['years']), 2)

    def test_history_lists_office_and_refunded_but_not_pending(self):
        res = self.client.get(BASE + 'giving/mine/history/', **self.auth(self.ama))
        statuses = sorted(g['status'] for g in res.data['results'])
        self.assertEqual(statuses, ['completed', 'completed', 'completed', 'refunded'])
        self.assertTrue(any(g['recorded_by_office'] for g in res.data['results']))

    def test_history_filters_by_cause_and_year(self):
        res = self.client.get(BASE + f'giving/mine/history/?cause={self.children.id}', **self.auth(self.ama))
        self.assertEqual([g['amount'] for g in res.data['results']], ['300.00'])
        last = timezone.localdate().year - 1
        res = self.client.get(BASE + f'giving/mine/history/?year={last}&cause=general', **self.auth(self.ama))
        self.assertEqual(len(res.data['results']), 1)

    def test_someone_elses_gift_is_404(self):
        theirs = Donation.objects.get(contact=self.kofi)
        res = self.client.get(BASE + f'giving/mine/gifts/{theirs.id}/', **self.auth(self.ama))
        self.assertEqual(res.status_code, 404)

    def test_summary_pdf_and_email_go_to_own_address(self):
        year = timezone.localdate().year
        res = self.client.get(BASE + f'giving/mine/summary/{year}.pdf', **self.auth(self.ama))
        self.assertEqual(res['Content-Type'], 'application/pdf')
        res = self.client.post(BASE + f'giving/mine/summary/{year}/email/',
                               {'email': 'evil@example.com'}, **self.auth(self.ama))
        self.assertEqual(res.data['email'], 'ama-give@example.com')
        self.assertEqual(mail.outbox[0].to, ['ama-give@example.com'])

    def test_my_giving_needs_sign_in(self):
        self.assertIn(self.client.get(BASE + 'giving/mine/summary/').status_code, (401, 403))


class ExistingRulesUnchangedTests(GivingBase):
    def test_one_reference_one_donation(self):
        first, created = services.record_paystack_donation(tx(10, 'PSK-X'), 'PSK-X')
        again, created_again = services.record_paystack_donation(tx(10, 'PSK-X'), 'PSK-X')
        self.assertTrue(created)
        self.assertFalse(created_again)
        self.assertEqual(first.pk, again.pk)

    def test_metadata_cause_beats_fallback(self):
        d, _ = services.record_paystack_donation(
            tx(10, 'PSK-Y', cause_id=self.retreat.id), 'PSK-Y', fallback_cause_id=self.children.id)
        self.assertEqual(d.cause, self.retreat)

    def test_live_gift_metadata_still_recorded(self):
        d, _ = services.record_paystack_donation(tx(10, 'PSK-Z', is_anonymous=True), 'PSK-Z')
        self.assertTrue(d.is_anonymous)
