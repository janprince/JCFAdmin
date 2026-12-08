"""Consultation rules (design 11): free slots, booking, moving, cancelling,
the office's answers and the member's notifications.

Every change goes through here so the app and the dashboard apply the same
rules and each one leaves a :class:`ConsultationEvent` behind.
"""
import calendar
import logging
from datetime import date, datetime, timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from .models import (SLOT_MINUTES, Consultation, ConsultationEvent,
                     ConsultationHours)

logger = logging.getLogger(__name__)

# A slot can be asked for from this long ahead (D-257) …
BOOKING_LEAD = timedelta(hours=24)
# … up to this many days ahead.
BOOKING_HORIZON_DAYS = 60
# Move or cancel in the app up to this long before (D-23).
CHANGE_CUTOFF = timedelta(hours=24)
# Joining a video consultation opens this long before the start (11.15).
JOIN_LEAD = timedelta(minutes=15)
# Open consultations one member may hold at once (D-260).
MAX_OPEN_PER_MEMBER = 3


def confirm_days():
    """How soon the office usually confirms, in working days (11.2, 11.8)."""
    return int(getattr(settings, 'CONSULTATION_CONFIRM_DAYS', 2))


def office_phone(consultation=None, centre=None):
    """Who to call: the centre's office, else the consultation line."""
    centre = centre or (consultation.centre if consultation else None)
    if centre is not None and centre.contact_phone:
        return str(centre.contact_phone)
    return str(getattr(settings, 'CONSULTATION_OFFICE_PHONE', ''))


class ConsultationError(Exception):
    """A rule said no. ``code`` is stable for the app; ``status`` the HTTP
    status the API answers with."""

    def __init__(self, code, message, status=400):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


# ---------------------------------------------------------------------------
# Availability
# ---------------------------------------------------------------------------

def _pool_hours(centre):
    """The active hours for a centre, or for video when ``centre`` is None."""
    rows = ConsultationHours.objects.filter(is_active=True)
    return rows.filter(centre=centre) if centre is not None else rows.filter(centre__isnull=True)


def pool_weekdays(centre):
    return sorted(set(_pool_hours(centre).values_list('weekday', flat=True)))


def _aware(day, t):
    return timezone.make_aware(datetime.combine(day, t))


def _grid(centre, day):
    """Every slot start on ``day`` for the pool, in order."""
    starts = []
    for hours in _pool_hours(centre).filter(weekday=day.weekday()):
        cursor = _aware(day, hours.starts)
        last = _aware(day, hours.ends)
        step = timedelta(minutes=SLOT_MINUTES)
        while cursor + step <= last:
            starts.append(cursor)
            cursor += step
    return sorted(set(starts))


def _taken(centre, first, last, exclude_id=None):
    """Slot starts held by open consultations of the pool between
    ``first`` and ``last``: confirmed, asked for, or proposed."""
    rows = Consultation.objects.filter(status__in=Consultation.ACTIVE)
    if centre is not None:
        rows = rows.filter(mode=Consultation.Mode.ONSITE, centre=centre)
    else:
        rows = rows.filter(mode=Consultation.Mode.REMOTE)
    if exclude_id:
        rows = rows.exclude(pk=exclude_id)
    window = (Q(starts_at__range=(first, last))
              | Q(requested_start__range=(first, last))
              | Q(proposed_start__range=(first, last)))
    taken = set()
    for row in rows.filter(window).values_list('starts_at', 'requested_start', 'proposed_start'):
        taken.update(t for t in row if t is not None)
    return taken


def bookable_range(now=None):
    now = now or timezone.now()
    first = now + BOOKING_LEAD
    last_day = timezone.localdate(now) + timedelta(days=BOOKING_HORIZON_DAYS)
    return first, last_day


def day_slots(centre, day, now=None, exclude_id=None):
    """``[(start, taken)]`` for one day; slots outside the booking window
    are left out. Taken slots stay listed, so the day reads honestly
    (11.5)."""
    now = now or timezone.now()
    first, last_day = bookable_range(now)
    if day > last_day:
        return []
    grid = [s for s in _grid(centre, day) if s >= first]
    if not grid:
        return []
    taken = _taken(centre, grid[0], grid[-1], exclude_id)
    return [(s, s in taken) for s in grid]


def month_days(centre, year, month, now=None, exclude_id=None):
    """``[(day, state)]`` for every day of a month: ``free`` (times left),
    ``full`` (every time taken) or ``closed`` (no consultations, or
    outside the booking window)."""
    now = now or timezone.now()
    out = []
    for n in range(1, calendar.monthrange(year, month)[1] + 1):
        day = date(year, month, n)
        slots = day_slots(centre, day, now, exclude_id)
        if not slots:
            out.append((day, 'closed'))
        elif all(taken for _, taken in slots):
            out.append((day, 'full'))
        else:
            out.append((day, 'free'))
    return out


def _check_slot(centre, start, now, exclude_id=None, lock=True):
    """Raises unless ``start`` is a free, bookable slot of the pool."""
    if timezone.is_naive(start):
        start = timezone.make_aware(start)
    day = timezone.localtime(start).date()
    if lock:
        # Serialise bookings for this pool's day: two members tapping the
        # same slot at once cannot both get it.
        list(_pool_hours(centre).filter(weekday=day.weekday()).select_for_update())
    slots = dict(day_slots(centre, day, now, exclude_id))
    if start not in slots:
        raise ConsultationError('not_a_slot', 'That time is not open for consultations.')
    if slots[start]:
        raise ConsultationError('slot_taken', 'That time was just taken. Please pick another.', 409)
    return start


# ---------------------------------------------------------------------------
# Stale requests (D-259)
# ---------------------------------------------------------------------------

def release_stale(queryset=None, now=None):
    """Lazily settles what time has overtaken: a request never confirmed
    whose time has passed, and a proposal left unanswered past its
    answer-by. A proposal on a confirmed booking falls back to that time."""
    now = now or timezone.now()
    rows = queryset if queryset is not None else Consultation.objects.all()
    stale_requests = rows.filter(
        status=Consultation.Status.REQUESTED, starts_at__isnull=True,
        requested_start__lte=now)
    for c in stale_requests:
        _cancel(c, Consultation.Actor.OFFICE, Consultation.CancelReason.RELEASED,
                kind=ConsultationEvent.Kind.RELEASED, now=now)
    stale_proposals = rows.filter(status=Consultation.Status.PROPOSED).filter(
        Q(answer_by__lte=now) | Q(proposed_start__lte=now))
    for c in stale_proposals:
        if c.starts_at and c.starts_at > now:
            c.status = Consultation.Status.CONFIRMED
            c.proposed_start = None
            c.proposal_note = ''
            c.answer_by = None
            c.save()
            _event(c, ConsultationEvent.Kind.RELEASED, Consultation.Actor.OFFICE)
        else:
            _cancel(c, Consultation.Actor.OFFICE, Consultation.CancelReason.RELEASED,
                    kind=ConsultationEvent.Kind.RELEASED, now=now)


# ---------------------------------------------------------------------------
# Member actions
# ---------------------------------------------------------------------------

def _event(consultation, kind, actor, staff_user=None, starts_at=None):
    return ConsultationEvent.objects.create(
        consultation=consultation, kind=kind, actor=actor,
        staff_user=staff_user, starts_at=starts_at)


def can_change(consultation, now=None):
    """Whether the member may move or cancel in the app (D-23): up to 24
    hours before the time they hold. A proposal can always be answered
    with another time until it is released."""
    now = now or timezone.now()
    if consultation.status not in Consultation.ACTIVE:
        return False
    if consultation.status == Consultation.Status.PROPOSED:
        return True
    start = consultation.current_start
    if start is None:
        return consultation.scheduled_date > timezone.localdate(now)
    return now <= start - CHANGE_CUTOFF


def change_deadline(consultation):
    start = consultation.current_start
    return start - CHANGE_CUTOFF if start else None


def _resolve_centre(mode, centre):
    if mode == Consultation.Mode.ONSITE:
        if centre is None:
            raise ConsultationError('centre_required', 'Choose a centre.')
        if not _pool_hours(centre).exists():
            raise ConsultationError('centre_closed', 'This centre does not hold consultations.')
        return centre
    if not _pool_hours(None).exists():
        raise ConsultationError('remote_closed', 'Video consultations are not open.')
    return None


@transaction.atomic
def book(contact, *, mode, start, centre=None, topic='', note='', first_time=None,
         contact_phone='', follow_up_of=None, now=None):
    """A member asks for a time (11.7). Status: requested."""
    now = now or timezone.now()
    centre = _resolve_centre(mode, centre)
    open_count = sum(1 for c in Consultation.objects.filter(
        contact=contact, status__in=Consultation.ACTIVE) if c.is_upcoming(now))
    if open_count >= MAX_OPEN_PER_MEMBER:
        raise ConsultationError(
            'too_many', 'You already have the most consultations you can book at once.', 429)
    start = _check_slot(centre, start, now)
    consultation = Consultation.objects.create(
        contact=contact, mode=mode, centre=centre,
        scheduled_date=timezone.localtime(start).date(),
        status=Consultation.Status.REQUESTED, source=Consultation.Source.APP,
        requested_start=start, duration_minutes=SLOT_MINUTES,
        topic=topic, note=note, first_time=first_time,
        contact_phone=contact_phone, follow_up_of=follow_up_of)
    _event(consultation, ConsultationEvent.Kind.REQUESTED, Consultation.Actor.MEMBER,
           starts_at=start)
    return consultation


@transaction.atomic
def reschedule(consultation, start, now=None):
    """The member asks for another time (11.13). A confirmed booking keeps
    its time until the office confirms the new one; a request not yet
    confirmed simply asks for the new time; a proposal is answered with
    it ("Pick another time", 11.12)."""
    now = now or timezone.now()
    consultation = Consultation.objects.select_for_update().get(pk=consultation.pk)
    if not can_change(consultation, now):
        raise ConsultationError(
            'too_late', 'It is too late to change this in the app. Please call the centre.', 403)
    start = _check_slot(consultation.centre if not consultation.is_remote else None,
                        start, now, exclude_id=consultation.pk)
    if consultation.starts_at and start == consultation.starts_at:
        raise ConsultationError('same_time', 'That is the time you already have.')
    consultation.requested_start = start
    consultation.proposed_start = None
    consultation.proposal_note = ''
    consultation.answer_by = None
    if consultation.starts_at:
        consultation.status = Consultation.Status.CONFIRMED
    else:
        consultation.status = Consultation.Status.REQUESTED
        consultation.scheduled_date = timezone.localtime(start).date()
    consultation.save()
    _event(consultation, ConsultationEvent.Kind.CHANGE_REQUESTED, Consultation.Actor.MEMBER,
           starts_at=start)
    return consultation


def _cancel(consultation, actor, reason, note='', staff_user=None,
            kind=ConsultationEvent.Kind.CANCELLED, now=None):
    consultation.status = Consultation.Status.CANCELLED
    consultation.cancelled_by = actor
    consultation.cancel_reason = reason
    consultation.cancel_note = note[:300]
    consultation.cancelled_at = now or timezone.now()
    consultation.proposed_start = None
    consultation.answer_by = None
    consultation.save()
    _event(consultation, kind, actor, staff_user=staff_user)
    return consultation


MEMBER_CANCEL_REASONS = (
    Consultation.CancelReason.CANT_MAKE,
    Consultation.CancelReason.NOT_NEEDED,
    Consultation.CancelReason.OTHER,
)


@transaction.atomic
def cancel_by_member(consultation, reason='', note='', now=None):
    """Cancelling asks once and frees the time (11.14)."""
    now = now or timezone.now()
    consultation = Consultation.objects.select_for_update().get(pk=consultation.pk)
    if not can_change(consultation, now):
        raise ConsultationError(
            'too_late', 'It is too late to cancel in the app. Please call the centre.', 403)
    if reason and reason not in MEMBER_CANCEL_REASONS:
        raise ConsultationError('bad_reason', 'Unknown reason.')
    return _cancel(consultation, Consultation.Actor.MEMBER, reason, note, now=now)


@transaction.atomic
def accept_proposal(consultation, now=None):
    """The member takes the office's new time (11.12): confirmed."""
    now = now or timezone.now()
    consultation = Consultation.objects.select_for_update().get(pk=consultation.pk)
    if consultation.status != Consultation.Status.PROPOSED or not consultation.proposed_start:
        raise ConsultationError('no_proposal', 'There is no new time to accept.', 409)
    if (consultation.answer_by and consultation.answer_by <= now) or consultation.proposed_start <= now:
        raise ConsultationError('proposal_expired', 'This suggestion has expired.', 409)
    start = consultation.proposed_start
    consultation.starts_at = start
    consultation.requested_start = None
    consultation.proposed_start = None
    consultation.proposal_note = ''
    consultation.answer_by = None
    consultation.scheduled_date = timezone.localtime(start).date()
    consultation.status = Consultation.Status.CONFIRMED
    consultation.save()
    _event(consultation, ConsultationEvent.Kind.ACCEPTED, Consultation.Actor.MEMBER,
           starts_at=start)
    return consultation


def join_window(consultation):
    start = consultation.starts_at
    if start is None:
        return None, None
    return start - JOIN_LEAD, start + timedelta(minutes=consultation.duration_minutes)


def join_refusal(consultation, now=None):
    """Why the video link cannot be handed over now, or '' when it can."""
    now = now or timezone.now()
    if not consultation.is_remote:
        return 'not_remote'
    if consultation.status != Consultation.Status.CONFIRMED or consultation.starts_at is None:
        return 'not_confirmed'
    opens, closes = join_window(consultation)
    if now < opens:
        return 'not_open_yet'
    if now >= closes:
        return 'ended'
    if not consultation.meeting_url:
        return 'no_link'
    return ''


# ---------------------------------------------------------------------------
# Office actions (dashboard)
# ---------------------------------------------------------------------------

@transaction.atomic
def office_confirm(consultation, staff_user, meeting_url=None, location_note=None):
    """Confirms the asked-for time: a new request, or a move."""
    consultation = Consultation.objects.select_for_update().get(pk=consultation.pk)
    if not consultation.requested_start or consultation.status not in (
            Consultation.Status.REQUESTED, Consultation.Status.CONFIRMED):
        raise ConsultationError('nothing_to_confirm', 'There is no requested time to confirm.')
    moved = consultation.starts_at is not None
    start = consultation.requested_start
    consultation.starts_at = start
    consultation.requested_start = None
    consultation.scheduled_date = timezone.localtime(start).date()
    consultation.status = Consultation.Status.CONFIRMED
    if meeting_url is not None:
        consultation.meeting_url = meeting_url
    if location_note is not None:
        consultation.location_note = location_note
    consultation.save()
    kind = ConsultationEvent.Kind.RESCHEDULED if moved else ConsultationEvent.Kind.CONFIRMED
    _event(consultation, kind, Consultation.Actor.OFFICE, staff_user, start)
    _notify_on_commit(consultation.pk, 'rescheduled' if moved else 'confirmed')
    return consultation


@transaction.atomic
def office_decline_change(consultation, staff_user):
    """Keeps the confirmed time and drops the member's asked-for move."""
    consultation = Consultation.objects.select_for_update().get(pk=consultation.pk)
    if consultation.pending_start is None:
        raise ConsultationError('nothing_to_decline', 'There is no change to decline.')
    asked = consultation.requested_start
    consultation.requested_start = None
    consultation.save()
    _event(consultation, ConsultationEvent.Kind.CHANGE_DECLINED, Consultation.Actor.OFFICE,
           staff_user, asked)
    _notify_on_commit(consultation.pk, 'change_declined')
    return consultation


@transaction.atomic
def office_propose(consultation, staff_user, start, note='', answer_by=None, now=None):
    """Suggests another time; the member must accept it (11.12)."""
    now = now or timezone.now()
    consultation = Consultation.objects.select_for_update().get(pk=consultation.pk)
    if consultation.status not in Consultation.ACTIVE:
        raise ConsultationError('closed', 'This consultation is closed.')
    if timezone.is_naive(start):
        start = timezone.make_aware(start)
    if start <= now:
        raise ConsultationError('past', 'Pick a time in the future.')
    if answer_by is None:
        # By default: a day before the suggested time, but never already
        # gone.
        answer_by = max(start - timedelta(days=1), now + timedelta(hours=2))
    elif timezone.is_naive(answer_by):
        answer_by = timezone.make_aware(answer_by)
    if answer_by > start:
        answer_by = start
    consultation.proposed_start = start
    consultation.proposal_note = note[:300]
    consultation.answer_by = answer_by
    consultation.status = Consultation.Status.PROPOSED
    consultation.save()
    _event(consultation, ConsultationEvent.Kind.PROPOSED, Consultation.Actor.OFFICE,
           staff_user, start)
    _notify_on_commit(consultation.pk, 'proposed')
    return consultation


@transaction.atomic
def office_cancel(consultation, staff_user, note=''):
    consultation = Consultation.objects.select_for_update().get(pk=consultation.pk)
    if consultation.status not in Consultation.ACTIVE:
        raise ConsultationError('closed', 'This consultation is already closed.')
    _cancel(consultation, Consultation.Actor.OFFICE, Consultation.CancelReason.OFFICE,
            note, staff_user=staff_user)
    _notify_on_commit(consultation.pk, 'cancelled')
    return consultation


@transaction.atomic
def office_complete(consultation, staff_user):
    consultation = Consultation.objects.select_for_update().get(pk=consultation.pk)
    consultation.status = Consultation.Status.COMPLETED
    consultation.done = True
    consultation.save()
    _event(consultation, ConsultationEvent.Kind.COMPLETED, Consultation.Actor.OFFICE, staff_user)
    return consultation


# ---------------------------------------------------------------------------
# Notifications (inbox + push). They say when, never what it is about.
# ---------------------------------------------------------------------------

def when_text(dt):
    """'Thu 17 Dec at 3:30 PM' in the foundation's time zone."""
    local = timezone.localtime(dt)
    hour = local.strftime('%I').lstrip('0') or '12'
    return f"{local:%a} {local.day} {local:%b} at {hour}:{local:%M} {local:%p}"


def _message(consultation, kind):
    when = when_text(consultation.starts_at) if consultation.starts_at else ''
    if kind == 'confirmed':
        return 'Consultation confirmed', f'Your consultation is on {when}.'
    if kind == 'rescheduled':
        return 'New time confirmed', f'Your consultation is now {when}.'
    if kind == 'proposed':
        return ('Your answer is needed',
                'The office suggested a new time for your consultation.')
    if kind == 'change_declined':
        return ('Your time stays the same',
                f'The office couldn’t move your consultation. It’s still on {when}.')
    if kind == 'cancelled':
        return ('Consultation cancelled',
                'The office cancelled your consultation. Open the app for details.')
    return 'Consultation update', 'Open the app for details.'


def _notify_on_commit(consultation_id, kind):
    transaction.on_commit(lambda: notify_member(consultation_id, kind))


def notify_member(consultation_id, kind):
    """An inbox notification and a push (best effort). Never mentions the
    topic or the note (design 11.16)."""
    from engagement.notify import deliver, notification_data

    consultation = Consultation.objects.select_related('contact').filter(pk=consultation_id).first()
    if consultation is None:
        return False
    title, body = _message(consultation, kind)
    data = notification_data('consultation', id=consultation.id, event=kind)
    try:
        deliver(consultation.contact, title, body, data)
    except Exception:  # best effort: the change itself is saved
        logger.exception('Consultation notice failed for consultation %s', consultation_id)
        return False
    return True
