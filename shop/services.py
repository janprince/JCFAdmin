"""The shop's rules (design section 19). Every price, fee, stock change and
payment goes through here: the app, the webhook, the dashboard and the
expiry command all agree because none of them does it on its own.

- `quote` re-prices a cart from the server's prices (D-302).
- `create_order` re-prices again and reserves stock atomically; a line that
  cannot be honoured refuses the whole order (D-75).
- `start_payment` makes a new one-use Paystack reference for each attempt,
  tagged `kind: shop_order` (D-27) and moves the 30-minute hold on.
- `confirm_payment` records a paid order once per Paystack reference (the
  webhook and the status check both call it). If the hold ran out and the
  stock has gone, the order becomes `refund_due` for the shop manager; no
  money is moved automatically (D-76, D-305).
- `expire_due_orders` gives stock back from holds that ran out (run by
  `manage.py expire_shop_orders` every 15 minutes, and lazily).
- `set_status` moves an order through the steps staff mark (D-73) and tells
  the member.
"""
import logging
import secrets
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal

from django.db import IntegrityError, transaction
from django.db.models import F
from django.utils import timezone

from .models import (
    DeliveryZone, Order, OrderEvent, OrderItem, OrderPayment, PickupCentre, ProductVariant,
    ShopOrderCounter, ShopReceiptCounter,
)

logger = logging.getLogger(__name__)

HOLD_MINUTES = 30            # D-75
PICKUP_HOLD_DAYS = 7         # D-74
MAX_QUANTITY = 50            # per line
MAX_LINES = 40
REFERENCE_PREFIX = 'JCF-SHOP-'
PAYMENT_KIND = 'shop_order'
S = Order.Status


class OrderRefused(Exception):
    """The server will not do it; `code` is what the app reads."""

    def __init__(self, code, detail='', quote=None):
        super().__init__(code)
        self.code = code
        self.detail = detail
        self.quote = quote


# --- Numbers ---------------------------------------------------------------

def _next(counter_model, year):
    """Call inside a transaction: the UPDATE holds the row until commit."""
    counter_model.objects.get_or_create(year=year)
    counter_model.objects.filter(year=year).update(last=F('last') + 1)
    return counter_model.objects.get(year=year).last


def next_order_reference(year=None):
    year = year or timezone.localdate().year
    with transaction.atomic():
        return f'{REFERENCE_PREFIX}{year}-{_next(ShopOrderCounter, year):04d}'


def issue_receipt_number(order):
    """SR-YYYY-NNNNN, once, for a paid order (D-306). Race-safe."""
    if order.receipt_number:
        return order.receipt_number
    if not order.paid_at:
        return ''
    with transaction.atomic():
        locked = Order.objects.select_for_update().get(pk=order.pk)
        if not locked.receipt_number:
            year = timezone.localtime(locked.paid_at).year
            locked.receipt_number = f'SR-{year}-{_next(ShopReceiptCounter, year):05d}'
            locked.save(update_fields=['receipt_number'])
    order.receipt_number = locked.receipt_number
    return order.receipt_number


def new_pickup_code():
    return f'{secrets.randbelow(10000):04d}'


# --- Working days ----------------------------------------------------------

def add_working_days(day, count):
    """Mon–Fri working days after [day]."""
    while count > 0:
        day += timedelta(days=1)
        if day.isoweekday() <= 5:
            count -= 1
    return day


def expected_dates(order, start=None):
    start = start or timezone.localdate()
    if order.fulfilment == Order.Fulfilment.PICKUP and order.pickup_centre_id:
        ready = add_working_days(start, order.pickup_centre.ready_days)
        return ready, ready
    if order.delivery_zone_id:
        zone = order.delivery_zone
        return add_working_days(start, zone.min_days), add_working_days(start, zone.max_days)
    return None, None


# --- Quote -----------------------------------------------------------------

@dataclass
class QuoteLine:
    variant: ProductVariant | None
    variant_id: int
    quantity: int
    state: str = 'ok'          # ok | short | unavailable
    available: int = 0

    @property
    def unit_price(self):
        return self.variant.price if self.variant else Decimal('0')

    @property
    def line_total(self):
        return self.unit_price * self.quantity if self.state == 'ok' else Decimal('0')


@dataclass
class Quote:
    lines: list = field(default_factory=list)
    fulfilment: str = ''
    zone: DeliveryZone | None = None
    pickup_centre: PickupCentre | None = None
    problems: list = field(default_factory=list)

    @property
    def subtotal(self):
        return sum((line.line_total for line in self.lines), Decimal('0'))

    @property
    def has_fresh(self):
        return any(line.variant and line.variant.product.is_fresh for line in self.lines)

    @property
    def delivery_fee(self):
        if self.fulfilment == Order.Fulfilment.DELIVERY and self.zone is not None:
            return self.zone.fee
        return Decimal('0')

    @property
    def total(self):
        return self.subtotal + self.delivery_fee

    @property
    def ok(self):
        return not self.problems


def _int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def clean_lines(raw):
    """[{variant_id, quantity}] -> {variant_id: quantity}, merged; refuses
    junk. Quantities are 1–50."""
    if not isinstance(raw, list) or not raw:
        raise OrderRefused('empty_cart', 'Your cart is empty.')
    merged = {}
    for item in raw[:MAX_LINES]:
        if not isinstance(item, dict):
            raise OrderRefused('bad_lines', 'Each line needs variant_id and quantity.')
        variant_id, quantity = _int(item.get('variant_id')), _int(item.get('quantity'))
        if not variant_id or not quantity or quantity < 1:
            raise OrderRefused('bad_lines', 'Each line needs variant_id and quantity.')
        merged[variant_id] = min(merged.get(variant_id, 0) + quantity, MAX_QUANTITY)
    return merged


def zone_for_region(region):
    region = (region or '').strip()
    if not region:
        return None
    return DeliveryZone.objects.filter(is_active=True, region__iexact=region).first()


def quote(raw_lines, fulfilment='', region='', pickup_centre_id=None):
    """Price a cart from the server's prices and stock, and say what would
    stop it being ordered (`problems`): out_of_stock, fresh_pickup_only,
    no_delivery_zone, no_pickup_centre, bad_fulfilment."""
    expire_due_orders()
    wanted = clean_lines(raw_lines)
    variants = {
        v.id: v for v in ProductVariant.objects.filter(id__in=wanted).select_related('product__category')
    }
    q = Quote(fulfilment=fulfilment or '')
    for variant_id, quantity in wanted.items():
        variant = variants.get(variant_id)
        live = (variant is not None and variant.is_active and variant.product.is_published
                and variant.product.category.is_active)
        line = QuoteLine(variant=variant if live else None, variant_id=variant_id, quantity=quantity)
        if not live:
            line.state = 'unavailable'
        else:
            line.available = variant.stock
            if variant.stock < quantity:
                line.state = 'short' if variant.stock > 0 else 'unavailable'
        q.lines.append(line)
    if any(line.state != 'ok' for line in q.lines):
        q.problems.append('out_of_stock')

    if fulfilment == Order.Fulfilment.DELIVERY:
        if q.has_fresh:
            q.problems.append('fresh_pickup_only')
        q.zone = zone_for_region(region)
        if q.zone is None and region:
            q.problems.append('no_delivery_zone')
    elif fulfilment == Order.Fulfilment.PICKUP:
        centre_id = _int(pickup_centre_id)
        if centre_id:
            q.pickup_centre = PickupCentre.objects.filter(
                id=centre_id, is_active=True).select_related('centre').first()
            if q.pickup_centre is None:
                q.problems.append('no_pickup_centre')
    elif fulfilment:
        q.problems.append('bad_fulfilment')
    return q


# --- Orders ----------------------------------------------------------------

@dataclass
class Details:
    name: str = ''
    email: str = ''
    phone: str = ''
    region: str = ''
    area: str = ''
    address_line: str = ''
    landmark: str = ''
    ghanapost_gps: str = ''


def _reserve(lines):
    """Take the stock for every line or none (inside a transaction): each
    conditional UPDATE only succeeds while enough is left, so two buyers
    can never both take the last jar."""
    for variant_id, quantity in lines:
        taken = ProductVariant.objects.filter(
            id=variant_id, stock__gte=quantity).update(stock=F('stock') - quantity)
        if not taken:
            return False
    return True


def _reserve_or_nothing(lines):
    """`_reserve` in a savepoint: a line that fails undoes the lines
    already taken, even inside a caller's transaction."""
    try:
        with transaction.atomic():
            if not _reserve(lines):
                raise _SoldOut
    except _SoldOut:
        return False
    return True


def _give_back(order):
    for item in order.items.all():
        if item.variant_id:
            ProductVariant.objects.filter(id=item.variant_id).update(stock=F('stock') + item.quantity)


def log(order, status, *, note='', by=None, by_label=''):
    return OrderEvent.objects.create(order=order, status=status, note=note[:255], by=by,
                                     by_label=by_label)


def create_order(raw_lines, fulfilment, details: Details, *, contact=None, pickup_centre_id=None,
                 expected_total=None):
    """Make an order from a cart: re-priced, checked and with its stock
    reserved for 30 minutes. Raises OrderRefused."""
    if fulfilment not in Order.Fulfilment.values:
        raise OrderRefused('bad_fulfilment', 'Choose delivery or pickup.')
    q = quote(raw_lines, fulfilment, details.region, pickup_centre_id)
    if fulfilment == Order.Fulfilment.DELIVERY and q.zone is None and 'no_delivery_zone' not in q.problems:
        q.problems.append('no_delivery_zone')
    if fulfilment == Order.Fulfilment.PICKUP and q.pickup_centre is None and 'no_pickup_centre' not in q.problems:
        q.problems.append('no_pickup_centre')
    if q.problems:
        raise OrderRefused(q.problems[0], quote=q)
    if expected_total is not None:
        try:
            expected = Decimal(str(expected_total))
        except Exception:
            expected = None
        if expected is not None and expected != q.total:
            # The app showed other prices: show the new ones before paying.
            raise OrderRefused('price_changed', quote=q)

    now = timezone.now()
    try:
        return _create_reserved(q, fulfilment, details, contact, now)
    except _SoldOut:
        raise OrderRefused('out_of_stock', quote=quote(raw_lines, fulfilment, details.region,
                                                       pickup_centre_id)) from None


class _SoldOut(Exception):
    pass


def _create_reserved(q, fulfilment, details, contact, now):
    with transaction.atomic():
        if not _reserve([(line.variant_id, line.quantity) for line in q.lines]):
            raise _SoldOut  # rolls back every line already taken
        delivery = fulfilment == Order.Fulfilment.DELIVERY
        order = Order.objects.create(
            reference=next_order_reference(),
            contact=contact,
            name=details.name[:120], email=details.email[:254], phone=details.phone[:20],
            access_token=secrets.token_urlsafe(32),
            fulfilment=fulfilment,
            pickup_centre=None if delivery else q.pickup_centre,
            delivery_zone=q.zone if delivery else None,
            region=details.region[:80] if delivery else '',
            area=details.area[:120] if delivery else '',
            address_line=details.address_line[:200] if delivery else '',
            landmark=details.landmark[:200] if delivery else '',
            ghanapost_gps=details.ghanapost_gps[:20] if delivery else '',
            subtotal=q.subtotal, delivery_fee=q.delivery_fee, total=q.total,
            status=S.PENDING_PAYMENT, stock_reserved=True,
            expires_at=now + timedelta(minutes=HOLD_MINUTES),
        )
        OrderItem.objects.bulk_create([
            OrderItem(
                order=order, product=line.variant.product, variant=line.variant,
                title=line.variant.product.title, variant_label=line.variant.label,
                unit_price=line.unit_price, quantity=line.quantity, line_total=line.line_total,
                is_fresh=line.variant.product.is_fresh, tone=line.variant.product.tone,
            )
            for line in q.lines
        ])
        log(order, S.PENDING_PAYMENT, by_label='Customer')
    return order


def release_hold(order, status, *, note='', by=None, by_label='System'):
    """Give an unpaid order's stock back, once, and close it."""
    with transaction.atomic():
        locked = Order.objects.select_for_update().get(pk=order.pk)
        if locked.status != S.PENDING_PAYMENT:
            return locked
        if locked.stock_reserved:
            _give_back(locked)
        locked.stock_reserved = False
        locked.status = status
        locked.save(update_fields=['stock_reserved', 'status', 'updated_at'])
        log(locked, status, note=note, by=by, by_label=by_label)
    return locked


def expire_due_orders(now=None):
    """Unpaid orders whose hold ran out give their stock back. Returns how
    many. Safe to run often and from two places at once."""
    now = now or timezone.now()
    due = Order.objects.filter(status=S.PENDING_PAYMENT, expires_at__lt=now).values_list('pk', flat=True)
    count = 0
    for pk in list(due):
        order = Order.objects.get(pk=pk)
        released = release_hold(order, S.EXPIRED, note='The 30-minute hold ran out.')
        if released.status == S.EXPIRED:
            count += 1
    return count


def start_payment(order, channel='', *, callback_url=None):
    """A new Paystack attempt for an unpaid order (one-use reference). The
    hold restarts from now (D-75). Raises OrderRefused."""
    from causes.paystack import CHANNELS, initialize_transaction

    if channel and channel not in CHANNELS:
        raise OrderRefused('bad_channel', f'Choose one of: {", ".join(CHANNELS)}.')
    expire_due_orders()
    order.refresh_from_db()
    if order.is_paid:
        raise OrderRefused('confirmed', 'This order is already paid.')
    if order.status != S.PENDING_PAYMENT or not order.stock_reserved:
        raise OrderRefused(order.status if order.status in (S.EXPIRED, S.CANCELLED) else 'expired',
                           'This order can no longer be paid. Start again from your cart.')
    reference = f'{order.reference}-{secrets.token_hex(3).upper()}'
    metadata = {
        'kind': PAYMENT_KIND,
        'order_reference': order.reference,
        'custom_fields': [
            {'display_name': 'Shop order', 'variable_name': 'order_reference', 'value': order.reference},
        ],
    }
    if order.contact_id:
        metadata['contact_id'] = order.contact_id
    data = initialize_transaction(
        order.email, int(order.total * 100), reference=reference, metadata=metadata,
        callback_url=callback_url, channels=[channel] if channel else None)
    if data is None:
        raise OrderRefused('paystack', 'Could not start payment.')
    OrderPayment.objects.create(order=order, reference=data.get('reference') or reference,
                                channel_requested=channel)
    Order.objects.filter(pk=order.pk, status=S.PENDING_PAYMENT).update(
        expires_at=timezone.now() + timedelta(minutes=HOLD_MINUTES))
    order.refresh_from_db()
    return data


# --- Payments --------------------------------------------------------------

def _metadata(tx, name):
    from causes.services import metadata_value

    return metadata_value(tx, name)


def reference_is_shop(reference):
    """Cheap check before asking Paystack."""
    return bool(reference) and (
        str(reference).startswith(REFERENCE_PREFIX)
        or OrderPayment.objects.filter(reference=reference).exists())


def is_shop_payment(tx, reference):
    """True for anything paid for in the shop. Such a payment is never a
    donation (D-27)."""
    return (_metadata(tx, 'kind') == PAYMENT_KIND
            or bool(_metadata(tx, 'order_reference'))
            or reference_is_shop(reference))


def order_for_payment(tx, reference):
    payment = OrderPayment.objects.filter(reference=reference).select_related('order').first()
    if payment is not None:
        return payment.order, payment
    order_reference = _metadata(tx, 'order_reference')
    if order_reference:
        order = Order.objects.filter(reference=str(order_reference)).first()
        if order is not None:
            payment, _ = OrderPayment.objects.get_or_create(order=order, reference=reference)
            return order, payment
    return None, None


def confirm_payment(tx, reference):
    """Record a successful, verified Paystack payment for a shop order.
    Returns (order, created). Records each reference once; a second payment
    for an already-paid order is kept as `duplicate` for a refund."""
    order, payment = order_for_payment(tx, reference)
    if order is None:
        logger.error('Shop: payment ref=%s matches no order', reference)
        return None, False
    from causes.services import amount_from_tx

    paid = amount_from_tx(tx)
    authorization = tx.get('authorization') if isinstance(tx.get('authorization'), dict) else {}
    with transaction.atomic():
        order = Order.objects.select_for_update().get(pk=order.pk)
        payment = OrderPayment.objects.select_for_update().get(pk=payment.pk)
        if payment.status in (OrderPayment.Status.SUCCESS, OrderPayment.Status.DUPLICATE):
            return order, False
        payment.amount = paid
        if order.is_paid:
            payment.status = OrderPayment.Status.DUPLICATE
            payment.save(update_fields=['status', 'amount'])
            logger.error('Shop: order %s paid twice (ref=%s); refund due', order.reference, reference)
            log(order, order.status, note=f'Paid again ({reference}); refund the second payment.',
                by_label='Paystack')
            return order, False
        if paid < order.total:
            payment.status = OrderPayment.Status.FAILED
            payment.failure_status = 'underpaid'
            payment.save(update_fields=['status', 'amount', 'failure_status'])
            logger.error('Shop: ref=%s paid GHS %s for %s which costs GHS %s; left unpaid',
                         reference, paid, order.reference, order.total)
            return order, False

        payment.status = OrderPayment.Status.SUCCESS
        payment.save(update_fields=['status', 'amount'])
        order.paid_at = timezone.now()
        order.paystack_reference = reference
        order.amount_paid = paid
        order.channel = str(tx.get('channel') or '')[:20]
        order.last4 = str(authorization.get('last4') or '')[:4]

        honoured = order.stock_reserved
        if not honoured:
            # The hold ran out (or was cancelled) before the money arrived:
            # take the stock again if it is still there.
            honoured = _reserve_or_nothing([(i.variant_id, i.quantity) for i in order.items.all() if i.variant_id])
            if honoured:
                order.stock_reserved = True
        if honoured:
            order.status = S.PAID
            order.expected_from, order.expected_to = expected_dates(order)
            note = ''
        else:
            # Sold out after payment: automatic full refund is owed (D-75);
            # the shop manager issues it (D-76, D-305).
            order.status = S.REFUND_DUE
            order.refund_reason = 'sold_out'
            note = 'Sold out after payment: refund the full amount.'
        try:
            order.save()
        except IntegrityError:
            transaction.set_rollback(True)
            return Order.objects.get(pk=order.pk), False
        log(order, S.PAID, by_label='Paystack')
        if not honoured:
            log(order, S.REFUND_DUE, note=note, by_label='System')
    issue_receipt_number(order)
    if order.status == S.PAID:
        from .models import Product
        for item in order.items.all():
            if item.product_id:
                Product.objects.filter(pk=item.product_id).update(popularity=F('popularity') + item.quantity)
    _notify(order, 'order_refund' if order.status == S.REFUND_DUE else 'order_paid')
    return order, True


def record_failure(payment, failure):
    if payment.status == OrderPayment.Status.STARTED and failure:
        payment.status = OrderPayment.Status.FAILED
        payment.failure_status = str(failure.get('status') or '')[:20]
        payment.failure_message = str(failure.get('gateway_response') or '')[:255]
        payment.save(update_fields=['status', 'failure_status', 'failure_message'])


# --- Customer cancel ---------------------------------------------------------

def can_cancel(order):
    """Before packing only."""
    return order.status in (S.PENDING_PAYMENT, S.PAID)


def cancel_by_customer(order):
    if not can_cancel(order):
        raise OrderRefused('too_late', 'This order is already being packed.')
    if order.status == S.PENDING_PAYMENT:
        return release_hold(order, S.CANCELLED, by_label='Customer')
    with transaction.atomic():
        locked = Order.objects.select_for_update().get(pk=order.pk)
        if locked.status != S.PAID:
            raise OrderRefused('too_late', 'This order is already being packed.')
        if locked.stock_reserved:
            _give_back(locked)
        locked.stock_reserved = False
        locked.status = S.REFUND_DUE
        locked.refund_reason = 'cancelled'
        locked.save(update_fields=['stock_reserved', 'status', 'refund_reason', 'updated_at'])
        log(locked, S.CANCELLED, by_label='Customer')
        log(locked, S.REFUND_DUE, note='Cancelled before packing: refund the full amount.',
            by_label='System')
    return locked


# --- Staff steps -------------------------------------------------------------

# What staff may move an order to, from where (D-73).
TRANSITIONS = {
    S.PAID: {S.PACKED, S.REFUND_DUE},
    S.PACKED: {S.READY_FOR_PICKUP, S.OUT_FOR_DELIVERY, S.REFUND_DUE},
    S.READY_FOR_PICKUP: {S.COLLECTED, S.REFUND_DUE},
    S.OUT_FOR_DELIVERY: {S.DELIVERED, S.PACKED},
    S.DELIVERED: {S.REFUND_DUE},
    S.COLLECTED: {S.REFUND_DUE},
    S.REFUND_DUE: {S.REFUNDED},
}


def allowed_next(order):
    nxt = set(TRANSITIONS.get(order.status, set()))
    if order.fulfilment == Order.Fulfilment.PICKUP:
        nxt -= {S.OUT_FOR_DELIVERY, S.DELIVERED}
    else:
        nxt -= {S.READY_FOR_PICKUP, S.COLLECTED}
    return [s for s in S.values if s in nxt]


def set_status(order, status, *, by=None, note='', rider_name='', rider_phone='', code=None):
    """Move an order one step. `collected` needs the pickup code. Raises
    OrderRefused('not_allowed' | 'bad_code')."""
    with transaction.atomic():
        order = Order.objects.select_for_update().get(pk=order.pk)
        if status not in allowed_next(order):
            raise OrderRefused('not_allowed', f'Cannot go from {order.status} to {status}.')
        if status == S.COLLECTED and not verify_pickup_code(order, code):
            raise OrderRefused('bad_code', 'That pickup code does not match.')
        fields = ['status', 'updated_at']
        if status == S.READY_FOR_PICKUP:
            order.pickup_code = order.pickup_code or new_pickup_code()
            order.held_until = timezone.localdate() + timedelta(days=PICKUP_HOLD_DAYS)
            fields += ['pickup_code', 'held_until']
        if status == S.OUT_FOR_DELIVERY:
            order.rider_name, order.rider_phone = rider_name[:80], rider_phone[:20]
            fields += ['rider_name', 'rider_phone']
        if status == S.REFUND_DUE:
            order.refund_reason = order.refund_reason or 'return'
            order.refund_note = note[:255]
            fields += ['refund_reason', 'refund_note']
        if status == S.REFUNDED:
            order.refunded_at = timezone.now()
            order.refund_note = (note or order.refund_note)[:255]
            fields += ['refunded_at', 'refund_note']
        order.status = status
        order.save(update_fields=fields)
        log(order, status, note=note, by=by, by_label='' if by else 'System')
    notify_type = {
        S.READY_FOR_PICKUP: 'order_ready_for_pickup',
        S.OUT_FOR_DELIVERY: 'order_out_for_delivery',
        S.DELIVERED: 'order_delivered',
        S.COLLECTED: 'order_delivered',
        S.REFUNDED: 'order_refund',
    }.get(status)
    if notify_type:
        _notify(order, notify_type)
    return order


def verify_pickup_code(order, code):
    return (order.status == S.READY_FOR_PICKUP and bool(order.pickup_code)
            and secrets.compare_digest(str(code or '').strip(), order.pickup_code))


def refunds_due():
    """Orders the shop manager owes money on: sold out after payment,
    cancelled after paying, returns; and second payments for one order."""
    orders = Order.objects.filter(status=S.REFUND_DUE).select_related('contact')
    duplicates = OrderPayment.objects.filter(
        status=OrderPayment.Status.DUPLICATE, refunded_at__isnull=True).select_related('order')
    return orders, duplicates


# --- Notifications -------------------------------------------------------------

NOTIFY_COPY = {
    'order_paid': ('Order placed', 'Thank you. The farm is packing order {ref}.'),
    'order_ready_for_pickup': ('Ready for pickup', 'Order {ref} is ready. Your pickup code is {code}.'),
    'order_out_for_delivery': ('Out for delivery', 'Order {ref} is on its way. The rider will call before arriving.'),
    'order_delivered': ('Delivered', 'Order {ref} has reached you. Enjoy it.'),
    'order_refund': ('About your order', 'Order {ref}: your refund is being handled by the shop.'),
}


def _notify(order, type_):
    """Members only; guests are told by Paystack's receipt and the app."""
    if not order.contact_id:
        return
    try:
        from engagement.notify import deliver, notification_data

        title, body = NOTIFY_COPY[type_]
        deliver(order.contact, title, body.format(ref=order.reference, code=order.pickup_code),
                notification_data(type_, reference=order.reference))
    except Exception:
        logger.exception('Shop notification %s failed for %s', type_, order.reference)
