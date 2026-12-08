"""Registrations: creating them with a hold, confirming, expiring, cancelling.

**Seats** (`Program.capacity`, people). Taken by confirmed registrations and
by unpaid registrations whose hold has not expired (D-15, 24 hours).

**Rooms** (`AccommodationTier`). A registration takes
ceil(people / beds_per_room) rooms (D-200: the server reserves the count;
staff assign rooms at check-in). The tier counts them in `rooms_held` while
the registration is unpaid and in `rooms_confirmed` once it is confirmed;
`Registration.rooms_reserved` is how many this registration has counted.
Rooms are always taken with one conditional UPDATE (F expressions), so two
requests can never both take the last room.

**Locks.** Every path that changes seats or rooms locks the programme row
first, then the registration, then updates the tier — the same order
everywhere, so concurrent callers queue instead of deadlocking. Counting the
seats under the programme lock is what makes the capacity check atomic.

**Expiry.** An unpaid registration expires at `expires_at`. Expiring marks it
`expired` and releases its rooms; it runs from `manage.py
expire_registrations` and lazily wherever seats or rooms are read or taken.

**Price.** `price_quote` is the one computation: the quote endpoint (7.15)
and `create_registration` both call it, so the total shown is the total
charged (D-220–D-222).

**Waitlists** (D-224). Releasing rooms (expiry, cancelling) schedules, after
the transaction commits, a notice to everyone waiting on that tier who has
not been told yet; each waitlister is told once.

**A payment for an expired (or cancelled) registration** is never lost and
never overbooks (D-207): the payment and its receipt are recorded; an expired
registration is confirmed if seats and rooms are still free, otherwise it is
left expired, flagged `paid_after_expiry` for staff (the refund goes through
the centre, D-12) and logged as an error.
"""
import io
import logging
from decimal import Decimal

import qrcode
from django.core.files.base import ContentFile
from django.db import transaction
from django.db.models import F, Q, Sum
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.utils.translation import gettext as _

from .models import (
    HOLD_DURATION, AccommodationTier, CostLineItem, Participant, Program, ReceiptCounter,
    Registration, TierWaitlist, normalize_people,
)

logger = logging.getLogger(__name__)


class ConfirmationRefused(Exception):
    """A registration could not be confirmed or created. `code` is what the
    app is told."""

    code = 'refused'


class RoomSoldOut(ConfirmationRefused):
    """The selected accommodation tier has no rooms left."""

    code = 'rooms_sold_out'


class ProgramFull(ConfirmationRefused):
    """The programme has no seats left for this many people."""

    code = 'full'


class RegistrationCancelled(ConfirmationRefused):
    """The registration was cancelled before the payment arrived."""

    code = 'cancelled'


class TooManyPeople(ConfirmationRefused):
    code = 'too_many_people'


class InvalidOptions(ValueError):
    """An add-on id that is not an active optional cost line of the
    programme."""


# ---------------------------------------------------------------------------
# Price (one computation for the quote and the registration)
# ---------------------------------------------------------------------------

def validate_options(program, participants):
    """Raise InvalidOptions when a participant chose an id that is not an
    active add-on of [program] (D-220)."""
    allowed = set(CostLineItem.objects.filter(
        program=program, is_active=True, is_optional=True).values_list('id', flat=True))
    for person in normalize_people(1, participants) if participants else []:
        unknown = person['options'] - allowed
        if unknown:
            raise InvalidOptions(sorted(unknown))


def price_quote(program, quantity=1, tier=None, participants=None):
    """-> {lines, total, people, rooms}: what `create_registration` charges
    for the same input (7.15)."""
    people = len(participants) if participants else max(1, int(quantity or 1))
    lines = program.price_lines(people, tier, participants)
    total = sum((Decimal(line['amount']) for line in lines), Decimal('0'))
    return {
        'lines': lines,
        'total': total,
        'people': people,
        'rooms': tier.rooms_needed(people) if tier is not None else 0,
    }


# ---------------------------------------------------------------------------
# Seats and rooms
# ---------------------------------------------------------------------------

def seats_taken(program, exclude=None, now=None):
    """People counted against capacity: confirmed, plus unexpired holds."""
    now = now or timezone.now()
    qs = Registration.objects.filter(program=program).filter(
        Q(status=Registration.Status.CONFIRMED)
        | Q(status=Registration.Status.PENDING, expires_at__gt=now)
    )
    if exclude is not None:
        qs = qs.exclude(pk=exclude.pk)
    return qs.aggregate(n=Sum('quantity'))['n'] or 0


def seats_left(program, now=None):
    """None when unlimited."""
    if not program.capacity:
        return None
    return max(0, program.capacity - seats_taken(program, now=now))


def _has_seats(program, people, exclude=None):
    return not program.capacity or seats_taken(program, exclude=exclude) + people <= program.capacity


def _rooms_fit(extra):
    """Q: the tier can take [extra] more rooms (0 total rooms = unlimited)."""
    return Q(total_rooms=0) | Q(total_rooms__gte=F('rooms_confirmed') + F('rooms_held') + extra)


def _release_rooms(registration):
    """Give back what the registration counts on its tier."""
    count = registration.rooms_reserved
    tier_id = registration.accommodation_tier_id
    if not count or tier_id is None:
        registration.rooms_reserved = 0
        return
    field = 'rooms_confirmed' if registration.status == Registration.Status.CONFIRMED else 'rooms_held'
    released = AccommodationTier.objects.filter(pk=tier_id, **{f'{field}__gte': count}).update(
        **{field: F(field) - count})
    if not released:
        # Counter already lower than expected (edited by hand): floor at 0.
        AccommodationTier.objects.filter(pk=tier_id).update(**{field: 0})
        logger.warning('Tier %s %s was below %s when releasing %s', tier_id, field, count, registration)
    registration.rooms_reserved = 0
    _notify_waitlist_on_commit(tier_id)


def _lock_program(program_id):
    return Program.objects.select_for_update().get(pk=program_id)


def _lock_registration(registration):
    locked = Registration.objects.select_for_update().get(pk=registration.pk)
    # Keep the caller's object in step with the row.
    registration.refresh_from_db()
    return locked


# ---------------------------------------------------------------------------
# Expiry (D-15)
# ---------------------------------------------------------------------------

def _expire_locked(program, now):
    """Expire the programme's overdue holds. The programme row must be locked."""
    expired = 0
    due = Registration.objects.select_for_update().filter(
        program=program, status=Registration.Status.PENDING, expires_at__lte=now)
    for registration in due:
        _release_rooms(registration)  # status still pending -> releases held rooms
        registration.status = Registration.Status.EXPIRED
        registration.save(update_fields=['status', 'rooms_reserved'])
        expired += 1
    return expired


def expire_due_registrations(program=None, contact=None, now=None):
    """Expire every overdue unpaid registration (optionally one programme's
    or one contact's). Returns how many expired. Each programme is handled
    in its own transaction under its row lock."""
    now = now or timezone.now()
    due = Registration.objects.filter(status=Registration.Status.PENDING, expires_at__lte=now)
    if program is not None:
        due = due.filter(program=program)
    if contact is not None:
        due = due.filter(contact=contact)
    total = 0
    for program_id in set(due.values_list('program_id', flat=True)):
        with transaction.atomic():
            locked = _lock_program(program_id)
            total += _expire_locked(locked, now)
    return total


# ---------------------------------------------------------------------------
# Creating
# ---------------------------------------------------------------------------

def participant_code(registration, position):
    return f'{registration.reference}-{position}'


def _clean_participants(contact, people, given, option_labels=None):
    """Participant 1 is the booker (from the contact unless given); the
    rest come from [given] or are "Guest n" until the app asks names.
    Each one's add-ons are kept as ids and labels (D-204)."""
    given = [p for p in (given or []) if isinstance(p, dict)]
    option_labels = option_labels or {}
    priced = normalize_people(people, given) if given else []
    rows = []
    for position in range(1, people + 1):
        data = given[position - 1] if position <= len(given) else {}
        option_ids = sorted(priced[position - 1]['options']) if position <= len(priced) else []
        name = str(data.get('full_name') or '').strip()[:255]
        if not name:
            name = contact.full_name if position == 1 else f'Guest {position}'
        age_group = data.get('age_group')
        if age_group not in Participant.AgeGroup.values:
            age_group = Participant.AgeGroup.ADULT
        rows.append({
            'position': position,
            'full_name': name,
            'age_group': age_group,
            'relationship': str(data.get('relationship') or ('self' if position == 1 else ''))[:40],
            'phone': str(data.get('phone') or (contact.phone if position == 1 and contact.phone else ''))[:40],
            'email': str(data.get('email') or (contact.email if position == 1 and contact.email else ''))[:254],
            'answers': data.get('answers') if isinstance(data.get('answers'), dict) else {},
            'option_ids': option_ids,
            'addons': [option_labels[i] for i in option_ids if i in option_labels],
        })
    return rows


def create_registration(program, contact, quantity=1, tier=None, answers=None, participants=None,
                        consented=False):
    """Create a registration holding its seats and rooms for 24 hours.

    With [participants] (the wizard's list), the people are counted from it
    and each one's add-ons are priced and kept (D-204). Raises
    TooManyPeople, ProgramFull, RoomSoldOut or InvalidOptions. The caller
    confirms a free registration straight away (confirm_registration)."""
    participants = [p for p in (participants or []) if isinstance(p, dict)] or None
    quantity = len(participants) if participants else max(1, int(quantity or 1))
    if quantity > (program.max_people_per_registration or 1):
        raise TooManyPeople()
    validate_options(program, participants)

    now = timezone.now()
    with transaction.atomic():
        locked = _lock_program(program.pk)
        _expire_locked(locked, now)
        if not _has_seats(locked, quantity):
            raise ProgramFull()

        rooms = 0
        if tier is not None:
            rooms = tier.rooms_needed(quantity)
            held = AccommodationTier.objects.filter(pk=tier.pk).filter(_rooms_fit(rooms)).update(
                rooms_held=F('rooms_held') + rooms)
            if not held:
                raise RoomSoldOut()

        quote = price_quote(locked, quantity, tier, participants)
        registration = Registration.objects.create(
            program=locked,
            contact=contact,
            quantity=quantity,
            accommodation_tier=tier,
            answers=answers or {},
            amount=quote['total'],
            currency=locked.currency,
            price_lines=quote['lines'],
            rooms_reserved=rooms,
            expires_at=now + HOLD_DURATION,
            consented_at=now if consented else None,
        )
        registration.assign_reference()
        labels = dict(CostLineItem.objects.filter(
            program=locked, is_optional=True).values_list('id', 'label'))
        Participant.objects.bulk_create([
            Participant(registration=registration, code=participant_code(registration, row['position']), **row)
            for row in _clean_participants(contact, quantity, participants, labels)
        ])
    return registration


# ---------------------------------------------------------------------------
# Payment details and receipts (D-201)
# ---------------------------------------------------------------------------

def format_receipt_number(year, number):
    return f'R-{year}-{number:05d}'


def next_receipt_number(year):
    """Call inside a transaction: the UPDATE holds the counter row until it
    commits, so concurrent payments queue and never share a number."""
    ReceiptCounter.objects.get_or_create(year=year)
    ReceiptCounter.objects.filter(year=year).update(last=F('last') + 1)
    return format_receipt_number(year, ReceiptCounter.objects.get(year=year).last)


def _paid_at(tx):
    raw = (tx or {}).get('paid_at') or (tx or {}).get('paidAt')
    value = parse_datetime(raw) if isinstance(raw, str) else None
    return value or timezone.now()


def record_payment(registration, tx, paystack_reference=''):
    """Store what was paid, with what, and give it a receipt number — once.

    Call with the registration row locked. Fields already set are kept, so
    a webhook and the app recording the same payment agree."""
    from causes.services import amount_from_tx

    fields = []
    if paystack_reference and registration.paystack_reference != paystack_reference:
        registration.paystack_reference = paystack_reference
        fields.append('paystack_reference')
    if registration.paid_at is None:
        authorization = (tx or {}).get('authorization') or {}
        registration.paid_at = _paid_at(tx)
        registration.amount_paid = amount_from_tx(tx) if tx else registration.amount
        registration.payment_channel = str((tx or {}).get('channel') or authorization.get('channel') or '')[:30]
        registration.payment_brand = str(authorization.get('brand') or authorization.get('bank') or '')[:40]
        registration.card_last4 = str(authorization.get('last4') or '')[-4:]
        fields += ['paid_at', 'amount_paid', 'payment_channel', 'payment_brand', 'card_last4']
    if not registration.receipt_number and registration.amount_paid:
        registration.receipt_number = next_receipt_number(timezone.localtime(registration.paid_at).year)
        fields.append('receipt_number')
    if fields:
        registration.save(update_fields=fields)


# ---------------------------------------------------------------------------
# Confirming
# ---------------------------------------------------------------------------

def generate_qr(registration):
    """Render the registration reference as a QR PNG into registration.qr (R2).

    Kept for older app versions; the app now draws one QR per participant
    from the participant's code."""
    img = qrcode.make(registration.reference)
    buf = io.BytesIO()
    img.save(buf, format='PNG')
    registration.qr.save(
        f'{registration.reference}.png', ContentFile(buf.getvalue()), save=False
    )


def _confirm_locked(registration, now):
    """-> None when confirmed, else the ConfirmationRefused class."""
    status = registration.status
    if status == Registration.Status.CANCELLED:
        return RegistrationCancelled

    tier = registration.accommodation_tier
    hold = registration.hold_active

    # A registration with no active hold (expired, or older than holds)
    # takes its seats again, if they are still there.
    if not hold and not _has_seats(registration.program, registration.quantity, exclude=registration):
        return ProgramFull

    need = tier.rooms_needed(registration.quantity) if tier is not None else 0
    have = registration.rooms_reserved if status == Registration.Status.PENDING else 0
    if tier is not None:
        extra = need - have
        moved = AccommodationTier.objects.filter(pk=tier.pk)
        if extra > 0:
            moved = moved.filter(_rooms_fit(extra))
        updated = moved.update(
            rooms_confirmed=F('rooms_confirmed') + need,
            rooms_held=F('rooms_held') - have,
        )
        if not updated:
            return RoomSoldOut

    registration.status = Registration.Status.CONFIRMED
    registration.confirmed_at = now
    registration.rooms_reserved = need
    if status == Registration.Status.EXPIRED:
        logger.warning('Registration %s confirmed after its hold expired (places were still free)',
                       registration.reference)
    if not registration.qr:
        generate_qr(registration)
    registration.save()
    return None


def confirm_registration(registration, paystack_reference='', tx=None):
    """Confirm a registration: seats and rooms checked atomically, payment
    recorded, QR made.

    Idempotent — confirming an already-confirmed registration is a no-op
    (the app and the Paystack webhook can arrive together: the second waits
    on the locks, sees it confirmed and takes nothing more).

    When [tx] (a successful Paystack transaction) is given, the payment and
    its receipt are recorded even if the registration cannot be confirmed;
    the refusal is raised after that is saved: RegistrationCancelled,
    ProgramFull or RoomSoldOut.
    """
    now = timezone.now()
    with transaction.atomic():
        program = _lock_program(registration.program_id)
        _expire_locked(program, now)
        _lock_registration(registration)
        if registration.status == Registration.Status.CONFIRMED:
            if tx is not None or paystack_reference:
                record_payment(registration, tx, paystack_reference)
            return registration
        if tx is not None or paystack_reference:
            record_payment(registration, tx, paystack_reference)
        registration.program = program
        refused = _confirm_locked(registration, now)
        if refused is None and registration.is_paid:
            # The member may have closed the app mid-payment: tell them
            # (once) that the place is theirs (D-233).
            _notify_confirmed_on_commit(registration.pk)
        if refused is not None and (tx is not None or paystack_reference):
            issue = (Registration.PaymentIssue.PAID_AFTER_CANCEL
                     if refused is RegistrationCancelled
                     else Registration.PaymentIssue.PAID_AFTER_EXPIRY)
            if registration.payment_issue != issue:
                registration.payment_issue = issue
                registration.save(update_fields=['payment_issue'])
            logger.error(
                'Registration %s: payment %s received but it could not be confirmed (%s); '
                'needs staff follow-up (refund through the centre, D-12)',
                registration.reference, registration.paystack_reference, refused.code)
    if refused is not None:
        raise refused()
    return registration


def _notify_confirmed_on_commit(registration_id):
    transaction.on_commit(lambda: notify_registration_confirmed(registration_id))


def notify_registration_confirmed(registration_id):
    """Tell the booker a paid registration is confirmed: an inbox
    notification and a push (best effort). Claimed with a conditional
    UPDATE on `confirmation_notified_at`, so the app's verify, the status
    poll and the webhook arriving together still send it once. Returns
    True when this call sent it."""

    now = timezone.now()
    claimed = Registration.objects.filter(
        pk=registration_id, status=Registration.Status.CONFIRMED,
        confirmation_notified_at__isnull=True,
    ).update(confirmation_notified_at=now)
    if not claimed:
        return False
    registration = Registration.objects.select_related('program', 'contact').get(pk=registration_id)
    title = _('Your place is confirmed')
    body = _('Payment received for %(program)s. Your QR cards are ready in the app.') % {
        'program': registration.program.title}
    from engagement.notify import deliver, notification_data

    data = notification_data(
        'program_registration_confirmed', reference=registration.reference,
        program_slug=registration.program.slug)
    try:
        deliver(registration.contact, title, body, data)
    except Exception:  # best effort: the registration is confirmed regardless
        logger.exception('Confirmation notice failed for registration %s', registration.reference)
    return True


# ---------------------------------------------------------------------------
# Cancelling (D-12: no refunds in the app)
# ---------------------------------------------------------------------------

def cancel_rule(registration, now=None):
    """How the member may cancel: 'allowed', 'contact_centre' or 'closed'
    (nothing to cancel, or the programme has started)."""
    now = now or timezone.now()
    if registration.status not in (Registration.Status.PENDING, Registration.Status.CONFIRMED):
        return 'closed'
    program = registration.program
    if program.starts_on and timezone.localdate(now) >= program.starts_on:
        return 'closed'
    if registration.status == Registration.Status.PENDING or not registration.is_paid:
        return 'allowed'
    if program.free_cancellation_until and now <= program.free_cancellation_until:
        return 'allowed'
    return 'contact_centre'


def cancel_registration(registration, by_staff=False):
    """Cancel and release seats and rooms. A member may only cancel when
    `cancel_rule` allows; staff may always. A paid cancellation is flagged
    `refund_due` — the refund is the centre's (D-12). Returns the registration."""
    now = timezone.now()
    with transaction.atomic():
        _lock_program(registration.program_id)
        _lock_registration(registration)
        if registration.status == Registration.Status.CANCELLED:
            return registration
        if not by_staff and cancel_rule(registration, now) != 'allowed':
            raise PermissionError('cancellation not allowed')
        _release_rooms(registration)
        registration.status = Registration.Status.CANCELLED
        registration.cancelled_at = now
        fields = ['status', 'cancelled_at', 'rooms_reserved']
        if registration.is_paid and not registration.payment_issue:
            registration.payment_issue = Registration.PaymentIssue.REFUND_DUE
            fields.append('payment_issue')
        registration.save(update_fields=fields)
    return registration


# ---------------------------------------------------------------------------
# Tier waitlists (7.14, D-224)
# ---------------------------------------------------------------------------

def join_waitlist(tier, contact, people=1):
    """Add (or update) [contact] on [tier]'s waitlist. Joining again after a
    notice waits for the next release."""
    people = max(1, int(people or 1))
    entry, created = TierWaitlist.objects.get_or_create(
        tier=tier, contact=contact, defaults={'people': people})
    if not created and (entry.people != people or entry.notified_at is not None):
        entry.people = people
        entry.notified_at = None
        entry.save(update_fields=['people', 'notified_at'])
    return entry


def leave_waitlist(tier, contact):
    return TierWaitlist.objects.filter(tier=tier, contact=contact).delete()[0] > 0


def _notify_waitlist_on_commit(tier_id):
    if tier_id is None:
        return
    transaction.on_commit(lambda: notify_waitlist(tier_id))


def notify_waitlist(tier_id):
    """Tell everyone waiting on the tier who has not been told yet that
    rooms are free again: an inbox notification, and a push when possible.
    Each entry is claimed with a conditional UPDATE, so two releases never
    tell the same person twice. Returns how many were told."""
    from engagement.notify import deliver, notification_data

    tier = AccommodationTier.objects.select_related('program').filter(pk=tier_id).first()
    if tier is None or not tier.is_active or tier.is_sold_out:
        return 0
    told = 0
    now = timezone.now()
    for entry in TierWaitlist.objects.filter(tier=tier, notified_at__isnull=True).select_related('contact'):
        if not TierWaitlist.objects.filter(pk=entry.pk, notified_at__isnull=True).update(notified_at=now):
            continue
        title = _('A room is free: %(tier)s') % {'tier': tier.name}
        body = _('A room has been released for %(program)s. Register soon: rooms go to '
                 'whoever books first.') % {'program': tier.program.title}
        data = notification_data('program_waitlist', program_slug=tier.program.slug,
                                 tier_id=tier.id)
        # deliver() keeps the inbox entry even when the push fails.
        deliver(entry.contact, title, body, data)
        told += 1
    return told
