"""JCF Organic shop (design 19): re-pricing at checkout, stock reservation
and release, the webhook recording a shop payment once and never as a
donation, the fresh-produce pickup rule, delivery fees by zone, pickup code
and hold, the SR- receipt sequence, the cancel rule and staff steps.

Written with the section 19 build; NOT run yet. Run with
`python manage.py test shop`.
"""
import hashlib
import hmac
import json
from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APITestCase

from causes import services as gift_services
from causes.models import Donation
from centres.models import Centre
from engagement.models import Notification
from members.models import Contact
from mobile_api.models import MobileToken

from . import services
from .models import (
    Category, DeliveryZone, Order, OrderPayment, PickupCentre, Product, ProductVariant,
)

BASE = '/api/mobile/v1/shop/'
WEBHOOK = '/api/webhook/paystack/'
SECRET = 'sk_test_shop'


def paid_tx(order, reference, amount=None, channel='mobile_money', metadata=True):
    return {
        'reference': reference,
        'amount': int((amount if amount is not None else order.total) * 100),
        'currency': 'GHS', 'channel': channel, 'paid_at': None,
        'customer': {'email': order.email}, 'authorization': {'last4': '0182'},
        'metadata': {'kind': 'shop_order', 'order_reference': order.reference} if metadata else '',
    }


@override_settings(PAYSTACK_SECRET_KEY=SECRET)
class ShopBase(APITestCase):
    def setUp(self):
        cache.clear()
        DeliveryZone.objects.all().delete()
        self.accra = DeliveryZone.objects.create(name='Accra and Tema', region='Greater Accra',
                                                 fee=Decimal('25'), min_days=2, max_days=3)
        self.kumasi = DeliveryZone.objects.create(name='Kumasi', region='Ashanti', fee=Decimal('40'))
        centre = Centre.objects.create(
            name='Accra Centre', slug='accra-shop', location='Accra', address='East Legon',
            description='d', leader_name='L', leader_title='Director',
            contact_email='accra@example.com', contact_phone='+233201234567')
        self.desk = PickupCentre.objects.create(centre=centre, desk_hours='Mon–Sat, 9 AM – 5 PM')
        honey = Category.objects.create(name='Honey & spreads', slug='honey')
        fresh = Category.objects.create(name='Fresh produce', slug='fresh')
        self.honey = Product.objects.create(category=honey, title='Wildflower honey', slug='wildflower-honey',
                                            is_published=True, tone='honey')
        self.jar = ProductVariant.objects.create(product=self.honey, label='500 g', price=Decimal('85'), stock=5)
        self.basket = Product.objects.create(category=fresh, title='Weekly vegetable basket', slug='basket',
                                             is_published=True, is_fresh=True, tone='fresh')
        self.box = ProductVariant.objects.create(product=self.basket, label='Basket', price=Decimal('120'),
                                                 stock=2)
        self.ama = Contact.objects.create(full_name='Ama Owusu', phone='+233200000182',
                                          email='ama-shop@example.com', is_active=True, is_member=True)

    def auth(self, contact):
        token = MobileToken.issue(contact)
        return {'HTTP_AUTHORIZATION': f'Bearer {token.access_token}'}

    def details(self, **extra):
        return services.Details(name='Ama Owusu', email='ama-shop@example.com', phone='+233200000182',
                                region='Greater Accra', area='East Legon', address_line='House 14',
                                **extra)

    def order(self, lines=None, fulfilment='delivery', **kwargs):
        return services.create_order(lines or [{'variant_id': self.jar.id, 'quantity': 2}], fulfilment,
                                     self.details(), pickup_centre_id=self.desk.id, **kwargs)

    def webhook(self, data, event='charge.success'):
        body = json.dumps({'event': event, 'data': data}).encode()
        signature = hmac.new(SECRET.encode(), body, hashlib.sha512).hexdigest()
        return self.client.generic('POST', WEBHOOK, body, content_type='application/json',
                                   HTTP_X_PAYSTACK_SIGNATURE=signature)


class RepricingTests(ShopBase):
    def test_quote_uses_server_prices_not_the_apps(self):
        res = self.client.post(BASE + 'quote/', {
            'lines': [{'variant_id': self.jar.id, 'quantity': 2, 'price': '1.00'}],
            'fulfilment': 'delivery', 'region': 'Greater Accra'}, format='json')
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data['subtotal'], '170.00')
        self.assertEqual(res.data['delivery_fee'], '25.00')
        self.assertEqual(res.data['total'], '195.00')

    def test_delivery_fee_by_zone(self):
        q = services.quote([{'variant_id': self.jar.id, 'quantity': 1}], 'delivery', 'Ashanti')
        self.assertEqual(q.delivery_fee, Decimal('40'))
        q = services.quote([{'variant_id': self.jar.id, 'quantity': 1}], 'delivery', 'Volta')
        self.assertIn('no_delivery_zone', q.problems)
        q = services.quote([{'variant_id': self.jar.id, 'quantity': 1}], 'pickup', '', self.desk.id)
        self.assertEqual(q.delivery_fee, Decimal('0'))

    def test_order_is_priced_at_checkout_time(self):
        self.jar.price = Decimal('90')
        self.jar.save()
        order = self.order()
        self.assertEqual(order.subtotal, Decimal('180'))
        self.assertEqual(order.total, Decimal('205'))
        self.assertEqual(order.items.get().unit_price, Decimal('90'))

    def test_price_changed_refusal(self):
        with self.assertRaises(services.OrderRefused) as caught:
            self.order(expected_total='100.00')
        self.assertEqual(caught.exception.code, 'price_changed')
        self.assertEqual(Order.objects.count(), 0)


class FreshPickupTests(ShopBase):
    def test_fresh_produce_cannot_be_delivered(self):
        with self.assertRaises(services.OrderRefused) as caught:
            self.order([{'variant_id': self.box.id, 'quantity': 1}], 'delivery')
        self.assertEqual(caught.exception.code, 'fresh_pickup_only')

    def test_fresh_produce_can_be_picked_up_free(self):
        order = self.order([{'variant_id': self.box.id, 'quantity': 1}], 'pickup')
        self.assertEqual(order.delivery_fee, Decimal('0'))
        self.assertEqual(order.pickup_centre, self.desk)
        self.assertEqual(order.address_line, '')

    def test_api_reports_fresh_problem(self):
        res = self.client.post(BASE + 'quote/', {
            'lines': [{'variant_id': self.box.id, 'quantity': 1}], 'fulfilment': 'delivery',
            'region': 'Greater Accra'}, format='json')
        self.assertIn('fresh_pickup_only', res.data['problems'])
        self.assertTrue(res.data['has_fresh'])


class StockTests(ShopBase):
    def test_order_reserves_stock(self):
        order = self.order()
        self.jar.refresh_from_db()
        self.assertEqual(self.jar.stock, 3)
        self.assertTrue(order.stock_reserved)
        self.assertAlmostEqual((order.expires_at - timezone.now()).total_seconds(), 30 * 60, delta=5)

    def test_insufficient_stock_is_refused_and_nothing_taken(self):
        with self.assertRaises(services.OrderRefused) as caught:
            self.order([{'variant_id': self.jar.id, 'quantity': 2},
                        {'variant_id': self.box.id, 'quantity': 3}], 'pickup')
        self.assertEqual(caught.exception.code, 'out_of_stock')
        self.jar.refresh_from_db()
        self.box.refresh_from_db()
        self.assertEqual((self.jar.stock, self.box.stock), (5, 2))

    def test_expired_hold_releases_stock_once(self):
        order = self.order()
        Order.objects.filter(pk=order.pk).update(expires_at=timezone.now() - timedelta(minutes=1))
        self.assertEqual(services.expire_due_orders(), 1)
        self.assertEqual(services.expire_due_orders(), 0)
        self.jar.refresh_from_db()
        order.refresh_from_db()
        self.assertEqual(self.jar.stock, 5)
        self.assertEqual(order.status, Order.Status.EXPIRED)
        self.assertFalse(order.stock_reserved)

    def test_management_command(self):
        from django.core.management import call_command

        order = self.order()
        Order.objects.filter(pk=order.pk).update(expires_at=timezone.now() - timedelta(minutes=1))
        call_command('expire_shop_orders')
        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.EXPIRED)


class WebhookTests(ShopBase):
    def _started(self):
        order = self.order()
        reference = f'{order.reference}-AB12CD'
        OrderPayment.objects.create(order=order, reference=reference)
        return order, reference

    def test_webhook_records_once_and_never_as_donation(self):
        order, reference = self._started()
        tx = paid_tx(order, reference)
        res = self.webhook(tx)
        self.assertEqual(res.data['status'], 'shop_order')
        res = self.webhook(tx)
        self.assertEqual(res.data['status'], 'already_processed')
        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.PAID)
        self.assertEqual(order.paystack_reference, reference)
        self.assertEqual(Donation.objects.count(), 0)
        self.assertEqual(order.events.filter(status=Order.Status.PAID).count(), 1)

    def test_shop_reference_without_metadata_is_still_not_a_donation(self):
        order, reference = self._started()
        self.webhook(paid_tx(order, reference, metadata=False))
        self.assertEqual(Donation.objects.count(), 0)
        order.refresh_from_db()
        self.assertTrue(order.is_paid)

    def test_donation_recorder_refuses_shop_payments(self):
        order, reference = self._started()
        with self.assertRaises(gift_services.NotADonation):
            gift_services.record_paystack_donation(paid_tx(order, reference), reference)
        self.assertTrue(gift_services.is_not_a_gift(paid_tx(order, reference), reference))
        self.assertTrue(gift_services.reference_not_a_gift(reference))

    def test_giving_status_refuses_shop_reference(self):
        order, reference = self._started()
        res = self.client.get(f'/api/mobile/v1/giving/give/{reference}/status/')
        self.assertEqual(res.status_code, 404)
        self.assertEqual(Donation.objects.count(), 0)

    def test_plain_donation_still_recorded(self):
        tx = {'reference': 'PSK-GIFT-1', 'amount': 5000, 'currency': 'GHS', 'channel': 'card',
              'paid_at': None, 'customer': {'email': 'g@example.com'}, 'authorization': {},
              'metadata': {'kind': 'donation'}}
        res = self.webhook(tx)
        self.assertEqual(res.data['status'], 'success')
        self.assertEqual(Donation.objects.count(), 1)

    def test_paid_after_hold_with_stock_left_is_honoured(self):
        order, reference = self._started()
        services.release_hold(order, Order.Status.EXPIRED)
        self.webhook(paid_tx(order, reference))
        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.PAID)
        self.jar.refresh_from_db()
        self.assertEqual(self.jar.stock, 3)

    def test_sold_out_after_payment_is_flagged_for_refund(self):
        order, reference = self._started()
        services.release_hold(order, Order.Status.EXPIRED)
        ProductVariant.objects.filter(pk=self.jar.pk).update(stock=0)
        self.webhook(paid_tx(order, reference))
        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.REFUND_DUE)
        self.assertEqual(order.refund_reason, 'sold_out')
        orders, _ = services.refunds_due()
        self.assertIn(order, list(orders))

    def test_underpayment_left_unpaid(self):
        order, reference = self._started()
        self.webhook(paid_tx(order, reference, amount=Decimal('10')))
        order.refresh_from_db()
        self.assertFalse(order.is_paid)

    def test_second_payment_is_kept_for_refund(self):
        order, reference = self._started()
        self.webhook(paid_tx(order, reference))
        second = f'{order.reference}-ZZ9999'
        OrderPayment.objects.create(order=order, reference=second)
        self.webhook(paid_tx(order, second))
        self.assertEqual(OrderPayment.objects.get(reference=second).status, OrderPayment.Status.DUPLICATE)

    def test_member_notified(self):
        order = services.create_order([{'variant_id': self.jar.id, 'quantity': 1}], 'delivery',
                                      self.details(), contact=self.ama)
        reference = f'{order.reference}-MEMBER'
        OrderPayment.objects.create(order=order, reference=reference)
        self.webhook(paid_tx(order, reference))
        note = Notification.objects.get(contact=self.ama)
        self.assertEqual(note.data['type'], 'order_paid')
        self.assertEqual(note.data['route'], f'/shop/orders/{order.reference}')


class ReceiptTests(ShopBase):
    def test_receipt_numbers_are_their_own_sequence(self):
        year = timezone.localdate().year
        refs = []
        for suffix in ('A', 'B'):
            order = self.order([{'variant_id': self.jar.id, 'quantity': 1}])
            reference = f'{order.reference}-{suffix}'
            OrderPayment.objects.create(order=order, reference=reference)
            services.confirm_payment(paid_tx(order, reference), reference)
            order.refresh_from_db()
            refs.append(order.receipt_number)
        self.assertEqual(refs, [f'SR-{year}-00001', f'SR-{year}-00002'])
        self.assertTrue(Order.objects.first().reference.startswith(f'JCF-SHOP-{year}-'))

    def test_receipt_pdf_for_owner_only(self):
        order = self.order([{'variant_id': self.jar.id, 'quantity': 1}])
        reference = f'{order.reference}-PDF'
        OrderPayment.objects.create(order=order, reference=reference)
        services.confirm_payment(paid_tx(order, reference), reference)
        res = self.client.get(BASE + f'orders/{order.reference}/receipt.pdf')
        self.assertEqual(res.status_code, 404)
        res = self.client.get(BASE + f'orders/{order.reference}/receipt.pdf',
                              HTTP_X_SHOP_ORDER_TOKEN=order.access_token)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res['Content-Type'], 'application/pdf')


class PickupTests(ShopBase):
    def _paid_pickup(self):
        order = self.order([{'variant_id': self.box.id, 'quantity': 1}], 'pickup')
        reference = f'{order.reference}-P'
        OrderPayment.objects.create(order=order, reference=reference)
        services.confirm_payment(paid_tx(order, reference), reference)
        order.refresh_from_db()
        return order

    def test_ready_gives_code_and_seven_day_hold(self):
        order = self._paid_pickup()
        self.assertEqual(order.pickup_code, '')
        services.set_status(order, Order.Status.PACKED)
        order = services.set_status(order, Order.Status.READY_FOR_PICKUP)
        self.assertRegex(order.pickup_code, r'^\d{4}$')
        self.assertEqual(order.held_until, timezone.localdate() + timedelta(days=7))

    def test_collect_needs_the_right_code(self):
        order = self._paid_pickup()
        services.set_status(order, Order.Status.PACKED)
        order = services.set_status(order, Order.Status.READY_FOR_PICKUP)
        wrong = '0000' if order.pickup_code != '0000' else '1111'
        with self.assertRaises(services.OrderRefused) as caught:
            services.set_status(order, Order.Status.COLLECTED, code=wrong)
        self.assertEqual(caught.exception.code, 'bad_code')
        order = services.set_status(order, Order.Status.COLLECTED, code=order.pickup_code)
        self.assertEqual(order.status, Order.Status.COLLECTED)

    def test_pickup_order_cannot_go_out_for_delivery(self):
        order = self._paid_pickup()
        services.set_status(order, Order.Status.PACKED)
        with self.assertRaises(services.OrderRefused):
            services.set_status(order, Order.Status.OUT_FOR_DELIVERY)

    def test_code_shown_only_when_ready(self):
        order = self._paid_pickup()
        headers = {'HTTP_X_SHOP_ORDER_TOKEN': order.access_token}
        res = self.client.get(BASE + f'orders/{order.reference}/', **headers)
        self.assertEqual(res.data['pickup_code'], '')
        services.set_status(order, Order.Status.PACKED)
        services.set_status(order, Order.Status.READY_FOR_PICKUP)
        res = self.client.get(BASE + f'orders/{order.reference}/', **headers)
        self.assertRegex(res.data['pickup_code'], r'^\d{4}$')
        self.assertEqual([s['key'] for s in res.data['steps']],
                         ['placed', 'paid', 'packed', 'ready_for_pickup', 'collected'])
        self.assertEqual(res.data['steps'][4]['state'], 'now')


class CancelTests(ShopBase):
    def test_unpaid_order_cancel_gives_stock_back(self):
        order = self.order()
        services.cancel_by_customer(order)
        order.refresh_from_db()
        self.jar.refresh_from_db()
        self.assertEqual(order.status, Order.Status.CANCELLED)
        self.assertEqual(self.jar.stock, 5)

    def test_paid_order_cancel_before_packing_is_refund_due(self):
        order = self.order()
        reference = f'{order.reference}-C'
        OrderPayment.objects.create(order=order, reference=reference)
        services.confirm_payment(paid_tx(order, reference), reference)
        order.refresh_from_db()
        order = services.cancel_by_customer(order)
        self.assertEqual(order.status, Order.Status.REFUND_DUE)
        self.assertEqual(order.refund_reason, 'cancelled')

    def test_no_cancel_after_packing(self):
        order = self.order()
        reference = f'{order.reference}-D'
        OrderPayment.objects.create(order=order, reference=reference)
        services.confirm_payment(paid_tx(order, reference), reference)
        order.refresh_from_db()
        services.set_status(order, Order.Status.PACKED)
        order.refresh_from_db()
        with self.assertRaises(services.OrderRefused) as caught:
            services.cancel_by_customer(order)
        self.assertEqual(caught.exception.code, 'too_late')


class ApiTests(ShopBase):
    def test_guest_checkout_and_access_token(self):
        res = self.client.post(BASE + 'orders/', {
            'lines': [{'variant_id': self.jar.id, 'quantity': 1}], 'fulfilment': 'delivery',
            'name': 'Kofi Asante', 'email': 'kofi@example.com', 'phone': '0244123456',
            'region': 'Greater Accra', 'area': 'East Legon', 'address_line': 'House 14',
            'landmark': 'Opposite the blue kiosk', 'ghanapost_gps': 'GA-123-4567'}, format='json')
        self.assertEqual(res.status_code, 201)
        token = res.data['access_token']
        ref = res.data['reference']
        self.assertEqual(self.client.get(BASE + f'orders/{ref}/').status_code, 404)
        self.assertEqual(self.client.get(BASE + f'orders/{ref}/', HTTP_X_SHOP_ORDER_TOKEN=token).status_code, 200)

    def test_bad_gps_refused(self):
        res = self.client.post(BASE + 'orders/', {
            'lines': [{'variant_id': self.jar.id, 'quantity': 1}], 'fulfilment': 'delivery',
            'name': 'Kofi', 'email': 'kofi@example.com', 'phone': '0244123456',
            'region': 'Greater Accra', 'area': 'East Legon', 'address_line': 'House 14',
            'ghanapost_gps': 'nowhere'}, format='json')
        self.assertEqual(res.data['code'], 'bad_gps')

    def test_pay_starts_one_use_reference(self):
        order = self.order()
        with mock.patch('causes.paystack.initialize_transaction') as init:
            init.side_effect = lambda email, amount, reference=None, **kw: {
                'authorization_url': 'https://checkout.paystack.com/x', 'reference': reference}
            res = self.client.post(BASE + f'orders/{order.reference}/pay/', {'channel': 'card'},
                                   format='json', HTTP_X_SHOP_ORDER_TOKEN=order.access_token)
            res2 = self.client.post(BASE + f'orders/{order.reference}/pay/', {'channel': 'card'},
                                    format='json', HTTP_X_SHOP_ORDER_TOKEN=order.access_token)
        self.assertEqual(res.status_code, 200)
        self.assertNotEqual(res.data['reference'], res2.data['reference'])
        self.assertTrue(res.data['reference'].startswith(order.reference))
        metadata = init.call_args.kwargs['metadata']
        self.assertEqual(metadata['kind'], 'shop_order')
        self.assertEqual(init.call_args.kwargs['channels'], ['card'])

    def test_member_sees_guest_orders_with_own_email(self):
        order = self.order()
        reference = f'{order.reference}-M'
        OrderPayment.objects.create(order=order, reference=reference)
        services.confirm_payment(paid_tx(order, reference), reference)
        res = self.client.get(BASE + 'orders/', **self.auth(self.ama))
        self.assertEqual([o['reference'] for o in res.data['results']], [order.reference])
        kofi = Contact.objects.create(full_name='Kofi', phone='+233200000183', email='kofi-shop@example.com')
        res = self.client.get(BASE + 'orders/', **self.auth(kofi))
        self.assertEqual(res.data['results'], [])

    def test_catalogue_filters(self):
        res = self.client.get(BASE + 'products/', {'deliverable': '1'})
        self.assertEqual([p['slug'] for p in res.data['results']], ['wildflower-honey'])
        res = self.client.get(BASE + 'products/', {'q': 'honey'})
        self.assertEqual(res.data['count'], 1)
        res = self.client.get(BASE + 'products/', {'price': 'over_60', 'sort': 'price_desc'})
        self.assertEqual([p['slug'] for p in res.data['results']], ['basket', 'wildflower-honey'])


class WorkingDaysTests(TestCase):
    def test_weekend_skipped(self):
        from datetime import date

        # Friday 4 Dec 2026 + 1 working day = Monday 7 Dec.
        self.assertEqual(services.add_working_days(date(2026, 12, 4), 1), date(2026, 12, 7))
