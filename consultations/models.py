"""Consultations (design 11): a private one-to-one conversation, in person
at a centre or by video.

A member asks for a time from the free slots (D-25, D-257); the office
confirms it, or proposes another time the member must accept (it never
changes silently). A member may move or cancel up to 24 hours before
(D-23). Every change is written to :class:`ConsultationEvent`, with who
made it.
"""
from datetime import date, timedelta

from django.conf import settings
from django.db import models
from django.utils import timezone

from members.models import Contact

# How long one consultation lasts (D-25), and the slot grid it books on.
SLOT_MINUTES = 30


class ConsultationHours(models.Model):
    """When consultations can be booked: a weekday and a time range, at a
    centre or (centre blank) by video. Slots of :data:`SLOT_MINUTES` are cut
    from each range. Managed in JCFAdmin (D-25)."""

    class Weekday(models.IntegerChoices):
        MONDAY = 0, 'Monday'
        TUESDAY = 1, 'Tuesday'
        WEDNESDAY = 2, 'Wednesday'
        THURSDAY = 3, 'Thursday'
        FRIDAY = 4, 'Friday'
        SATURDAY = 5, 'Saturday'
        SUNDAY = 6, 'Sunday'

    centre = models.ForeignKey(
        'centres.Centre', null=True, blank=True, on_delete=models.CASCADE,
        related_name='consultation_hours',
        help_text='Leave blank for video (remote) consultations.')
    weekday = models.PositiveSmallIntegerField(choices=Weekday.choices)
    starts = models.TimeField(help_text='First slot starts at this time.')
    ends = models.TimeField(help_text='The last slot ends by this time.')
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['centre__name', 'weekday', 'starts']
        verbose_name = 'consultation hours'
        verbose_name_plural = 'consultation hours'

    def __str__(self):
        where = self.centre.name if self.centre_id else 'Video'
        return f'{where} · {self.get_weekday_display()} {self.starts:%H:%M}–{self.ends:%H:%M}'


class Consultation(models.Model):
    class Mode(models.TextChoices):
        REMOTE = 'Remote', 'Remote'
        ONSITE = 'Onsite', 'Onsite'

    class Status(models.TextChoices):
        REQUESTED = 'requested', 'Requested'
        # The office suggested another time; the member's answer is needed.
        PROPOSED = 'proposed', 'New time proposed'
        CONFIRMED = 'confirmed', 'Confirmed'
        COMPLETED = 'completed', 'Completed'
        CANCELLED = 'cancelled', 'Cancelled'

    class Topic(models.TextChoices):
        PRACTICE = 'practice', 'My practice'
        PERSONAL = 'personal', 'Personal life'
        HEALTH = 'health', 'Health & wellbeing'
        PATH = 'path', 'The path'
        OTHER = 'other', 'Something else'

    class Actor(models.TextChoices):
        MEMBER = 'member', 'Member'
        OFFICE = 'office', 'Office'

    class CancelReason(models.TextChoices):
        CANT_MAKE = 'cant_make', 'Can’t make that time'
        NOT_NEEDED = 'not_needed', 'No longer needed'
        OTHER = 'other', 'Something else'
        # An unanswered request or proposal whose time passed (D-259).
        RELEASED = 'released', 'Released (no answer)'
        OFFICE = 'office', 'Cancelled by the office'

    class Source(models.TextChoices):
        APP = 'app', 'App'
        STAFF = 'staff', 'Staff'

    ACTIVE = (Status.REQUESTED, Status.PROPOSED, Status.CONFIRMED)

    contact = models.ForeignKey(Contact, on_delete=models.CASCADE, related_name='consultations')
    mode = models.CharField(max_length=10, choices=Mode.choices)
    centre = models.ForeignKey(
        'centres.Centre', null=True, blank=True, on_delete=models.SET_NULL,
        related_name='consultations')
    # The day, kept for the staff list and for bookings made without a time.
    scheduled_date = models.DateField()
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.CONFIRMED)
    source = models.CharField(max_length=5, choices=Source.choices, default=Source.STAFF)

    # What the member wrote. Seen only by the member and the consultation
    # team; never in a notification (design 11.2).
    topic = models.CharField(max_length=10, choices=Topic.choices, blank=True)
    note = models.TextField(blank=True, help_text='Reason / notes from the member.')
    first_time = models.BooleanField(null=True, blank=True)
    contact_phone = models.CharField(
        max_length=32, blank=True,
        help_text='Where to reach the member, if not the profile phone.')

    # Times. `starts_at` is the confirmed time. `requested_start` is the
    # time the member asked for: a new request, or — while confirmed — a
    # move waiting for the office (the confirmed time is kept until then).
    starts_at = models.DateTimeField(null=True, blank=True)
    requested_start = models.DateTimeField(null=True, blank=True)
    duration_minutes = models.PositiveSmallIntegerField(default=SLOT_MINUTES)

    # The office's suggestion, waiting for the member (status PROPOSED).
    proposed_start = models.DateTimeField(null=True, blank=True)
    proposal_note = models.CharField(
        max_length=300, blank=True,
        help_text='Shown to the member with the new time.')
    answer_by = models.DateTimeField(
        null=True, blank=True,
        help_text='Without an answer by then, the request is released.')

    # Where, once confirmed.
    location_note = models.CharField(
        max_length=255, blank=True, help_text='e.g. "Ask at the front desk".')
    meeting_url = models.URLField(
        blank=True, help_text='Video link; shown in the app from 15 minutes before.')

    cancelled_by = models.CharField(max_length=6, choices=Actor.choices, blank=True)
    cancel_reason = models.CharField(max_length=10, choices=CancelReason.choices, blank=True)
    cancel_note = models.CharField(max_length=300, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)

    follow_up_of = models.ForeignKey(
        'self', null=True, blank=True, on_delete=models.SET_NULL,
        related_name='follow_ups')
    # The consultant's own notes. Never sent to the app (design 11.11).
    staff_notes = models.TextField(blank=True)

    done = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['scheduled_date', 'starts_at', 'requested_start']

    def __str__(self):
        return f"Consultation: {self.contact.full_name}"

    @property
    def is_today(self):
        return self.scheduled_date == date.today()

    @property
    def is_remote(self):
        return self.mode == self.Mode.REMOTE

    @property
    def current_start(self):
        """The time the member holds now: confirmed, else asked for."""
        return self.starts_at or self.requested_start

    @property
    def pending_start(self):
        """A move waiting for the office while the confirmed time stands."""
        if self.status == self.Status.CONFIRMED and self.starts_at and self.requested_start:
            return self.requested_start
        return None

    @property
    def ends_at(self):
        start = self.current_start
        return start + timedelta(minutes=self.duration_minutes) if start else None

    @property
    def needs_office(self):
        """Waiting on staff: a new request, or a move to confirm."""
        return self.status == self.Status.REQUESTED or self.pending_start is not None

    def is_upcoming(self, now=None):
        now = now or timezone.now()
        if self.status not in self.ACTIVE:
            return False
        times = [t for t in (self.current_start, self.proposed_start) if t]
        if not times:
            return self.scheduled_date >= timezone.localdate(now)
        return max(times) + timedelta(minutes=self.duration_minutes) > now


class ConsultationEvent(models.Model):
    """One step in a consultation's history: what changed, when, and who
    changed it (the member, or a named staff user)."""

    class Kind(models.TextChoices):
        REQUESTED = 'requested', 'Request sent'
        CONFIRMED = 'confirmed', 'Confirmed'
        PROPOSED = 'proposed', 'New time suggested'
        ACCEPTED = 'accepted', 'New time accepted'
        CHANGE_REQUESTED = 'change_requested', 'Asked for a new time'
        RESCHEDULED = 'rescheduled', 'New time confirmed'
        CHANGE_DECLINED = 'change_declined', 'New time declined'
        CANCELLED = 'cancelled', 'Cancelled'
        RELEASED = 'released', 'Released'
        COMPLETED = 'completed', 'Completed'

    consultation = models.ForeignKey(Consultation, on_delete=models.CASCADE, related_name='events')
    kind = models.CharField(max_length=20, choices=Kind.choices)
    actor = models.CharField(max_length=6, choices=Consultation.Actor.choices)
    staff_user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name='+')
    # The time this step was about (the asked-for, proposed or new time).
    starts_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['created_at', 'id']

    def __str__(self):
        return f'{self.get_kind_display()} · consultation {self.consultation_id}'
