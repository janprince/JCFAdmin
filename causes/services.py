"""Recording Paystack payments.

The website, the mobile app and the Paystack webhook all record payments
through this module, so they agree on three rules:

1. One Paystack reference is recorded once. A unique constraint backs this up,
   so a webhook and an app confirming the same payment at the same moment
   still produce a single Donation.
2. What a payment is for comes from the transaction itself (the metadata we
   attached when we started it), not from whoever calls us afterwards.
3. Programme registration payments are never recorded as donations.
4. Shop purchases (JCF Organic, section 19) are never recorded as donations
   either (D-27): `is_shop_payment` spots them by their metadata
   (`kind: shop_order`, `order_reference`) or their reference (JCF-SHOP-…),
   and `record_paystack_donation` refuses them outright.
"""
import logging
from decimal import Decimal

from django.db import IntegrityError, transaction
from django.utils import timezone

from .models import Cause, Donation

logger = logging.getLogger(__name__)


def amount_from_tx(tx):
    """Paystack amounts are in pesewas; return GHS as a Decimal."""
    return Decimal(str(tx.get('amount') or 0)) / 100


def metadata_value(tx, name):
    """Read `name` from a transaction's metadata.

    We accept a top-level key or a Paystack `custom_fields` entry (the form the
    dashboard displays). Paystack sends metadata as an empty string when none
    was set, so anything that isn't a dict counts as empty.
    """
    metadata = tx.get('metadata')
    if not isinstance(metadata, dict):
        return None
    value = metadata.get(name)
    if value not in (None, ''):
        return value
    for field in metadata.get('custom_fields') or []:
        if isinstance(field, dict) and field.get('variable_name') == name:
            value = field.get('value')
            return value if value not in (None, '') else None
    return None


def _as_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


# --- Registrations ---

def registration_for_payment(tx, reference):
    """The programme registration this payment belongs to, if any."""
    from programs.models import Registration

    registration_reference = metadata_value(tx, 'registration_reference')
    if registration_reference:
        registration = Registration.objects.filter(reference=registration_reference).first()
        if registration:
            return registration
    if reference:
        return Registration.objects.filter(paystack_reference=reference).first()
    return None


def is_registration_payment(tx, reference):
    """True when the payment is for a programme registration, not a gift."""
    return bool(metadata_value(tx, 'registration_reference')) or (
        registration_for_payment(tx, reference) is not None
    )


def reference_is_registration(reference):
    """Cheap pre-check before calling Paystack: is this reference a registration's?"""
    from programs.models import Registration

    return bool(reference) and Registration.objects.filter(paystack_reference=reference).exists()


def confirm_registration_payment(tx, reference):
    """Confirm the registration a successful payment belongs to.

    Used by the webhook so a registration is confirmed even when the app was
    closed before it could confirm it. Returns the registration, or None if no
    registration matches. Problems that need staff (underpayment, no place
    left after the hold expired, paid after cancelling) are logged as errors;
    a full payment is always recorded with its receipt (programs.services,
    D-207), so nothing is lost and nothing is overbooked.
    """
    from programs.services import ConfirmationRefused, confirm_registration

    registration = registration_for_payment(tx, reference)
    if registration is None:
        logger.error('Paystack: registration payment ref=%s matches no registration', reference)
        return None

    paid = amount_from_tx(tx)
    if paid < registration.amount:
        logger.error(
            'Paystack: ref=%s paid GHS %s for registration %s, which costs GHS %s; left pending',
            reference, paid, registration.reference, registration.amount,
        )
        return registration

    try:
        confirm_registration(registration, paystack_reference=reference, tx=tx)
    except ConfirmationRefused as refused:
        logger.error(
            'Paystack: ref=%s paid for registration %s but it could not be confirmed (%s); '
            'payment recorded, needs staff follow-up',
            reference, registration.reference, refused.code,
        )
    return registration


# --- Shop purchases (D-27) ---

class NotADonation(ValueError):
    """Raised by record_paystack_donation for a payment that is not a gift."""


def is_shop_payment(tx, reference):
    """True when the payment is a JCF Organic purchase, not a gift."""
    from shop.services import is_shop_payment as shop_payment

    return shop_payment(tx, reference)


def reference_is_shop(reference):
    """Cheap pre-check before calling Paystack: is this a shop reference?"""
    from shop.services import reference_is_shop as shop_reference

    return shop_reference(reference)


def reference_not_a_gift(reference):
    """A registration's or a shop order's reference: never a donation."""
    return reference_is_registration(reference) or reference_is_shop(reference)


def is_not_a_gift(tx, reference):
    """A registration payment or a shop purchase: never a donation."""
    return is_registration_payment(tx, reference) or is_shop_payment(tx, reference)


# --- Donations ---

def resolve_cause(tx, fallback_cause_id=None):
    """The cause a gift was for.

    The cause stored on the transaction when payment started wins. A cause sent
    afterwards (`fallback_cause_id`) is only used when the transaction carries
    none, e.g. a website checkout started in the browser.
    """
    stored_id = _as_int(metadata_value(tx, 'cause_id'))
    if stored_id is not None:
        # The gift goes where the giver chose, even if the cause closed since.
        return Cause.objects.filter(id=stored_id).first()
    fallback_id = _as_int(fallback_cause_id)
    if fallback_id is not None:
        return Cause.objects.filter(id=fallback_id, is_active=True).first()
    return None


def resolve_contact(tx, fallback_contact=None):
    """The member a gift belongs to.

    The member stored on the transaction when payment started wins. A signed-in
    caller (`fallback_contact`) is only trusted when the transaction carries no
    member and was paid with that member's own email, so nobody can claim
    someone else's payment by sending its reference.
    """
    from members.models import Contact

    stored_id = _as_int(metadata_value(tx, 'contact_id'))
    if stored_id is not None:
        contact = Contact.objects.filter(id=stored_id).first()
        if contact:
            return contact

    if fallback_contact is not None:
        paid_with = ((tx.get('customer') or {}).get('email') or '').strip().lower()
        own_email = (fallback_contact.email or '').strip().lower()
        if paid_with and own_email and paid_with == own_email:
            return fallback_contact
    return None


def _truthy(value):
    """Form posts send booleans as strings; bool('false') would be True."""
    if isinstance(value, str):
        return value.strip().lower() in ('1', 'true', 'yes', 'on')
    return bool(value)


def _donor_name(customer):
    name = ' '.join(
        part for part in (customer.get('first_name'), customer.get('last_name')) if part
    ).strip()
    return name or customer.get('email', '') or 'Anonymous'


def resolve_live_session(tx):
    """The live stream a gift was given during (S-03), from the
    transaction's `live_event_id` (the stream's activity id)."""
    from activities.live_models import LiveSession

    event_id = _as_int(metadata_value(tx, 'live_event_id'))
    if event_id is None:
        return None
    return LiveSession.objects.filter(activity_id=event_id).first()


# One on-stream thank-you per stream per this interval, however many gifts
# arrive, so giving never floods the chat.
THANK_YOU_INTERVAL_SECONDS = 60
THANK_YOU_PREFIX = 'Thank you for giving during this session.'


def thank_on_stream(donation, now=None):
    """Post a short thank-you in the stream's chat while it is live (D-243).

    It never names the giver or the amount: giving stays private however
    the giver chose to appear on their receipt. Rate-limited per stream.
    Returns the chat message, or None when nothing was posted."""
    from datetime import timedelta

    from activities.live_models import LiveChatMessage

    session = donation.live_session
    if session is None or not session.chat_enabled:
        return None
    now = now or timezone.now()
    if session.status(now) != 'live':
        return None
    recent = LiveChatMessage.objects.filter(
        session=session, role=LiveChatMessage.Role.SYSTEM,
        text__startswith=THANK_YOU_PREFIX,
        created_at__gte=now - timedelta(seconds=THANK_YOU_INTERVAL_SECONDS),
    ).exists()
    if recent:
        return None
    cause = donation.cause.title if donation.cause else ''
    text = (f'{THANK_YOU_PREFIX} A gift for {cause} just arrived.' if cause
            else f'{THANK_YOU_PREFIX} A gift just arrived.')
    return LiveChatMessage.objects.create(
        session=session, display_name='JCF', role=LiveChatMessage.Role.SYSTEM,
        text=text)



def record_paystack_donation(tx, reference, *, fallback_cause_id=None,
                             fallback_contact=None, is_anonymous=False,
                             monthly_gift=None):
    """Record a verified, successful Paystack gift exactly once.

    Returns (donation, created). If the reference is already recorded, returns
    the existing donation and created=False. Callers must check
    `is_registration_payment` first.

    A gift given during a live stream carries `live_event_id` (and the
    giver's anonymous choice) in its metadata, so the webhook records it
    against the stream exactly as the app's status check does.

    A monthly partnership's charge (`monthly_gift`, found by the server from
    the subscription, never sent by a caller) is linked to it; when the
    transaction itself carries no cause or member (Paystack's own monthly
    invoices carry no metadata of ours), the partnership's stored cause and
    member are used. Metadata on the transaction still wins.

    A recorded gift gets its receipt number (DR-YYYY-NNNNN, D-294) and, for a
    member, a receipt notification.
    """
    if is_shop_payment(tx, reference):
        # Defence in depth: every caller checks first, but a purchase must
        # never become a gift whatever path reaches here (D-27).
        raise NotADonation(f'{reference} is a shop purchase')
    existing = Donation.objects.filter(paystack_reference=reference).first()
    if existing:
        return existing, False

    contact = resolve_contact(tx, fallback_contact)
    if contact is None and monthly_gift is not None:
        contact = monthly_gift.contact
    cause = resolve_cause(tx, fallback_cause_id)
    if (cause is None and monthly_gift is not None
            and _as_int(metadata_value(tx, 'cause_id')) is None):
        cause = monthly_gift.cause
    authorization = tx.get('authorization') if isinstance(tx.get('authorization'), dict) else {}
    customer = tx.get('customer') or {}
    donor_email = (contact.email if contact and contact.email else customer.get('email', '')) or ''

    try:
        with transaction.atomic():
            donation = Donation.objects.create(
                cause=cause,
                contact=contact,
                donor_name=contact.full_name if contact else (
                    str(metadata_value(tx, 'donor_name') or '')[:255] or _donor_name(customer)),
                donor_phone=('' if contact else str(metadata_value(tx, 'donor_phone') or '')[:20]),
                donor_email=donor_email,
                amount=amount_from_tx(tx),
                currency=tx.get('currency') or 'GHS',
                method=Donation.Method.ONLINE,
                status=Donation.Status.COMPLETED,
                paystack_reference=reference,
                is_anonymous=(_truthy(is_anonymous)
                              or _truthy(metadata_value(tx, 'is_anonymous'))),
                live_session=resolve_live_session(tx),
                donated_at=tx.get('paid_at') or timezone.now(),
                payment_channel=str(tx.get('channel') or '')[:20],
                card_last4=str(authorization.get('last4') or '')[:4],
                monthly_gift=monthly_gift,
            )
    except IntegrityError:
        # Another request recorded this reference between our check and insert.
        existing = Donation.objects.filter(paystack_reference=reference).first()
        if existing is None:
            raise
        return existing, False
    if donation.live_session_id:
        try:
            thank_on_stream(donation)
        except Exception:  # never let a chat nicety undo a recorded gift
            logger.exception('Live thank-you failed for donation %s', donation.id)
    after_gift_recorded(donation)
    return donation, True


def after_gift_recorded(donation):
    """The receipt number and the member's notification (D-294). Never
    undoes a recorded gift: failures are logged for staff."""
    from . import receipts

    try:
        receipts.issue_number(donation)
    except Exception:
        logger.exception('Receipt number failed for donation %s', donation.id)
    if donation.contact_id is None:
        return
    try:
        notify_gift(donation)
    except Exception:
        logger.exception('Gift notification failed for donation %s', donation.id)


def notify_gift(donation):
    """Tell a member their gift arrived: a receipt for a one-time gift,
    "monthly gift received" for a partnership charge."""
    from engagement.notify import deliver, notification_data

    amount = f'{donation.currency} {donation.amount:,.2f}'
    to = donation.cause.title if donation.cause else 'where it is needed most'
    if donation.monthly_gift_id:
        deliver(donation.contact, 'Monthly gift received',
                f'Thank you. Your {amount} monthly gift to {to} has gone through.',
                notification_data('monthly_gift_charged', donation_id=donation.id))
    else:
        deliver(donation.contact, 'Thank you for your gift',
                f'Your {amount} gift to {to} has been received. Your receipt is ready.',
                notification_data('donation_receipt', donation_id=donation.id))
