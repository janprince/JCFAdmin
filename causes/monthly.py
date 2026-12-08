"""Monthly partnerships on Paystack subscriptions (designs 18.12–18.16).

How a partnership runs:

1. `start` makes a pending MonthlyGift and a card-only Paystack transaction
   for the first gift (D-66: subscriptions cannot charge mobile money). The
   transaction carries `kind=monthly_gift`, the gift's id, the member and the
   cause in its metadata, like every other gift.
2. When the first gift is paid (the app's status check or the webhook,
   whichever comes first), `confirm_setup` records it as a Donation through
   `services.record_paystack_donation` (one reference = one Donation) and
   `activate` starts the subscription server-side from the card's reusable
   authorization, first charged on the chosen day next month (D-296).
3. Each monthly charge arrives as `charge.success` with Paystack's plan and
   customer; `subscription_gift_for` finds the partnership and the charge is
   recorded once per reference with the partnership's stored cause.
4. `invoice.payment_failed` tells the member; `subscription.disable` /
   `not_renew` that we did not ask for ends the partnership.

Paystack has no "change amount", "change day" or "pause": each is a new
subscription on the right plan and start date, created before the old one
is disabled, so a failure never leaves two running or none (D-297).
Cancelling disables the subscription at Paystack first; if Paystack cannot
be reached the member is asked to try again, never told it stopped when it
did not.
"""
import calendar
import logging
import uuid
from datetime import date, datetime, time
from decimal import Decimal

from django.core.cache import cache
from django.db import transaction
from django.utils import timezone

from . import paystack, services
from .models import MonthlyGift, PaystackPlan

logger = logging.getLogger(__name__)

MIN_AMOUNT = Decimal('1')
MAX_AMOUNT = Decimal('100000')
CANCEL_REASONS = ('money_tight', 'giving_another_way', 'card_changed', 'other')
KIND = 'monthly_gift'


class MonthlyError(Exception):
    """A refusal the API turns into a code: `already_partner`, `paystack`,
    `not_active`, `bad_months`."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


# --- Dates ------------------------------------------------------------------

def add_months(day_of_month, base, months):
    """The [day_of_month] (1–28) of the month [months] after [base]'s."""
    index = base.year * 12 + (base.month - 1) + months
    year, month = divmod(index, 12)
    day = min(day_of_month, calendar.monthrange(year, month + 1)[1])
    return date(year, month + 1, day)


def first_next_charge(day_of_month, today=None):
    """After the first gift today: the chosen day of next month (D-296), so
    two gifts never land in the same month."""
    return add_months(day_of_month, today or timezone.localdate(), 1)


def next_occurrence(day_of_month, today=None):
    """The chosen day's next date strictly after today (resuming)."""
    today = today or timezone.localdate()
    this_month = add_months(day_of_month, today, 0)
    return this_month if this_month > today else add_months(day_of_month, today, 1)


def _start_iso(on):
    """08:00 local on [on], as Paystack's ISO 8601 start_date."""
    return timezone.make_aware(datetime.combine(on, time(8, 0))).isoformat()


# --- Paystack plans ------------------------------------------------------

def plan_code_for(amount):
    """The Paystack plan for a monthly amount, made on first use."""
    amount = Decimal(amount).quantize(Decimal('0.01'))
    existing = PaystackPlan.objects.filter(amount=amount).first()
    if existing:
        return existing.plan_code
    data = paystack.create_plan(f'JCF monthly GHS {amount:,.2f}', int(amount * 100))
    if not data or not data.get('plan_code'):
        raise MonthlyError('paystack')
    plan, _ = PaystackPlan.objects.get_or_create(
        amount=amount, defaults={'plan_code': data['plan_code']})
    return plan.plan_code


# --- Starting ----------------------------------------------------------------

def current_for(contact):
    """The member's partnership that still runs (active or paused)."""
    gift = (MonthlyGift.objects.filter(
        contact=contact, status__in=[MonthlyGift.Status.ACTIVE, MonthlyGift.Status.PAUSED])
        .select_related('cause', 'plan').first())
    if gift is not None:
        refresh_pause(gift)
    return gift


def start(contact, *, amount, day_of_month, cause=None, plan=None, callback_url=''):
    """-> (gift, Paystack init data). Raises MonthlyError."""
    if current_for(contact) is not None:
        raise MonthlyError('already_partner')
    # Earlier set-ups never paid are dropped (kept for the record).
    MonthlyGift.objects.filter(contact=contact, status=MonthlyGift.Status.PENDING).update(
        status=MonthlyGift.Status.CANCELLED, cancel_reason='not_started',
        cancelled_at=timezone.now())

    reference = f'JCF-M-{uuid.uuid4().hex[:16].upper()}'
    gift = MonthlyGift.objects.create(
        contact=contact, plan=plan, amount=amount, cause=cause,
        day_of_month=day_of_month, setup_reference=reference,
        next_charge_date=first_next_charge(day_of_month))
    metadata = {
        'kind': KIND,
        'monthly_gift_id': gift.id,
        'contact_id': contact.id,
        'custom_fields': [
            {'display_name': 'Monthly partnership', 'variable_name': 'monthly_gift_id',
             'value': gift.id},
        ],
    }
    if cause is not None:
        metadata['cause_id'] = cause.id
        metadata['custom_fields'].append(
            {'display_name': 'Cause', 'variable_name': 'cause_id', 'value': cause.id})
    data = paystack.initialize_transaction(
        contact.email, int(Decimal(amount) * 100), reference=reference,
        metadata=metadata, callback_url=callback_url, channels=['card'])
    if data is None:
        gift.delete()
        raise MonthlyError('paystack')
    return gift, data


def is_setup_payment(tx):
    return services.metadata_value(tx, 'kind') == KIND and \
        services.metadata_value(tx, 'monthly_gift_id') is not None


def gift_for_setup(tx, reference):
    gift_id = services._as_int(services.metadata_value(tx, 'monthly_gift_id'))
    gift = MonthlyGift.objects.filter(id=gift_id).first() if gift_id else None
    if gift is None and reference:
        gift = MonthlyGift.objects.filter(setup_reference=reference).first()
    return gift


def confirm_setup(tx, reference):
    """The first gift is paid: record it (once) and start the subscription.
    Returns (donation, created, gift)."""
    gift = gift_for_setup(tx, reference)
    donation, created = services.record_paystack_donation(tx, reference, monthly_gift=gift)
    if gift is not None:
        activate(gift, tx)
    return donation, created, gift


def activate(gift, tx):
    """Start the subscription from the first gift's card. True when the
    partnership is (now or already) running."""
    with transaction.atomic():
        gift = MonthlyGift.objects.select_for_update().get(pk=gift.pk)
        if gift.status in (MonthlyGift.Status.ACTIVE, MonthlyGift.Status.PAUSED):
            return True
        if gift.status != MonthlyGift.Status.PENDING:
            return False
        authorization = tx.get('authorization') if isinstance(tx.get('authorization'), dict) else {}
        customer = tx.get('customer') if isinstance(tx.get('customer'), dict) else {}
        if not authorization.get('reusable') or authorization.get('channel', 'card') != 'card':
            return _setup_failed(gift, 'The card cannot be charged again automatically.')
        gift.paystack_authorization_code = authorization.get('authorization_code', '')
        gift.paystack_customer_code = customer.get('customer_code', '')
        gift.card_brand = str(authorization.get('brand') or authorization.get('card_type') or '')[:30]
        gift.card_last4 = str(authorization.get('last4') or '')[:4]
        try:
            plan_code = plan_code_for(gift.amount)
        except MonthlyError:
            return _setup_failed(gift, 'Paystack plan could not be made.')
        start_on = first_next_charge(gift.day_of_month)
        data = paystack.create_subscription(
            gift.paystack_customer_code or customer.get('email', ''), plan_code,
            gift.paystack_authorization_code, start_date=_start_iso(start_on))
        if not data or not data.get('subscription_code'):
            return _setup_failed(gift, 'Paystack subscription could not be created.')
        gift.paystack_plan_code = plan_code
        gift.paystack_subscription_code = data['subscription_code']
        gift.paystack_email_token = data.get('email_token', '')
        gift.next_charge_date = start_on
        gift.status = MonthlyGift.Status.ACTIVE
        gift.started_at = timezone.now()
        gift.setup_error = ''
        gift.save()
        return True


def _setup_failed(gift, why):
    logger.error('Monthly gift %s: %s', gift.id, why)
    gift.status = MonthlyGift.Status.CANCELLED
    gift.cancel_reason = 'setup_failed'
    gift.cancelled_at = timezone.now()
    gift.setup_error = why[:255]
    gift.save()
    return False


# --- Managing -------------------------------------------------------------------

def refresh_pause(gift, today=None):
    """A pause ends by itself: its new subscription starts on paused_until."""
    today = today or timezone.localdate()
    if gift.status == MonthlyGift.Status.PAUSED and gift.paused_until and gift.paused_until <= today:
        gift.status = MonthlyGift.Status.ACTIVE
        gift.paused_until = None
        gift.save(update_fields=['status', 'paused_until', 'updated_at'])
    return gift


def _resubscribe(gift, start_on):
    """Move the partnership to a new subscription (amount, day, pause or
    resume). The new one is made first; the old one is disabled after, and
    if that fails the new one is undone, so exactly one runs."""
    plan_code = plan_code_for(gift.amount)
    data = paystack.create_subscription(
        gift.paystack_customer_code or gift.contact.email, plan_code,
        gift.paystack_authorization_code, start_date=_start_iso(start_on))
    if not data or not data.get('subscription_code'):
        raise MonthlyError('paystack')
    old_code, old_token = gift.paystack_subscription_code, gift.paystack_email_token
    new_code, new_token = data['subscription_code'], data.get('email_token', '')
    if not new_token:
        new_token = (paystack.fetch_subscription(new_code) or {}).get('email_token', '')
    if old_code and not paystack.disable_subscription(old_code, old_token):
        paystack.disable_subscription(new_code, new_token)
        raise MonthlyError('paystack')
    gift.paystack_plan_code = plan_code
    gift.paystack_subscription_code = new_code
    gift.paystack_email_token = new_token
    gift.next_charge_date = start_on


def update(gift, *, amount=None, day_of_month=None, cause=..., plan=...):
    """Change amount, day or cause (18.15). Amount and day take effect from
    the next gift; the cause is ours alone, so Paystack is not involved."""
    gift = refresh_pause(gift)
    if gift.status not in (MonthlyGift.Status.ACTIVE, MonthlyGift.Status.PAUSED):
        raise MonthlyError('not_active')
    moves = False
    if amount is not None and Decimal(amount) != gift.amount:
        gift.amount = Decimal(amount)
        moves = True
    if day_of_month is not None and day_of_month != gift.day_of_month:
        gift.day_of_month = day_of_month
        moves = True
    if plan is not ...:
        gift.plan = plan
    if cause is not ...:
        gift.cause = cause
    if moves:
        if gift.status == MonthlyGift.Status.PAUSED:
            start_on = add_months(gift.day_of_month, gift.paused_until, 0)
            if start_on < gift.paused_until:
                start_on = add_months(gift.day_of_month, gift.paused_until, 1)
            gift.paused_until = start_on
        else:
            start_on = next_occurrence(gift.day_of_month)
        _resubscribe(gift, start_on)
    gift.save()
    return gift


def pause(gift, months):
    """Skip the next 1–3 gifts; it restarts by itself (18.16)."""
    if months not in (1, 2, 3):
        raise MonthlyError('bad_months')
    gift = refresh_pause(gift)
    if gift.status != MonthlyGift.Status.ACTIVE:
        raise MonthlyError('not_active')
    upcoming = gift.next_charge_date or next_occurrence(gift.day_of_month)
    if upcoming <= timezone.localdate():
        upcoming = next_occurrence(gift.day_of_month)
    restart = add_months(gift.day_of_month, upcoming, months)
    _resubscribe(gift, restart)
    gift.status = MonthlyGift.Status.PAUSED
    gift.paused_until = restart
    gift.save()
    return gift


def resume(gift):
    """End a pause early: the next gift is on the chosen day."""
    if gift.status != MonthlyGift.Status.PAUSED:
        raise MonthlyError('not_active')
    _resubscribe(gift, next_occurrence(gift.day_of_month))
    gift.status = MonthlyGift.Status.ACTIVE
    gift.paused_until = None
    gift.save()
    return gift


def cancel(gift, reason=''):
    """Stop it (one tap, never hidden). Paystack first: the member is only
    told it stopped once it has."""
    if gift.status == MonthlyGift.Status.CANCELLED:
        return gift
    if gift.paystack_subscription_code and not paystack.disable_subscription(
            gift.paystack_subscription_code, gift.paystack_email_token):
        raise MonthlyError('paystack')
    gift.status = MonthlyGift.Status.CANCELLED
    gift.cancelled_at = timezone.now()
    gift.cancel_reason = reason if reason in CANCEL_REASONS else ''
    gift.paused_until = None
    gift.next_charge_date = None
    gift.save()
    return gift


def card_link(gift):
    """Paystack's page to change the card (JCF never sees it)."""
    if not gift.paystack_subscription_code:
        raise MonthlyError('not_active')
    link = paystack.subscription_manage_link(gift.paystack_subscription_code)
    if not link:
        raise MonthlyError('paystack')
    return link


def stats(gift):
    """"Partner since March · 10 gifts · GHS 2,000" (18.15)."""
    from django.db.models import Count, Sum

    from .models import Donation

    totals = Donation.objects.filter(
        monthly_gift__contact=gift.contact, status=Donation.Status.COMPLETED,
    ).aggregate(count=Count('id'), total=Sum('amount'))
    first = MonthlyGift.objects.filter(contact=gift.contact).exclude(started_at=None) \
        .order_by('started_at').values_list('started_at', flat=True).first()
    return {
        'since': (first or gift.started_at or gift.created_at).isoformat(),
        'gifts_count': totals['count'] or 0,
        'gifts_total': str(totals['total'] or Decimal('0')),
    }


# --- Webhook ----------------------------------------------------------------

def _plan_code(data):
    plan = data.get('plan')
    if isinstance(plan, dict):
        return plan.get('plan_code') or ''
    return plan if isinstance(plan, str) else ''


def _subscription_code(data):
    sub = data.get('subscription')
    if isinstance(sub, dict):
        return sub.get('subscription_code') or ''
    return data.get('subscription_code') or ''


def subscription_gift_for(tx):
    """The partnership a subscription charge belongs to, from Paystack's
    plan and customer (and card), never from a caller. None for anything
    that is not a subscription charge."""
    plan_code = _plan_code(tx)
    if not plan_code:
        return None
    customer = tx.get('customer') if isinstance(tx.get('customer'), dict) else {}
    authorization = tx.get('authorization') if isinstance(tx.get('authorization'), dict) else {}
    gifts = MonthlyGift.objects.filter(
        paystack_plan_code=plan_code,
        status__in=[MonthlyGift.Status.ACTIVE, MonthlyGift.Status.PAUSED],
    )
    if customer.get('customer_code'):
        gifts = gifts.filter(paystack_customer_code=customer['customer_code'])
    elif customer.get('email'):
        gifts = gifts.filter(contact__email__iexact=customer['email'])
    else:
        return None
    code = authorization.get('authorization_code')
    if code and gifts.filter(paystack_authorization_code=code).exists():
        gifts = gifts.filter(paystack_authorization_code=code)
    return gifts.order_by('-started_at').first()


def record_subscription_charge(tx, reference, gift):
    """A monthly charge: recorded once, the next date moved on a month."""
    donation, created = services.record_paystack_donation(tx, reference, monthly_gift=gift)
    if created:
        MonthlyGift.objects.filter(pk=gift.pk).update(
            next_charge_date=add_months(gift.day_of_month, timezone.localdate(), 1),
            failed_count=0, updated_at=timezone.now())
    return donation, created


def handle_webhook_event(event, data):
    """Subscription events other than charge.success. Returns a short
    status for the response, or None when the event is not ours."""
    code = _subscription_code(data)
    if event == 'subscription.create':
        gift = MonthlyGift.objects.filter(paystack_subscription_code=data.get('subscription_code', '')).first()
        if gift is not None and not gift.paystack_email_token and data.get('email_token'):
            gift.paystack_email_token = data['email_token']
            gift.save(update_fields=['paystack_email_token', 'updated_at'])
        return 'subscription'
    if event in ('subscription.disable', 'subscription.not_renew'):
        code = data.get('subscription_code') or code
        gift = MonthlyGift.objects.filter(
            paystack_subscription_code=code,
            status__in=[MonthlyGift.Status.ACTIVE, MonthlyGift.Status.PAUSED]).first() if code else None
        if gift is not None:
            # Not asked for by us (we replace the code before disabling an
            # old one), e.g. the card expired: the partnership has ended.
            gift.status = MonthlyGift.Status.CANCELLED
            gift.cancel_reason = 'paystack'
            gift.cancelled_at = timezone.now()
            gift.next_charge_date = None
            gift.save()
        return 'subscription'
    if event == 'invoice.payment_failed':
        gift = MonthlyGift.objects.filter(paystack_subscription_code=code).first() if code else None
        if gift is None:
            return 'ignored'
        invoice = data.get('invoice_code') or data.get('id') or ''
        if invoice and not cache.add(f'monthly-failed:{invoice}', 1, 60 * 60 * 24 * 7):
            return 'already_processed'
        MonthlyGift.objects.filter(pk=gift.pk).update(
            failed_count=gift.failed_count + 1, last_failed_at=timezone.now())
        notify_failed(gift)
        return 'invoice_failed'
    return None


def notify_failed(gift):
    from engagement.notify import deliver, notification_data

    try:
        deliver(gift.contact, 'Your monthly gift didn’t go through',
                f'We couldn’t take your {gift.currency} {gift.amount:,.2f} monthly gift from your card. '
                'You can change the card in Monthly partnership.',
                notification_data('monthly_gift_failed'))
    except Exception:
        logger.exception('Monthly gift failure notification failed for %s', gift.id)
