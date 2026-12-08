"""
Online Q&A & meetings (design 10) for an online Activity: RSVPs, questions
and their upvotes, and attendance.

An online session *is* an Activity (D-14) — the one schedule, audience and
reminder set. The meeting itself happens on whatever platform its link
points at (Zoom, Meet, Jitsi …, D-17); the app owns the schedule, the RSVP,
the questions and the attendance record. An activity with a LiveSession
streams inside the app (JCF Live) instead.
"""
from datetime import timedelta
from urllib.parse import urlparse

from django.conf import settings
from django.db import models
from django.utils import timezone

# Joining opens this long before the start (the stream's window too).
SESSION_JOIN_WINDOW = timedelta(minutes=15)

# How long after the end a member may still confirm attendance.
ATTENDANCE_CONFIRM_DAYS = 14

QUESTION_MAX_LENGTH = 500


def meeting_platform(url, fallback=''):
    """`(key, label)` for a joining link, read from its host (D-17): the
    app says "Open Zoom?" or "Open Google Meet?" without a platform being
    baked in. Unknown hosts fall back to the staff-typed platform name,
    then the bare host."""
    host = (urlparse(url or '').hostname or '').lower()
    if host.startswith('www.'):
        host = host[4:]
    known = [
        (('zoom.us', 'zoom.com', 'zoomgov.com'), 'zoom', 'Zoom'),
        (('meet.google.com',), 'meet', 'Google Meet'),
        (('meet.jit.si', '8x8.vc', 'jitsi'), 'jitsi', 'Jitsi Meet'),
        (('teams.microsoft.com', 'teams.live.com'), 'teams',
         'Microsoft Teams'),
        (('whereby.com',), 'whereby', 'Whereby'),
    ]
    for hosts, key, label in known:
        if any(host == h or host.endswith('.' + h) or h in host.split('.')
               for h in hosts):
            return key, label
    if fallback:
        return 'other', fallback
    return 'other', host


def session_type(activity):
    """What an online session is listed as (badge on the card)."""
    if activity.session_type:
        return activity.session_type
    return 'qa' if activity.questions_enabled else 'meeting'


def in_app_stream(activity):
    """The activity's LiveSession when it streams inside the app."""
    try:
        live = activity.live_session
    except Exception:  # RelatedObjectDoesNotExist
        return None
    return live if live is not None and not live.cancelled else None


def session_ends_at(activity):
    return activity.ends_at or activity.starts_at + timedelta(
        minutes=activity.duration_minutes)


def join_window(activity):
    return (activity.starts_at - SESSION_JOIN_WINDOW,
            session_ends_at(activity))


def join_window_open(activity, now=None):
    now = now or timezone.now()
    opens, closes = join_window(activity)
    return not activity.cancelled and opens <= now < closes


class SessionRSVP(models.Model):
    """Will you attend? Helps the hosts plan; holds no seat (10.3)."""

    class Status(models.TextChoices):
        GOING = 'going', 'Going'
        MAYBE = 'maybe', 'Maybe'
        NOT_GOING = 'not_going', "Can't make it"

    activity = models.ForeignKey(
        'activities.Activity', on_delete=models.CASCADE,
        related_name='session_rsvps')
    contact = models.ForeignKey(
        'members.Contact', on_delete=models.CASCADE,
        related_name='session_rsvps')
    status = models.CharField(max_length=10, choices=Status.choices)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['activity', 'contact'], name='uniq_session_rsvp'),
        ]
        ordering = ['created_at']
        verbose_name = 'session RSVP'

    def __str__(self):
        return f'{self.contact_id} → {self.activity_id} ({self.status})'


class SessionQuestion(models.Model):
    """A question for an online session (10.4–10.8).

    Reviewed by staff before anyone else sees it. An anonymous question
    hides the asker's name from other members, never from the hosts
    (D-20)."""

    class Status(models.TextChoices):
        PENDING = 'pending', 'In review'
        APPROVED = 'approved', 'In the queue'
        ANSWERED = 'answered', 'Answered'
        HIDDEN = 'hidden', 'Not shown'

    class Topic(models.TextChoices):
        MEDITATION = 'meditation', 'Meditation'
        DAILY_LIFE = 'daily_life', 'Daily life'
        PATH = 'path', 'The path'
        OTHER = 'other', 'Other'

    class HiddenReason(models.TextChoices):
        """Why a question is not shown — the asker always gets one
        (design 10.8)."""
        MERGED = 'merged', 'Merged with a similar question'
        NOT_REACHED = 'not_reached', 'Not reached in the time'
        OFF_TOPIC = 'off_topic', 'Outside this session'
        OTHER = 'other', 'Other'

    activity = models.ForeignKey(
        'activities.Activity', on_delete=models.CASCADE,
        related_name='session_questions')
    contact = models.ForeignKey(
        'members.Contact', on_delete=models.CASCADE,
        related_name='session_questions')
    text = models.TextField(max_length=QUESTION_MAX_LENGTH)
    topic = models.CharField(
        max_length=12, choices=Topic.choices, blank=True)
    is_anonymous = models.BooleanField(default=False)
    status = models.CharField(
        max_length=10, choices=Status.choices, default=Status.PENDING)
    approved_at = models.DateTimeField(null=True, blank=True)

    # --- hidden ---
    hidden_reason = models.CharField(
        max_length=12, choices=HiddenReason.choices, blank=True)
    hidden_note = models.CharField(
        max_length=255, blank=True,
        help_text='Shown to the asker with the reason.')
    merged_into = models.ForeignKey(
        'self', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='merged_questions')

    # --- answered ---
    answering_now = models.BooleanField(
        default=False,
        help_text='Pinned above the queue while the host answers it.')
    answered_at = models.DateTimeField(null=True, blank=True)
    answer_text = models.TextField(
        blank=True, help_text='Optional written answer.')
    answer_at_seconds = models.PositiveIntegerField(
        null=True, blank=True,
        help_text='Where the answer starts in the recording; makes the '
                  'question a chapter of it (10.13).')

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [models.Index(fields=['activity', 'status'])]

    def __str__(self):
        return f'Q{self.pk} on {self.activity_id}: {self.text[:40]}'

    @property
    def is_visible_to_all(self):
        return self.status in (self.Status.APPROVED, self.Status.ANSWERED)

    def approve(self, now=None):
        self.status = self.Status.APPROVED
        self.approved_at = self.approved_at or now or timezone.now()
        self.hidden_reason = ''
        self.hidden_note = ''
        self.merged_into = None

    def hide(self, reason, note='', merged_into=None):
        self.status = self.Status.HIDDEN
        self.answering_now = False
        self.hidden_reason = reason or self.HiddenReason.OTHER
        self.hidden_note = note[:255]
        self.merged_into = merged_into

    def mark_answered(self, answer_text=None, at_seconds=None, now=None):
        now = now or timezone.now()
        self.status = self.Status.ANSWERED
        self.answering_now = False
        self.approved_at = self.approved_at or now
        self.answered_at = self.answered_at or now
        if answer_text is not None:
            self.answer_text = answer_text
        if at_seconds is not None:
            self.answer_at_seconds = at_seconds


class SessionQuestionVote(models.Model):
    """One upvote, once per member per question; tapping again removes it
    (10.7)."""

    question = models.ForeignKey(
        SessionQuestion, on_delete=models.CASCADE, related_name='votes')
    contact = models.ForeignKey(
        'members.Contact', on_delete=models.CASCADE,
        related_name='session_question_votes')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['question', 'contact'], name='uniq_question_vote'),
        ]
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.contact_id} ↑ Q{self.question_id}'


class SessionAttendance(models.Model):
    """Who attended an online session (10.12, D-19).

    For an outside meeting the member confirms it themselves; the host's
    list, once marked, wins. `opened_at` is when the app handed the member
    to the meeting; `returned_at` when they came back."""

    class Feedback(models.TextChoices):
        HELPFUL = 'helpful', 'Helpful'
        VERY_HELPFUL = 'very_helpful', 'Very helpful'
        HARD_TO_FOLLOW = 'hard_to_follow', 'Hard to follow'

    activity = models.ForeignKey(
        'activities.Activity', on_delete=models.CASCADE,
        related_name='session_attendance')
    contact = models.ForeignKey(
        'members.Contact', on_delete=models.CASCADE,
        related_name='session_attendance')
    opened_at = models.DateTimeField(null=True, blank=True)
    returned_at = models.DateTimeField(null=True, blank=True)
    self_confirmed = models.BooleanField(null=True, blank=True)
    self_confirmed_at = models.DateTimeField(null=True, blank=True)
    host_marked = models.BooleanField(
        null=True, blank=True,
        help_text="The host's list. When set, it wins over the member's "
                  'own answer.')
    host_marked_at = models.DateTimeField(null=True, blank=True)
    host_marked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='+')
    feedback = models.CharField(
        max_length=16, choices=Feedback.choices, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['activity', 'contact'],
                name='uniq_session_attendance'),
        ]
        ordering = ['created_at']
        verbose_name_plural = 'session attendance'

    def __str__(self):
        return f'{self.contact_id} @ {self.activity_id}: {self.attended}'

    @property
    def attended(self):
        """The record's answer: the host's list wins (D-19). None until
        anyone has said."""
        if self.host_marked is not None:
            return self.host_marked
        return self.self_confirmed

    @property
    def source(self):
        if self.host_marked is not None:
            return 'host'
        if self.self_confirmed is not None:
            return 'self'
        return ''


__all__ = [
    'SESSION_JOIN_WINDOW', 'ATTENDANCE_CONFIRM_DAYS', 'QUESTION_MAX_LENGTH',
    'meeting_platform', 'session_type', 'in_app_stream', 'session_ends_at',
    'join_window', 'join_window_open',
    'SessionRSVP', 'SessionQuestion', 'SessionQuestionVote',
    'SessionAttendance',
]
