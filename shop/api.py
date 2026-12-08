"""The shop in the app (design section 19), under /api/mobile/v1/shop/.

19.1–19.7  `shop/home/`, `shop/categories/`, `shop/products/` (filters,
           sort, search), `shop/products/<slug>/` — anyone.
19.8–19.13 `shop/checkout-options/` (delivery zones, pickup centres) and
           `shop/quote/`: the device's cart re-priced by the server (D-302),
           with the delivery fee as soon as the region is known.
19.13–17   `shop/orders/` POST makes the order and reserves its stock;
           `shop/orders/<ref>/pay/` starts a one-use Paystack attempt;
           `shop/orders/<ref>/status/` is polled and confirms exactly as the
           webhook does. Only the server decides paid.
19.18–21   `shop/orders/` GET, `shop/orders/<ref>/` (tracking steps, pickup
           code), `…/receipt.pdf`, `…/cancel/`.

Who may see an order: the member it belongs to (signed in), or whoever
holds its access token (`X-Shop-Order-Token`), which only the device that
made it has. A signed-in member also sees guest orders made with their own
email (19.22). Shop payments are never donations (D-27).
"""
import logging
import secrets

from django.core.cache import cache
from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.validators import validate_email
from django.db.models import Count, Prefetch, Q
from django.http import HttpResponse
from django.utils import timezone
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from mobile_api.authentication import MobileTokenAuthentication

from . import receipts, services
from .models import Category, DeliveryZone, Order, OrderItem, PickupCentre, Product, ProductVariant

logger = logging.getLogger(__name__)
S = Order.Status

SORTS = ('popular', 'newest', 'price_asc', 'price_desc')
PRICE_BANDS = {
    'under_30': lambda p: p < 30,
    '30_60': lambda p: 30 <= p <= 60,
    'over_60': lambda p: p > 60,
}
HOME_POPULAR = 4
MAX_RESULTS = 200


def _contact(request):
    token = getattr(request, 'auth', None)
    return token.contact if token is not None else None


def _image(request, field):
    if not field:
        return ''
    try:
        return request.build_absolute_uri(field.url)
    except ValueError:
        return ''


def _money(value):
    return f'{value:.2f}'


# --- Catalogue -------------------------------------------------------------------

def _products():
    return (Product.objects
            .filter(is_published=True, category__is_active=True)
            .select_related('category')
            .prefetch_related(
                Prefetch('variants', queryset=ProductVariant.objects.filter(is_active=True)),
                'images'))


def _variants(product):
    return list(product.variants.all())


def variant_json(variant):
    return {
        'id': variant.id, 'label': variant.label, 'price': _money(variant.price),
        'stock': variant.stock, 'in_stock': variant.stock > 0,
    }


def product_card_json(request, product):
    variants = _variants(product)
    in_stock = [v for v in variants if v.stock > 0]
    default = (in_stock or variants or [None])[0]
    images = list(product.images.all())
    return {
        'id': product.id,
        'slug': product.slug,
        'title': product.title,
        'category': {'slug': product.category.slug, 'name': product.category.name},
        'tone': product.tone,
        'image': _image(request, images[0].image) if images else '',
        'price': _money(default.price) if default else '0.00',
        'size': default.label if default else '',
        'default_variant_id': default.id if default else None,
        'variants_count': len(variants),
        'in_stock': bool(in_stock),
        'is_fresh': product.is_fresh,
        'can_deliver': not product.is_fresh,
        'restock_note': product.restock_note if not in_stock else '',
        'popularity': product.popularity,
        'created_at': product.created_at.isoformat(),
    }


def product_detail_json(request, product):
    data = product_card_json(request, product)
    data.update({
        'description': product.description,
        'origin_note': product.origin_note,
        'variants': [variant_json(v) for v in _variants(product)],
        'images': [
            {'url': _image(request, img.image), 'caption': img.caption, 'alt': img.alt_text}
            for img in product.images.all()
        ],
    })
    return data


def category_json(category, counts):
    count, fresh = counts.get(category.id, (0, 0))
    return {
        'id': category.id, 'slug': category.slug, 'name': category.name,
        'description': category.description, 'tone': category.tone,
        'products_count': count,
        'pickup_only': count > 0 and fresh == count,
    }


def _category_counts():
    rows = (Product.objects.filter(is_published=True)
            .values('category_id')
            .annotate(n=Count('id'), fresh=Count('id', filter=Q(is_fresh=True))))
    return {r['category_id']: (r['n'], r['fresh']) for r in rows}


def _categories():
    counts = _category_counts()
    return [category_json(c, counts) for c in Category.objects.filter(is_active=True)
            if counts.get(c.id, (0, 0))[0] > 0]


def filter_products(products, params):
    """The shop's filters and sort (19.3–19.5), applied in Python over the
    published catalogue (small) so price uses each product's shown size."""
    category = str(params.get('category') or '').strip()
    q = str(params.get('q') or '').strip().lower()[:80]
    sort = params.get('sort') if params.get('sort') in SORTS else 'popular'
    band = PRICE_BANDS.get(str(params.get('price') or ''))
    in_stock = str(params.get('in_stock') or '') in ('1', 'true')
    deliverable = str(params.get('deliverable') or '') in ('1', 'true')
    if category:
        products = products.filter(category__slug=category)
    if q:
        products = products.filter(
            Q(title__icontains=q) | Q(description__icontains=q) | Q(category__name__icontains=q))
    rows = []
    for product in products:
        card = product_card_json_cache(product)
        price = float(card['price'])
        if band and not band(price):
            continue
        if in_stock and not card['in_stock']:
            continue
        if deliverable and product.is_fresh:
            continue
        rows.append((product, price, card['in_stock']))
    if sort == 'newest':
        rows.sort(key=lambda r: r[0].created_at, reverse=True)
    elif sort == 'price_asc':
        rows.sort(key=lambda r: (r[1], r[0].title))
    elif sort == 'price_desc':
        rows.sort(key=lambda r: (-r[1], r[0].title))
    else:
        # Popular: sold-out items stay visible, after those in stock.
        rows.sort(key=lambda r: (not r[2], -r[0].popularity, r[0].title))
    return [r[0] for r in rows[:MAX_RESULTS]]


def product_card_json_cache(product):
    variants = _variants(product)
    in_stock = [v for v in variants if v.stock > 0]
    default = (in_stock or variants or [None])[0]
    return {'price': _money(default.price) if default else '0.00', 'in_stock': bool(in_stock)}


class ShopHomeView(APIView):
    """GET shop/home/ — categories, popular products and, for a member,
    what they bought before (19.1, 19.9 "Buy again")."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [AllowAny]

    def get(self, request):
        products = filter_products(_products(), {'sort': 'popular'})
        popular = [p for p in products if product_card_json_cache(p)['in_stock']][:HOME_POPULAR]
        contact = _contact(request)
        again = []
        if contact is not None:
            seen = set()
            items = (OrderItem.objects
                     .filter(order__contact=contact, order__paid_at__isnull=False,
                             product__is_published=True)
                     .select_related('order').order_by('-order__paid_at'))
            for item in items[:40]:
                if item.product_id in seen:
                    continue
                seen.add(item.product_id)
                again.append((item.product_id, item.order.paid_at))
                if len(again) == 4:
                    break
        by_id = {p.id: p for p in _products().filter(id__in=[pid for pid, _ in again])}
        return Response({
            'categories': _categories(),
            'popular': [product_card_json(request, p) for p in popular],
            'buy_again': [
                {**product_card_json(request, by_id[pid]), 'bought_at': at.isoformat()}
                for pid, at in again if pid in by_id
            ],
        })


class ShopCategoriesView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    def get(self, request):
        return Response({'results': _categories()})


class ShopProductsView(APIView):
    """GET shop/products/?category=&q=&sort=&price=&in_stock=&deliverable="""

    authentication_classes = []
    permission_classes = [AllowAny]

    def get(self, request):
        products = filter_products(_products(), request.query_params)
        return Response({
            'count': len(products),
            'results': [product_card_json(request, p) for p in products],
        })


class ShopProductDetailView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    def get(self, request, slug):
        product = _products().filter(slug=slug).first()
        if product is None:
            return Response({'detail': 'Not found.'}, status=404)
        return Response(product_detail_json(request, product))


# --- Checkout --------------------------------------------------------------------

def zone_json(zone):
    return {
        'id': zone.id, 'name': zone.name, 'region': zone.region, 'fee': _money(zone.fee),
        'min_days': zone.min_days, 'max_days': zone.max_days,
    }


def pickup_centre_json(pickup, contact=None, start=None):
    centre = pickup.centre
    ready = services.add_working_days(start or timezone.localdate(), pickup.ready_days)
    home_circle = centre.kind == 'home_circle'
    return {
        'id': pickup.id,
        'centre_id': centre.id,
        'name': centre.name,
        'area': centre.area or centre.location,
        'location': centre.location,
        'address': '' if home_circle else centre.address,
        'desk_hours': pickup.desk_hours,
        'ready_date': ready.isoformat(),
        'latitude': None if home_circle or centre.latitude is None else float(centre.latitude),
        'longitude': None if home_circle or centre.longitude is None else float(centre.longitude),
        'is_mine': bool(contact is not None and contact.centre_id == centre.id),
    }


class CheckoutOptionsView(APIView):
    """GET shop/checkout-options/ — where JCF delivers and for how much, and
    the pickup centres (19.10–19.12). The member's own centre comes first."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [AllowAny]

    def get(self, request):
        contact = _contact(request)
        centres = [pickup_centre_json(p, contact) for p in
                   PickupCentre.objects.filter(is_active=True, centre__is_active=True).select_related('centre')]
        centres.sort(key=lambda c: not c['is_mine'])
        return Response({
            'zones': [zone_json(z) for z in DeliveryZone.objects.filter(is_active=True)],
            'pickup_centres': centres,
            'hold_minutes': services.HOLD_MINUTES,
            'pickup_hold_days': services.PICKUP_HOLD_DAYS,
        })


def quote_json(request, q):
    return {
        'lines': [
            {
                'variant_id': line.variant_id,
                'product_id': line.variant.product_id if line.variant else None,
                'slug': line.variant.product.slug if line.variant else '',
                'title': line.variant.product.title if line.variant else '',
                'variant_label': line.variant.label if line.variant else '',
                'tone': line.variant.product.tone if line.variant else 'green',
                'is_fresh': bool(line.variant and line.variant.product.is_fresh),
                'unit_price': _money(line.unit_price),
                'quantity': line.quantity,
                'line_total': _money(line.line_total),
                'available': line.available,
                'state': line.state,
            }
            for line in q.lines
        ],
        'subtotal': _money(q.subtotal),
        'delivery_fee': _money(q.delivery_fee),
        'total': _money(q.total),
        'currency': 'GHS',
        'has_fresh': q.has_fresh,
        'fulfilment': q.fulfilment,
        'zone': zone_json(q.zone) if q.zone else None,
        'pickup_centre_id': q.pickup_centre.id if q.pickup_centre else None,
        'problems': q.problems,
    }


def _refused(error, request=None, status=400):
    body = {'code': error.code, 'detail': error.detail}
    if error.quote is not None:
        body['quote'] = quote_json(request, error.quote)
    return Response(body, status=status)


class QuoteView(APIView):
    """POST shop/quote/ {lines: [{variant_id, quantity}], fulfilment?,
    region?, pickup_centre_id?} -> the cart priced by the server."""

    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request):
        try:
            q = services.quote(request.data.get('lines'), str(request.data.get('fulfilment') or ''),
                               str(request.data.get('region') or ''), request.data.get('pickup_centre_id'))
        except services.OrderRefused as e:
            return _refused(e, request)
        return Response(quote_json(request, q))


def _phone(value):
    from mobile_api.giving_api import _phone as phone

    return phone(value)


# --- Orders ----------------------------------------------------------------------

STEPS = {
    'delivery': ['placed', 'paid', 'packed', 'out_for_delivery', 'delivered'],
    'pickup': ['placed', 'paid', 'packed', 'ready_for_pickup', 'collected'],
}
_STEP_STATUS = {'placed': S.PENDING_PAYMENT, 'paid': S.PAID}


def tracking_steps(order):
    """The steps staff mark (D-73), each with its time; the first one not
    done yet is `now` (19.20)."""
    times = {}
    for event in order.events.all():
        times.setdefault(event.status, event.created_at)
    reached = []
    for key in STEPS[order.fulfilment]:
        status = _STEP_STATUS.get(key, key)
        at = times.get(status)
        if key == 'placed':
            at = at or order.created_at
        reached.append((key, at))
    steps, found_now = [], False
    paid = order.is_paid and order.status not in (S.REFUND_DUE, S.REFUNDED, S.CANCELLED)
    for key, at in reached:
        done = at is not None and (key == 'placed' or order.is_paid)
        if done:
            state = 'done'
        elif not found_now and paid:
            state, found_now = 'now', True
        else:
            state = 'todo'
        steps.append({'key': key, 'state': state, 'at': at.isoformat() if at else None})
    return steps


def _masked(value):
    value = value or ''
    return value if len(value) <= 8 else f'{value[:4]}•••{value[-3:]}'


def order_json(request, order, *, with_token=False):
    items = list(order.items.all())
    images = {}
    product_ids = [i.product_id for i in items if i.product_id]
    if product_ids:
        for product in Product.objects.filter(id__in=product_ids).prefetch_related('images'):
            imgs = list(product.images.all())
            images[product.id] = _image(request, imgs[0].image) if imgs else ''
    ready = order.status in (S.READY_FOR_PICKUP, S.COLLECTED)
    data = {
        'reference': order.reference,
        'status': order.status,
        'fulfilment': order.fulfilment,
        'created_at': order.created_at.isoformat(),
        'paid_at': order.paid_at.isoformat() if order.paid_at else None,
        'items': [
            {
                'title': i.title, 'variant_label': i.variant_label, 'quantity': i.quantity,
                'unit_price': _money(i.unit_price), 'line_total': _money(i.line_total),
                'product_slug': i.product.slug if i.product_id and i.product else '',
                'variant_id': i.variant_id, 'tone': i.tone, 'is_fresh': i.is_fresh,
                'image': images.get(i.product_id, ''),
            }
            for i in items
        ],
        'items_count': sum(i.quantity for i in items),
        'subtotal': _money(order.subtotal),
        'delivery_fee': _money(order.delivery_fee),
        'total': _money(order.total),
        'currency': order.currency,
        'name': order.name, 'email': order.email, 'phone': order.phone,
        'address': {
            'region': order.region, 'area': order.area, 'address_line': order.address_line,
            'landmark': order.landmark, 'ghanapost_gps': order.ghanapost_gps,
        } if order.fulfilment == 'delivery' else None,
        'zone': zone_json(order.delivery_zone) if order.delivery_zone_id else None,
        'pickup_centre': pickup_centre_json(order.pickup_centre) if order.pickup_centre_id else None,
        'expected_from': order.expected_from.isoformat() if order.expected_from else None,
        'expected_to': order.expected_to.isoformat() if order.expected_to else None,
        'pickup_code': order.pickup_code if ready else '',
        'held_until': order.held_until.isoformat() if ready and order.held_until else None,
        'receipt_number': order.receipt_number or '',
        'payment': {'channel': order.channel, 'last4': order.last4} if order.is_paid else None,
        'paystack_reference': order.paystack_reference or '',
        'rider': {'name': order.rider_name, 'phone': order.rider_phone}
        if order.status == S.OUT_FOR_DELIVERY and order.rider_name else None,
        'steps': tracking_steps(order),
        'can_cancel': services.can_cancel(order),
        'refund_reason': order.refund_reason,
        'refunded_at': order.refunded_at.isoformat() if order.refunded_at else None,
        'expires_at': order.expires_at.isoformat() if order.expires_at and not order.is_paid else None,
        'hold_active': order.hold_active,
    }
    if with_token:
        data['access_token'] = order.access_token
    return data


def _order_tokens(request):
    """{reference: token} from `X-Shop-Order-Tokens: REF:token,REF:token`."""
    raw = request.META.get('HTTP_X_SHOP_ORDER_TOKENS', '')[:4000]
    pairs = {}
    for part in raw.split(','):
        ref, _, token = part.strip().partition(':')
        if ref and token:
            pairs[ref.strip()[:24]] = token.strip()[:64]
    return pairs


def _owns(request, order):
    contact = _contact(request)
    if contact is not None:
        if order.contact_id == contact.id:
            return True
        if (order.contact_id is None and contact.email
                and order.email.strip().lower() == contact.email.strip().lower()):
            return True
    token = request.META.get('HTTP_X_SHOP_ORDER_TOKEN', '')
    return bool(token) and secrets.compare_digest(token, order.access_token)


def _order_qs():
    return Order.objects.select_related('pickup_centre__centre', 'delivery_zone', 'contact') \
        .prefetch_related('items__product', 'events')


def _get_order(request, reference):
    order = _order_qs().filter(reference=str(reference)[:24]).first()
    if order is None or not _owns(request, order):
        return None
    return order


class OrdersView(APIView):
    """GET shop/orders/ — my orders (19.18), on their way first.
    POST shop/orders/ — make an order from the cart (19.13)."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [AllowAny]

    def get(self, request):
        contact = _contact(request)
        services.expire_due_orders()
        q = Q(pk__in=[])
        if contact is not None:
            q |= Q(contact=contact)
            if contact.email:
                q |= Q(contact__isnull=True, email__iexact=contact.email)
        tokens = _order_tokens(request)
        for ref, token in tokens.items():
            q |= Q(reference=ref, access_token=token)
        orders = (_order_qs().filter(q)
                  .exclude(status__in=[S.PENDING_PAYMENT, S.EXPIRED])
                  .order_by('-created_at')[:100])
        return Response({'results': [order_json(request, o) for o in orders]})

    def post(self, request):
        contact = _contact(request)
        data = request.data
        fulfilment = str(data.get('fulfilment') or '')
        name = str(data.get('name') or '').strip()[:120] or (contact.full_name if contact else '')
        email = str(data.get('email') or '').strip()
        if contact is not None and contact.email and not email:
            email = contact.email
        try:
            validate_email(email)
        except DjangoValidationError:
            return Response({'code': 'bad_email', 'email': 'Enter an email for the receipt.'}, status=400)
        if len(name) < 2:
            return Response({'code': 'bad_name', 'name': 'Enter your name.'}, status=400)
        phone = _phone(data.get('phone') or (str(contact.phone) if contact and contact.phone else ''))
        if not phone:
            return Response({'code': 'bad_phone', 'phone': 'Enter a phone number we can call.'}, status=400)
        details = services.Details(
            name=name, email=email, phone=phone,
            region=str(data.get('region') or '').strip(),
            area=str(data.get('area') or '').strip(),
            address_line=str(data.get('address_line') or '').strip(),
            landmark=str(data.get('landmark') or '').strip(),
            ghanapost_gps=str(data.get('ghanapost_gps') or '').strip().upper(),
        )
        if fulfilment == Order.Fulfilment.DELIVERY:
            if len(details.area) < 2 or len(details.address_line) < 3:
                return Response({'code': 'bad_address', 'detail': 'Enter the area and house and street.'},
                                status=400)
            if details.ghanapost_gps and not _gps_ok(details.ghanapost_gps):
                return Response({'code': 'bad_gps', 'detail': 'Enter a GhanaPost GPS address like GA-123-4567.'},
                                status=400)
        try:
            order = services.create_order(
                data.get('lines'), fulfilment, details, contact=contact,
                pickup_centre_id=data.get('pickup_centre_id'),
                expected_total=data.get('expected_total'))
        except services.OrderRefused as e:
            return _refused(e, request, status=409 if e.code in ('out_of_stock', 'price_changed') else 400)
        order = _order_qs().get(pk=order.pk)
        return Response(order_json(request, order, with_token=True), status=201)


def _gps_ok(value):
    import re

    return bool(re.fullmatch(r'[A-Z]{2}-?\d{3,4}-?\d{3,4}', value))


class OrderDetailView(APIView):
    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [AllowAny]

    def get(self, request, reference):
        order = _get_order(request, reference)
        if order is None:
            return Response({'detail': 'Not found.'}, status=404)
        return Response(order_json(request, order))


class OrderPayView(APIView):
    """POST shop/orders/<ref>/pay/ {channel?} -> Paystack authorization_url,
    reference, callback_url. A new one-use reference each time."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [AllowAny]

    def post(self, request, reference):
        from mobile_api.programs_api import payment_return_url

        order = _get_order(request, reference)
        if order is None:
            return Response({'detail': 'Not found.'}, status=404)
        callback_url = payment_return_url(request)
        try:
            data = services.start_payment(order, str(request.data.get('channel') or '').strip(),
                                          callback_url=callback_url)
        except services.OrderRefused as e:
            status = 502 if e.code == 'paystack' else 409 if e.code in (
                'confirmed', 'expired', 'cancelled') else 400
            return Response({'code': e.code, 'detail': e.detail}, status=status)
        order.refresh_from_db()
        return Response({
            'authorization_url': data['authorization_url'],
            'reference': data['reference'],
            'callback_url': callback_url,
            'amount': _money(order.total),
            'currency': order.currency,
            'expires_at': order.expires_at.isoformat() if order.expires_at else None,
        })


def status_json(order, failure=None):
    """The shape the shared checkout polls (as programs_api.payment_status_json)."""
    failure = failure or {}
    if order.is_paid and order.status == S.REFUND_DUE and order.refund_reason == 'sold_out':
        state, reason = 'paid_not_confirmed', 'sold_out'
    elif order.is_paid:
        state, reason = 'confirmed', ''
    elif order.status == S.EXPIRED:
        state, reason = 'expired', 'expired'
    elif order.status == S.CANCELLED:
        state, reason = 'cancelled', 'cancelled'
    elif failure:
        state, reason = 'failed', failure.get('status', '')
    else:
        state, reason = 'pending', ''
    failed = state == 'failed'
    channel = failure.get('channel') or order.channel
    return {
        'reference': order.reference,
        'state': state,
        'status': order.status,
        'reason': reason,
        'failure_message': failure.get('gateway_response', '') if failed else '',
        'no_money_taken': failed and failure.get('status') == 'failed' and channel == 'card',
        'channel': channel,
        'amount': _money(order.total),
        'currency': order.currency,
        'expires_at': order.expires_at.isoformat() if order.expires_at and not order.is_paid else None,
        'hold_active': order.hold_active,
        'receipt_number': order.receipt_number or '',
        'paystack_reference': _masked(order.paystack_reference),
        'payment': {'channel': order.channel, 'last4': order.last4} if order.is_paid else None,
    }


class OrderStatusView(APIView):
    """GET shop/orders/<ref>/status/ — polled by processing (19.15). Asks
    Paystack about the latest attempt (at most every few seconds) and
    records a payment exactly as the webhook does."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [AllowAny]

    def get(self, request, reference):
        from causes.paystack import verify_transaction
        from mobile_api.live_catalog_api import FINAL_FAILURES, STATUS_CHECK_SECONDS

        order = _get_order(request, reference)
        if order is None:
            return Response({'detail': 'Not found.'}, status=404)
        if order.is_paid:
            services.issue_receipt_number(order)
            return Response(status_json(order))
        payment = order.payments.order_by('-created_at').first()
        failure = None
        if payment is not None:
            if payment.status == payment.Status.FAILED and payment.failure_status in FINAL_FAILURES:
                failure = {'status': payment.failure_status, 'gateway_response': payment.failure_message,
                           'channel': payment.channel_requested}
            elif cache.add(f'shop-check:{payment.reference}', 1, STATUS_CHECK_SECONDS):
                found = {}
                tx = verify_transaction(payment.reference, failure=found)
                if tx is not None:
                    services.confirm_payment(tx, payment.reference)
                elif found.get('status') in FINAL_FAILURES:
                    services.record_failure(payment, found)
                    failure = found
        services.expire_due_orders()
        order = _order_qs().get(pk=order.pk)
        return Response(status_json(order, failure))


class OrderCancelView(APIView):
    """POST shop/orders/<ref>/cancel/ — before packing only. A paid order
    cancelled is refunded in full by the shop (D-76)."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [AllowAny]

    def post(self, request, reference):
        order = _get_order(request, reference)
        if order is None:
            return Response({'detail': 'Not found.'}, status=404)
        try:
            services.cancel_by_customer(order)
        except services.OrderRefused as e:
            return Response({'code': e.code, 'detail': e.detail}, status=409)
        return Response(order_json(request, _order_qs().get(pk=order.pk)))


class OrderReceiptPdfView(APIView):
    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [AllowAny]

    def get(self, request, reference):
        order = _get_order(request, reference)
        if order is None or not order.is_paid:
            return Response({'detail': 'Not found.'}, status=404)
        services.issue_receipt_number(order)
        response = HttpResponse(receipts.render_pdf(order), content_type='application/pdf')
        response['Content-Disposition'] = f'attachment; filename="Receipt-{order.receipt_number}.pdf"'
        return response
