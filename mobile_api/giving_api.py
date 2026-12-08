"""Giving in the app (design section 18).

18.1–18.4  `giving/home/`, `giving/causes/`, `giving/causes/<slug>/`,
           `giving/plans/` — guests too.
18.5–18.10 `giving/give/` starts a one-time gift through the shared checkout
           (method → Paystack page → status polling); `giving/give/<ref>/
           status/` is polled and records a paid gift exactly as the webhook
           does. Only the server decides paid or failed (D-231).
18.11      `giving/receipts/<ref>/` (+ `.pdf`): the receipt by its Paystack
           reference, which only the giver's device holds; a member's gift
           is never shown to anyone else.
18.12–16   `giving/monthly/…` — monthly partnerships (causes.monthly).
18.17–20   `giving/mine/…` — a member's giving: summary, history, a gift,
           receipts and the yearly summary PDF / email.

Every rule of causes.services still holds: one Paystack reference is one
Donation, the cause and member come from the transaction's metadata (set
here when the payment starts, never from whoever polls), and programme
registration payments are never recorded as gifts.
"""
import logging
from decimal import Decimal, InvalidOperation

from django.core.cache import cache
from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.mail import EmailMessage
from django.core.validators import validate_email
from django.conf import settings
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.html import strip_tags
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from causes import monthly, receipts, services
from causes.models import Cause, CauseCategory, Donation, GivingPlan, MonthlyGift
from causes.paystack import CHANNELS, initialize_transaction, verify_transaction

from .authentication import IsSignedIn, MobileTokenAuthentication
from .live_catalog_api import FINAL_FAILURES, STATUS_CHECK_SECONDS, gift_status_json
from .programs_api import payment_return_url

logger = logging.getLogger(__name__)

# The amounts offered when a cause sets none (18.4).
STANDARD_AMOUNTS = (50, 100, 200, 500, 1000)
# The days offered for a monthly gift (18.13); any 1–28 is accepted.
STANDARD_DAYS = (1, 15, 25)
MIN_GIFT = Decimal('1')
MAX_GIFT = Decimal('100000')
HOME_CAUSES = 4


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


def _amounts(values):
    out = []
    for value in values or []:
        try:
            amount = Decimal(str(value))
        except (InvalidOperation, TypeError):
            continue
        if MIN_GIFT <= amount <= MAX_GIFT:
            out.append(str(int(amount)) if amount == amount.to_integral() else str(amount.quantize(Decimal('0.01'))))
    return out


# --- Causes ------------------------------------------------------------------

def cause_json(request, cause):
    has_goal = cause.type == Cause.CauseType.SPECIFIC and cause.goal_amount > 0
    raised = cause.raised_amount
    return {
        'id': cause.id,
        'slug': cause.slug,
        'title': cause.title,
        'description': cause.description,
        'image_url': _image(request, cause.image),
        'type': cause.type,
        'category': cause.category.name if cause.category else '',
        'currency': cause.currency,
        'has_goal': has_goal,
        'goal_amount': str(cause.goal_amount),
        'raised_amount': str(raised),
        'progress_percent': cause.progress_percent,
        'goal_reached': has_goal and raised >= cause.goal_amount,
        'givers_count': cause.givers_count,
        'impact_statement': cause.impact_statement,
        'is_featured': cause.is_featured,
    }


def cause_detail_json(request, cause):
    data = cause_json(request, cause)
    update = cause.latest_update
    impacts = []
    for item in cause.amount_impacts or []:
        if isinstance(item, dict) and item.get('text'):
            amounts = _amounts([item.get('amount')])
            if amounts:
                impacts.append({'amount': amounts[0], 'text': str(item['text'])[:200]})
    data.update({
        'content': strip_tags(cause.content or '').strip(),
        'latest_update': {
            'body': update.body, 'posted_at': update.posted_at.isoformat(),
        } if update else None,
        'suggested_amounts': _amounts(cause.suggested_amounts) or _amounts(STANDARD_AMOUNTS),
        'amount_impacts': impacts,
    })
    return data


def _open_causes():
    return Cause.objects.filter(is_active=True).select_related('category')


def plan_json(plan):
    return {
        'id': plan.id, 'name': plan.name, 'amount': str(plan.amount),
        'currency': plan.currency, 'description': plan.description,
        'highlighted': plan.is_highlighted,
    }


def _plans():
    return [plan_json(p) for p in GivingPlan.objects.filter(is_active=True)]


class GiveHomeView(APIView):
    """GET giving/home/ (18.1): the featured cause, the first causes, and —
    for a member — this year's total and the monthly partnership."""

    authentication_classes = [MobileTokenAuthentication]  # optional
    permission_classes = [AllowAny]

    def get(self, request):
        causes = list(_open_causes())
        featured = next((c for c in sorted(causes, key=lambda c: c.updated_at, reverse=True)
                         if c.is_featured), None)
        rest = [c for c in causes if c is not featured][:HOME_CAUSES]
        contact = _contact(request)
        me = None
        if contact is not None:
            year = timezone.localdate().year
            gifts = _year_gifts(contact, year)
            gift = monthly.current_for(contact)
            me = {
                'year': year,
                'year_total': str(sum((g.amount for g in gifts), Decimal('0'))),
                'currency': 'GHS',
                'monthly': monthly_json(gift) if gift else None,
            }
        return Response({
            'featured': cause_json(request, featured) if featured else None,
            'causes': [cause_json(request, c) for c in rest],
            'causes_count': len(causes),
            'standard_amounts': _amounts(STANDARD_AMOUNTS),
            'me': me,
        })


class GiveCausesView(APIView):
    """GET giving/causes/?category= (18.2) with the category chips."""

    authentication_classes = []
    permission_classes = [AllowAny]

    def get(self, request):
        qs = _open_causes()
        category = str(request.query_params.get('category') or '').strip()
        if category:
            qs = qs.filter(category__slug=category)
        used = CauseCategory.objects.filter(causes__is_active=True).distinct()
        return Response({
            'results': [cause_json(request, c) for c in qs],
            'categories': [{'slug': c.slug, 'name': c.name} for c in used],
        })


class GiveCauseDetailView(APIView):
    """GET giving/causes/<slug>/ (18.3): progress, givers, latest update,
    the amounts and what they do (18.4)."""

    authentication_classes = []
    permission_classes = [AllowAny]

    def get(self, request, slug):
        cause = get_object_or_404(_open_causes(), slug=slug)
        return Response(cause_detail_json(request, cause))


class GivePlansView(APIView):
    """GET giving/plans/ (18.12): the server's monthly plans (D-67) and the
    days offered."""

    authentication_classes = []
    permission_classes = [AllowAny]

    def get(self, request):
        return Response({
            'plans': _plans(),
            'days': list(STANDARD_DAYS),
            'min_amount': str(MIN_GIFT),
            'max_amount': str(MAX_GIFT),
            'currency': 'GHS',
        })


# --- One-time gift -------------------------------------------------------------

def _amount(value):
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, TypeError):
        return None
    if not (MIN_GIFT <= amount <= MAX_GIFT):
        return None
    return amount.quantize(Decimal('0.01'))


def _phone(value):
    """A valid phone number in E.164, else ''."""
    value = str(value or '').strip()
    if not value:
        return ''
    try:
        import phonenumbers

        number = phonenumbers.parse(value, 'GH')
        if phonenumbers.is_valid_number(number):
            return phonenumbers.format_number(number, phonenumbers.PhoneNumberFormat.E164)
    except Exception:
        pass
    return None


class GiveStartView(APIView):
    """POST giving/give/ {amount, cause_id?, channel?, email?, name?,
    phone?, is_anonymous?} -> Paystack authorization_url, reference,
    callback_url (18.5–18.7).

    The cause, the member (when signed in), the guest's name and phone and
    the anonymous choice go into the transaction's metadata, so the status
    check and the webhook record the same gift."""

    authentication_classes = [MobileTokenAuthentication]  # optional
    permission_classes = [AllowAny]

    def post(self, request):
        contact = _contact(request)
        amount = _amount(request.data.get('amount'))
        if amount is None:
            return Response({'code': 'bad_amount',
                             'amount': 'Enter an amount from GHS 1 to GHS 100,000.'}, status=400)

        email = str(request.data.get('email') or '').strip()
        if contact is not None and contact.email:
            email = contact.email
        try:
            validate_email(email)
        except DjangoValidationError:
            return Response({'code': 'bad_email', 'email': 'Enter an email for the receipt.'}, status=400)

        name = str(request.data.get('name') or '').strip()[:120]
        if contact is None and not name:
            return Response({'code': 'bad_name', 'name': 'Enter your name.'}, status=400)
        phone = _phone(request.data.get('phone'))
        if phone is None:
            return Response({'code': 'bad_phone', 'phone': 'Enter a valid phone number.'}, status=400)

        channel = str(request.data.get('channel') or '').strip()
        if channel and channel not in CHANNELS:
            return Response({'code': 'bad_channel',
                             'channel': f'Choose one of: {", ".join(CHANNELS)}.'}, status=400)

        metadata = {
            'kind': 'donation',
            'is_anonymous': services._truthy(request.data.get('is_anonymous', False)),
            'custom_fields': [],
        }
        cause_id = request.data.get('cause_id')
        if cause_id not in (None, ''):
            cause = Cause.objects.filter(id=cause_id, is_active=True).first() \
                if str(cause_id).isdigit() else None
            if cause is None:
                return Response({'code': 'cause_closed', 'cause_id': 'Choose an open cause.'}, status=400)
            metadata['cause_id'] = cause.id
            metadata['custom_fields'].append(
                {'display_name': 'Cause', 'variable_name': 'cause_id', 'value': cause.id})
        if contact is not None:
            metadata['contact_id'] = contact.id
        else:
            metadata['donor_name'] = name
            if phone:
                metadata['donor_phone'] = phone

        callback_url = payment_return_url(request)
        data = initialize_transaction(
            email, int(amount * 100), metadata=metadata,
            callback_url=callback_url, channels=[channel] if channel else None)
        if data is None:
            return Response({'detail': 'Could not start payment.'}, status=502)
        return Response({
            'authorization_url': data['authorization_url'],
            'reference': data['reference'],
            'callback_url': callback_url,
            'channel': channel,
            'amount': str(amount),
            'currency': 'GHS',
        })


def _cause_after(cause):
    """The cause's progress now (18.9 "Now 63% of the goal")."""
    if cause is None:
        return None
    has_goal = cause.type == Cause.CauseType.SPECIFIC and cause.goal_amount > 0
    return {
        'id': cause.id, 'title': cause.title, 'has_goal': has_goal,
        'raised_amount': str(cause.raised_amount),
        'goal_amount': str(cause.goal_amount),
        'progress_percent': cause.progress_percent,
    }


def donation_status_json(donation, reference, channel='', last4=''):
    data = gift_status_json(
        reference, state='confirmed', amount=donation.amount,
        currency=donation.currency,
        channel=channel or donation.payment_channel,
        last4=last4 or donation.card_last4)
    data.update({
        'receipt_number': donation.receipt_number,
        'donation_id': donation.id,
        'cause': _cause_after(donation.cause),
        'donor_name': '' if donation.is_anonymous else donation.donor_name,
        'is_anonymous': donation.is_anonymous,
    })
    return data


def _check_paystack(reference, key):
    """Ask Paystack at most every few seconds per reference. Returns
    (tx, failure, asked)."""
    failure_key = f'{key}-failure:{reference}'
    if not cache.add(f'{key}-check:{reference}', 1, STATUS_CHECK_SECONDS):
        return None, cache.get(failure_key), False
    failure = {}
    tx = verify_transaction(reference, failure=failure)
    if tx is None and failure.get('status') in FINAL_FAILURES:
        cache.set(failure_key, failure, 60 * 60)
        return None, failure, True
    return tx, None, True


class GiveStatusView(APIView):
    """GET giving/give/<reference>/status/ — polled by the checkout (18.8).
    Records a successful gift exactly as the webhook does; the app never
    decides "paid" itself."""

    authentication_classes = [MobileTokenAuthentication]  # optional
    permission_classes = [AllowAny]

    def get(self, request, reference):
        reference = str(reference).strip()[:100]
        existing = Donation.objects.filter(paystack_reference=reference).select_related('cause').first()
        if existing is not None:
            receipts.issue_number(existing)
            return Response(donation_status_json(existing, reference))
        if services.reference_not_a_gift(reference):
            return Response({'detail': 'Not found.'}, status=404)

        tx, failure, _asked = _check_paystack(reference, 'gift')
        if tx is None:
            state = 'failed' if failure else 'pending'
            return Response(gift_status_json(reference, state=state, failure=failure))
        if services.is_not_a_gift(tx, reference) or monthly.is_setup_payment(tx):
            return Response({'detail': 'Not found.'}, status=404)

        donation, _created = services.record_paystack_donation(
            tx, reference, fallback_contact=_contact(request))
        authorization = tx.get('authorization') or {}
        return Response(donation_status_json(
            donation, reference, channel=str(tx.get('channel') or ''),
            last4=str(authorization.get('last4') or '')))


# --- Gifts and receipts ---------------------------------------------------------

def _masked(value):
    value = value or ''
    return value if len(value) <= 8 else f'{value[:4]}•••{value[-3:]}'


def gift_json(donation):
    """One gift as My giving shows it (18.17–18.19)."""
    session = donation.live_session
    return {
        'id': donation.id,
        'amount': str(donation.amount),
        'currency': donation.currency,
        'status': donation.status,
        'recorded_by_office': donation.method != Donation.Method.ONLINE,
        'method': donation.method,
        'channel': donation.payment_channel,
        'last4': donation.card_last4,
        'centre': donation.centre.name if donation.centre_id else '',
        'cause': {'id': donation.cause_id, 'title': donation.cause.title} if donation.cause_id else None,
        'monthly': donation.monthly_gift_id is not None,
        'live_title': session.activity.title if session else '',
        'donated_at': donation.donated_at.isoformat(),
        'receipt_number': donation.receipt_number,
        'paystack_reference': _masked(donation.paystack_reference),
        'shown_as': receipts.shown_as(donation),
        'is_anonymous': donation.is_anonymous,
    }


def _mine(contact):
    """Every gift linked to the member that happened: given in the app, on
    the website or recorded by the office (D-69); refunds stay listed as
    refunded (D-71). Pending and failed attempts are left out."""
    return (Donation.objects.filter(contact=contact, status__in=[
        Donation.Status.COMPLETED, Donation.Status.REFUNDED])
        .select_related('cause', 'centre', 'live_session__activity')
        .order_by('-donated_at'))


def _year_gifts(contact, year):
    return [g for g in _mine(contact).filter(donated_at__year=year)
            if g.status == Donation.Status.COMPLETED]


def group_key(donation):
    """How a gift is grouped in totals (18.17, 18.20)."""
    if donation.monthly_gift_id:
        return 'monthly', 'monthly', 'Monthly partnership'
    if donation.live_session_id:
        return 'live', 'live', 'Live giving'
    if donation.cause_id:
        return f'cause-{donation.cause_id}', 'cause', donation.cause.title
    return 'general', 'general', 'Where it is needed most'


def summarise(contact, year):
    """The year's maths: completed gifts only (refunds out), the total, the
    count, and the totals by cause, largest first."""
    gifts = _year_gifts(contact, year)
    total = sum((g.amount for g in gifts), Decimal('0'))
    groups = {}
    for gift in gifts:
        key, kind, label = group_key(gift)
        group = groups.setdefault(key, {'key': key, 'kind': kind, 'label': label,
                                        'amount': Decimal('0'), 'count': 0})
        group['amount'] += gift.amount
        group['count'] += 1
    by_cause = sorted(groups.values(), key=lambda g: (-g['amount'], g['label']))
    for group in by_cause:
        group['amount'] = str(group['amount'])
    return {
        'year': year,
        'currency': 'GHS',
        'total': str(total),
        'count': len(gifts),
        'causes_count': len(by_cause),
        'by_cause': by_cause,
        'is_final': year < timezone.localdate().year,
        'gifts': gifts,
    }


def _years(contact):
    years = {d.year for d in _mine(contact).dates('donated_at', 'year')}
    years.add(timezone.localdate().year)
    return sorted(years, reverse=True)


def _year_param(request):
    try:
        year = int(request.query_params.get('year') or timezone.localdate().year)
    except (TypeError, ValueError):
        year = timezone.localdate().year
    return year


def _summary_response(contact, year):
    data = summarise(contact, year)
    gifts = data.pop('gifts')
    for gift in gifts:
        receipts.issue_number(gift)
    data['receipt_numbers'] = [g.receipt_number for g in gifts]
    return data


class MySummaryView(APIView):
    """GET giving/mine/summary/?year= (18.17, 18.20)."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsSignedIn]

    def get(self, request):
        contact = request.auth.contact
        year = _year_param(request)
        data = _summary_response(contact, year)
        gift = monthly.current_for(contact)
        data.update({
            'years': _years(contact),
            'recent': [gift_json(g) for g in _mine(contact)[:3]],
            'monthly': monthly_json(gift) if gift else None,
            'name': contact.full_name,
        })
        return Response(data)


class MyHistoryView(APIView):
    """GET giving/mine/history/?year=&cause= (18.18). `cause` is a cause id,
    or `general`, `monthly` or `live`. Refunded gifts are listed."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsSignedIn]

    def get(self, request):
        contact = request.auth.contact
        year = _year_param(request)
        qs = _mine(contact).filter(donated_at__year=year)
        options = {}
        for gift in qs:
            key, kind, label = group_key(gift)
            options.setdefault(key, {'key': key, 'kind': kind, 'label': label})
        cause = str(request.query_params.get('cause') or '').strip()
        if cause == 'monthly':
            qs = qs.exclude(monthly_gift=None)
        elif cause == 'live':
            qs = qs.filter(monthly_gift=None).exclude(live_session=None)
        elif cause == 'general':
            qs = qs.filter(monthly_gift=None, live_session=None, cause=None)
        elif cause.isdigit():
            qs = qs.filter(monthly_gift=None, live_session=None, cause_id=int(cause))
        return Response({
            'year': year,
            'years': _years(contact),
            'causes': sorted(options.values(), key=lambda o: o['label']),
            'results': [gift_json(g) for g in qs],
        })


def _my_gift(request, pk):
    return get_object_or_404(_mine(request.auth.contact), pk=pk)


class MyGiftView(APIView):
    """GET giving/mine/gifts/<id>/ (18.19)."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsSignedIn]

    def get(self, request, pk):
        gift = _my_gift(request, pk)
        receipts.issue_number(gift)
        return Response(gift_json(gift))


def _pdf_response(content, filename):
    response = HttpResponse(content, content_type='application/pdf')
    response['Content-Disposition'] = f'attachment; filename="{filename}.pdf"'
    return response


def _receipt_pdf(gift):
    receipts.issue_number(gift)
    if not gift.receipt_number:
        return Response({'detail': 'No receipt for this gift.'}, status=404)
    try:
        content = receipts.render_pdf(gift)
    except Exception:
        logger.exception('Donation receipt PDF failed for %s', gift.id)
        return Response({'detail': 'The PDF could not be made. Try again later.'}, status=503)
    return _pdf_response(content, f'Receipt-{gift.receipt_number}')


class MyGiftReceiptPdfView(APIView):
    """GET giving/mine/gifts/<id>/receipt.pdf (18.11)."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsSignedIn]

    def get(self, request, pk):
        return _receipt_pdf(_my_gift(request, pk))


def _by_reference(request, reference):
    """A gift by its Paystack reference, for the device that paid it. A
    member's gift is shown only to that member, signed in."""
    gift = get_object_or_404(
        Donation.objects.select_related('cause', 'centre', 'live_session__activity')
        .filter(status__in=[Donation.Status.COMPLETED, Donation.Status.REFUNDED]),
        paystack_reference=str(reference).strip()[:100])
    if gift.contact_id is not None:
        contact = _contact(request)
        if contact is None or contact.id != gift.contact_id:
            from django.http import Http404
            raise Http404
    return gift


class ReceiptByReferenceView(APIView):
    """GET giving/receipts/<reference>/ (18.11 after a guest's gift)."""

    authentication_classes = [MobileTokenAuthentication]  # optional
    permission_classes = [AllowAny]

    def get(self, request, reference):
        gift = _by_reference(request, reference)
        receipts.issue_number(gift)
        return Response(gift_json(gift))


class ReceiptByReferencePdfView(APIView):
    """GET giving/receipts/<reference>/receipt.pdf."""

    authentication_classes = [MobileTokenAuthentication]  # optional
    permission_classes = [AllowAny]

    def get(self, request, reference):
        return _receipt_pdf(_by_reference(request, reference))


def _summary_pdf(contact, year):
    summary = summarise(contact, year)
    rows = []
    for gift in summary['gifts']:
        receipts.issue_number(gift)
        when = timezone.localtime(gift.donated_at)
        rows.append({
            'date': f'{when.day:02d} {when:%b}',
            'receipt_number': gift.receipt_number,
            'label': group_key(gift)[2],
            'amount': gift.amount,
        })
    summary['gifts'] = rows
    return receipts.render_summary_pdf(summary, contact.full_name)


class MySummaryPdfView(APIView):
    """GET giving/mine/summary/<year>.pdf (18.20)."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsSignedIn]

    def get(self, request, year):
        try:
            content = _summary_pdf(request.auth.contact, int(year))
        except Exception:
            logger.exception('Giving summary PDF failed')
            return Response({'detail': 'The PDF could not be made. Try again later.'}, status=503)
        return _pdf_response(content, f'Giving-summary-{year}')


class MySummaryEmailView(APIView):
    """POST giving/mine/summary/<year>/email/ — the PDF to the member's own
    email (18.20 "Email it to me"). Never to an address sent by the app."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsSignedIn]

    def post(self, request, year):
        contact = request.auth.contact
        if not contact.email:
            return Response({'code': 'no_email', 'detail': 'Your record has no email.'}, status=400)
        if not cache.add(f'giving-summary-email:{contact.id}:{year}', 1, 60):
            return Response({'status': 'sent', 'email': contact.email})
        try:
            content = _summary_pdf(contact, int(year))
            message = EmailMessage(
                f'Your {year} giving summary — Jan Cosmic Foundation',
                f'Dear {contact.full_name},\n\nYour giving summary for {year} is attached, '
                'for your records.\n\nThank you for your generosity.\nJan Cosmic Foundation',
                settings.DEFAULT_FROM_EMAIL, [contact.email])
            message.attach(f'Giving-summary-{year}.pdf', content, 'application/pdf')
            message.send(fail_silently=False)
        except Exception:
            cache.delete(f'giving-summary-email:{contact.id}:{year}')
            logger.exception('Giving summary email failed for contact %s', contact.id)
            return Response({'detail': 'The email could not be sent. Try again later.'}, status=503)
        return Response({'status': 'sent', 'email': contact.email})


# --- Monthly partnership -----------------------------------------------------------

def monthly_json(gift):
    data = {
        'id': gift.id,
        'status': gift.status,
        'amount': str(gift.amount),
        'currency': gift.currency,
        'plan': {'id': gift.plan_id, 'name': gift.plan.name} if gift.plan_id else None,
        'cause': {'id': gift.cause_id, 'title': gift.cause.title} if gift.cause_id else None,
        'day_of_month': gift.day_of_month,
        'next_charge_date': gift.next_charge_date.isoformat() if gift.next_charge_date else None,
        'paused_until': gift.paused_until.isoformat() if gift.paused_until else None,
        'card': {'brand': gift.card_brand, 'last4': gift.card_last4},
        'last_failed_at': gift.last_failed_at.isoformat() if gift.last_failed_at else None,
    }
    if gift.status in (MonthlyGift.Status.ACTIVE, MonthlyGift.Status.PAUSED):
        data.update(monthly.stats(gift))
    return data


def _monthly_error(error):
    status = {'already_partner': 409, 'not_active': 409, 'paystack': 502, 'bad_months': 400}
    detail = {
        'already_partner': 'You already have a monthly partnership.',
        'not_active': 'This partnership is not running.',
        'paystack': 'Paystack could not be reached. Nothing was changed; try again.',
        'bad_months': 'Pause for 1, 2 or 3 months.',
    }
    return Response({'code': error.code, 'detail': detail.get(error.code, '')},
                    status=status.get(error.code, 400))


def _day(value):
    try:
        day = int(value)
    except (TypeError, ValueError):
        return None
    return day if 1 <= day <= 28 else None


class MonthlyView(APIView):
    """GET giving/monthly/ -> the running partnership or null.
    POST {amount, day_of_month, plan_id?, cause_id?} -> starts one: a
    card-only checkout for the first gift (18.13, D-66)."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsSignedIn]

    def get(self, request):
        gift = monthly.current_for(request.auth.contact)
        return Response({'monthly': monthly_json(gift) if gift else None})

    def post(self, request):
        contact = request.auth.contact
        if not contact.email:
            return Response({'code': 'no_email', 'detail': 'Your record has no email for receipts.'}, status=400)
        plan = None
        plan_id = request.data.get('plan_id')
        if plan_id not in (None, ''):
            plan = GivingPlan.objects.filter(id=plan_id, is_active=True).first() \
                if str(plan_id).isdigit() else None
            if plan is None:
                return Response({'code': 'bad_plan'}, status=400)
        amount = _amount(request.data.get('amount') or (plan.amount if plan else None))
        if amount is None:
            return Response({'code': 'bad_amount'}, status=400)
        day = _day(request.data.get('day_of_month'))
        if day is None:
            return Response({'code': 'bad_day', 'detail': 'Choose a day from 1 to 28.'}, status=400)
        cause = None
        cause_id = request.data.get('cause_id')
        if cause_id not in (None, ''):
            cause = Cause.objects.filter(id=cause_id, is_active=True).first() \
                if str(cause_id).isdigit() else None
            if cause is None:
                return Response({'code': 'cause_closed'}, status=400)
        callback_url = payment_return_url(request)
        try:
            gift, data = monthly.start(contact, amount=amount, day_of_month=day,
                                       cause=cause, plan=plan, callback_url=callback_url)
        except monthly.MonthlyError as error:
            return _monthly_error(error)
        return Response({
            'authorization_url': data['authorization_url'],
            'reference': data.get('reference') or gift.setup_reference,
            'callback_url': callback_url,
            'channel': 'card',
            'amount': str(amount),
            'currency': 'GHS',
            'monthly_id': gift.id,
        })


class MonthlyStatusView(APIView):
    """GET giving/monthly/<reference>/status/ — polled after the first gift.
    Confirms it as the webhook does (the gift once, then the subscription)
    and says whether the partnership started."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsSignedIn]

    def get(self, request, reference):
        gift = get_object_or_404(MonthlyGift, setup_reference=str(reference)[:100],
                                 contact=request.auth.contact)
        donation = Donation.objects.filter(paystack_reference=gift.setup_reference).first()
        if donation is None or gift.status == MonthlyGift.Status.PENDING:
            tx, failure, _asked = _check_paystack(gift.setup_reference, 'monthly')
            if tx is None and donation is None:
                state = 'failed' if failure else 'pending'
                return Response(gift_status_json(gift.setup_reference, state=state,
                                                 failure=failure, channel='card'))
            if tx is not None:
                donation, _created, _gift = monthly.confirm_setup(tx, gift.setup_reference)
                gift.refresh_from_db()
        data = donation_status_json(donation, gift.setup_reference)
        data['monthly'] = monthly_json(gift)
        data['monthly_started'] = gift.status in (MonthlyGift.Status.ACTIVE, MonthlyGift.Status.PAUSED)
        return Response(data)


def _my_monthly(request, pk):
    gift = get_object_or_404(MonthlyGift.objects.select_related('cause', 'plan'),
                             pk=pk, contact=request.auth.contact)
    return monthly.refresh_pause(gift)


class MonthlyManageView(APIView):
    """PATCH giving/monthly/<id>/ {amount?, plan_id?, cause_id? (null =
    where it's needed most), day_of_month?} (18.15)."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsSignedIn]

    def patch(self, request, pk):
        gift = _my_monthly(request, pk)
        changes = {}
        if 'plan_id' in request.data:
            plan_id = request.data.get('plan_id')
            plan = GivingPlan.objects.filter(id=plan_id, is_active=True).first() \
                if str(plan_id or '').isdigit() else None
            changes['plan'] = plan
            if plan is not None and 'amount' not in request.data:
                changes['amount'] = plan.amount
        if 'amount' in request.data:
            amount = _amount(request.data.get('amount'))
            if amount is None:
                return Response({'code': 'bad_amount'}, status=400)
            changes['amount'] = amount
            changes.setdefault('plan', None)
        if 'day_of_month' in request.data:
            day = _day(request.data.get('day_of_month'))
            if day is None:
                return Response({'code': 'bad_day'}, status=400)
            changes['day_of_month'] = day
        if 'cause_id' in request.data:
            cause_id = request.data.get('cause_id')
            if cause_id in (None, ''):
                changes['cause'] = None
            else:
                cause = Cause.objects.filter(id=cause_id, is_active=True).first() \
                    if str(cause_id).isdigit() else None
                if cause is None:
                    return Response({'code': 'cause_closed'}, status=400)
                changes['cause'] = cause
        try:
            gift = monthly.update(gift, **changes)
        except monthly.MonthlyError as error:
            return _monthly_error(error)
        return Response({'monthly': monthly_json(gift)})


class MonthlyPauseView(APIView):
    """POST giving/monthly/<id>/pause/ {months: 1|2|3} (18.16)."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsSignedIn]

    def post(self, request, pk):
        gift = _my_monthly(request, pk)
        try:
            months = int(request.data.get('months'))
        except (TypeError, ValueError):
            months = 0
        try:
            gift = monthly.pause(gift, months)
        except monthly.MonthlyError as error:
            return _monthly_error(error)
        return Response({'monthly': monthly_json(gift)})


class MonthlyResumeView(APIView):
    """POST giving/monthly/<id>/resume/."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsSignedIn]

    def post(self, request, pk):
        try:
            gift = monthly.resume(_my_monthly(request, pk))
        except monthly.MonthlyError as error:
            return _monthly_error(error)
        return Response({'monthly': monthly_json(gift)})


class MonthlyCancelView(APIView):
    """POST giving/monthly/<id>/cancel/ {reason?} — one tap (D-295)."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsSignedIn]

    def post(self, request, pk):
        gift = _my_monthly(request, pk)
        try:
            gift = monthly.cancel(gift, str(request.data.get('reason') or ''))
        except monthly.MonthlyError as error:
            return _monthly_error(error)
        return Response({'monthly': monthly_json(gift)})


class MonthlyCardLinkView(APIView):
    """GET giving/monthly/<id>/card-link/ — Paystack's page to change the
    card."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsSignedIn]

    def get(self, request, pk):
        try:
            link = monthly.card_link(_my_monthly(request, pk))
        except monthly.MonthlyError as error:
            return _monthly_error(error)
        return Response({'link': link})
