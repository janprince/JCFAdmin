"""Volunteering (design 16): signing up for shifts, cancelling, staff
decisions and service hours. Shared by the mobile API, the dashboard and
tests.

- A sign-up holds a place whether it is confirmed or waiting (D-286), so a
  shift never ends up with more people than places.
- A role that needs approval (D-57) starts each sign-up as `pending`; the
  coordinator confirms or declines it in the dashboard.
- Hours from a shift are recorded, already confirmed, when staff mark the
  shift done; hours logged by hand wait for staff (D-58, D-290).
"""
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.utils import timezone

from engagement.notify import deliver, notification_data

from .models import ServiceHours, VolunteerShift, VolunteerSignup

MAX_LOGGED_HOURS = Decimal('12')
LOG_WINDOW_DAYS = 90


class VolunteerError(Exception):
    def __init__(self, code, message, status=400):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def age_on(birth, day):
    return day.year - birth.year - ((day.month, day.day) < (birth.month, birth.day))


def _notify(signup, title, body):
    deliver(signup.contact, title, body,
            notification_data('volunteer_shift', signup_id=signup.id))


@transaction.atomic
def sign_up(contact, opportunity, shift_ids, needs_transport=False, now=None):
    """Signs [contact] up for each shift in [shift_ids]. All or nothing:
    one full or past shift refuses the whole request."""
    now = now or timezone.now()
    ids = []
    for raw in shift_ids or []:
        try:
            ids.append(int(raw))
        except (TypeError, ValueError):
            raise VolunteerError('bad_shift', 'Choose the days again.')
    ids = list(dict.fromkeys(ids))
    if not ids:
        raise VolunteerError('no_shift', 'Choose at least one day.')
    if opportunity.min_age and contact.date_of_birth:
        if age_on(contact.date_of_birth, now.date()) < opportunity.min_age:
            raise VolunteerError('too_young', f'This role is for ages {opportunity.min_age} and up.')

    shifts = list(VolunteerShift.objects.select_for_update()
                  .filter(opportunity=opportunity, id__in=ids))
    if len(shifts) != len(ids):
        raise VolunteerError('bad_shift', 'One of those days is no longer offered.')
    status = (VolunteerSignup.Status.PENDING if opportunity.needs_approval
              else VolunteerSignup.Status.CONFIRMED)
    created = []
    for shift in shifts:
        if shift.is_cancelled or shift.starts_at <= now:
            raise VolunteerError('closed', 'One of those days is no longer open.')
        existing = VolunteerSignup.objects.filter(shift=shift, contact=contact).first()
        if existing and existing.status in VolunteerSignup.HOLDING:
            raise VolunteerError('already', 'You are already down for one of those days.')
        if shift.is_full:
            raise VolunteerError('full', 'One of those days has just filled up.')
        transport = bool(needs_transport and shift.transport_note)
        if existing:
            existing.status = status
            existing.needs_transport = transport
            existing.cancelled_at = None
            existing.decided_at = None
            existing.decided_by = None
            existing.save()
            created.append(existing)
        else:
            created.append(VolunteerSignup.objects.create(
                shift=shift, contact=contact, status=status, needs_transport=transport))
    return created


@transaction.atomic
def cancel(signup, now=None):
    """"I can't come" (16.7): frees the place. Not once the shift began."""
    now = now or timezone.now()
    if signup.status not in VolunteerSignup.HOLDING:
        raise VolunteerError('not_active', 'This sign-up is not active.')
    if signup.shift.starts_at <= now:
        raise VolunteerError('started', 'This shift has already started.')
    signup.status = VolunteerSignup.Status.CANCELLED
    signup.cancelled_at = now
    signup.save(update_fields=['status', 'cancelled_at'])
    return signup


@transaction.atomic
def confirm(signup, staff_user):
    if signup.status == VolunteerSignup.Status.CONFIRMED:
        return signup
    if signup.status != VolunteerSignup.Status.PENDING:
        raise VolunteerError('not_pending', 'Only a waiting sign-up can be confirmed.')
    signup.status = VolunteerSignup.Status.CONFIRMED
    signup.decided_at = timezone.now()
    signup.decided_by = staff_user
    signup.save(update_fields=['status', 'decided_at', 'decided_by'])
    _notify(signup, 'You’re confirmed',
            f'{signup.shift.opportunity.title}: your place is confirmed.')
    return signup


@transaction.atomic
def decline(signup, staff_user):
    if signup.status not in VolunteerSignup.HOLDING:
        raise VolunteerError('not_active', 'This sign-up is not active.')
    signup.status = VolunteerSignup.Status.DECLINED
    signup.decided_at = timezone.now()
    signup.decided_by = staff_user
    signup.save(update_fields=['status', 'decided_at', 'decided_by'])
    _notify(signup, 'About your volunteer day',
            f'{signup.shift.opportunity.title}: the coordinator couldn’t confirm this day.')
    return signup


@transaction.atomic
def cancel_shift(shift, staff_user=None):
    """Staff call a shift off: everyone holding a place is told."""
    shift.is_cancelled = True
    shift.save(update_fields=['is_cancelled'])
    for signup in shift.signups.filter(status__in=VolunteerSignup.HOLDING).select_related('contact'):
        signup.status = VolunteerSignup.Status.CANCELLED
        signup.cancelled_at = timezone.now()
        signup.save(update_fields=['status', 'cancelled_at'])
        _notify(signup, 'A volunteer day was called off',
                f'{shift.opportunity.title} on {shift.starts_at:%d %b} won’t go ahead.')


def notify_shift_changed(shift):
    """Staff moved a shift's time or meeting point (16.7 "changed")."""
    for signup in shift.signups.filter(status__in=VolunteerSignup.HOLDING).select_related('contact'):
        _notify(signup, 'Your volunteer day changed',
                f'{shift.opportunity.title}: please check the new details.')


@transaction.atomic
def complete_shift(shift, staff_user, absent_ids=()):
    """Marks a shift done and records confirmed hours for everyone who was
    confirmed and came (16.8: "recorded when the coordinator marks the
    shift done")."""
    absent = {int(i) for i in absent_ids}
    shift.completed_at = timezone.now()
    shift.save(update_fields=['completed_at'])
    recorded = []
    for signup in shift.signups.filter(status=VolunteerSignup.Status.CONFIRMED).select_related('contact'):
        if signup.id in absent or ServiceHours.objects.filter(signup=signup).exists():
            continue
        recorded.append(ServiceHours.objects.create(
            contact=signup.contact, signup=signup, opportunity=shift.opportunity,
            title=shift.opportunity.title, date=timezone.localdate(shift.starts_at),
            hours=shift.hours, source=ServiceHours.Source.SHIFT,
            status=ServiceHours.Status.CONFIRMED, decided_by=staff_user,
            decided_at=timezone.now()))
    return recorded


def parse_hours(raw):
    try:
        value = Decimal(str(raw)).quantize(Decimal('0.1'))
    except (InvalidOperation, ValueError):
        raise VolunteerError('bad_hours', 'Enter the hours you served.')
    # Half-hour steps (16.8 stepper), 0.5 – 12.
    if value <= 0 or value > MAX_LOGGED_HOURS or (value * 2) % 1 != 0:
        raise VolunteerError('bad_hours', 'Enter between ½ and 12 hours, in half hours.')
    return value


def log_hours(contact, *, title, day, hours, note='', opportunity=None, today=None):
    today = today or timezone.localdate()
    title = (title or '').strip()[:120]
    if not title:
        raise VolunteerError('no_title', 'Say what you did.')
    if not isinstance(day, date):
        try:
            day = date.fromisoformat(str(day))
        except ValueError:
            raise VolunteerError('bad_date', 'Choose the day you served.')
    if day > today or day < today - timedelta(days=LOG_WINDOW_DAYS):
        raise VolunteerError('bad_date', 'Choose a day in the last 90 days.')
    return ServiceHours.objects.create(
        contact=contact, title=title, date=day, hours=parse_hours(hours),
        note=(note or '').strip()[:300], opportunity=opportunity,
        source=ServiceHours.Source.SELF, status=ServiceHours.Status.PENDING)


def decide_hours(entry, staff_user, approve):
    if entry.status != ServiceHours.Status.PENDING:
        return entry
    entry.status = ServiceHours.Status.CONFIRMED if approve else ServiceHours.Status.DECLINED
    entry.decided_by = staff_user
    entry.decided_at = timezone.now()
    entry.save(update_fields=['status', 'decided_by', 'decided_at'])
    deliver(entry.contact,
            'Your hours are confirmed' if approve else 'About your logged hours',
            f'{entry.title}, {entry.date:%d %b}: '
            + ('thank you, they now count.' if approve else 'the coordinator couldn’t confirm these.'),
            notification_data('volunteer_hours'))
    return entry
