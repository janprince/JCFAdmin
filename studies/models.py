"""
The student domain: what a JCF student is enrolled in, what they have been
assigned, the milestones they are working toward and who mentors them.

Everything here is authored by staff in the dashboard — the app never
invents an enrolment, an assignment or a milestone.

Enrolling someone also admits them to the app: Enrolment.save sets
`Contact.is_member`, which is the approval flag the website writes too.
See mobile_api/tiers.py for why that flag and not `is_student`.
"""
from datetime import timedelta

from django.conf import settings
from django.db import models
from django.utils import timezone


class Enrolment(models.Model):
    """A student's place on a programme, and the curriculum it follows."""

    class Status(models.TextChoices):
        ACTIVE = 'active', 'Active'
        PAUSED = 'paused', 'Paused'
        COMPLETED = 'completed', 'Completed'
        EXPIRED = 'expired', 'Access expired'
        SUSPENDED = 'suspended', 'Suspended'

    contact = models.ForeignKey(
        'members.Contact', on_delete=models.CASCADE, related_name='enrolments')
    program = models.ForeignKey(
        'programs.Program', on_delete=models.CASCADE,
        related_name='enrolments')
    # The curriculum the student works through. Progress is computed from
    # this series' published lessons, never stored as a stale number.
    series = models.ForeignKey(
        'teachings.TeachingSeries', on_delete=models.SET_NULL,
        null=True, blank=True, related_name='enrolments')

    cohort = models.CharField(
        max_length=120, blank=True,
        help_text='e.g. "Cohort 3" or "January intake".')
    status = models.CharField(
        max_length=12, choices=Status.choices, default=Status.ACTIVE)
    is_primary = models.BooleanField(
        default=False,
        help_text='Shown in the app hero when a student has several.')
    access_expires_at = models.DateTimeField(null=True, blank=True)
    last_accessed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-is_primary', '-last_accessed_at', '-created_at']
        constraints = [
            models.UniqueConstraint(
                fields=['contact', 'program'], name='uniq_enrolment'),
        ]

    @property
    def is_open(self):
        """Only an active, unexpired enrolment may be continued."""
        if self.status != self.Status.ACTIVE:
            return False
        expires = self.access_expires_at
        return expires is None or expires > timezone.now()

    def lessons(self):
        from teachings.models import Teaching
        if self.series_id is None:
            return []
        return list(
            self.series.teachings.filter(status=Teaching.Status.PUBLISHED)
            .select_related('module', 'prerequisite')
            .order_by('order', 'id'))

    def save(self, *args, **kwargs):
        """Creating an enrolment admits the contact to the app.

        Enrolling someone is JCF saying they belong here, but nothing used
        to write that down: a person could have a programme, a curriculum,
        assignments and a mentor, and still be refused at the sign-in
        screen because no one had ticked a box on their contact record.

        Only on creation, and only the approval flag. Re-saving an
        enrolment must not re-admit someone staff have since unflagged,
        and `is_active` is a deliberate staff decision that is not ours
        to overturn.
        """
        creating = self._state.adding
        super().save(*args, **kwargs)
        if creating and not self.contact.is_member:
            self.contact.is_member = True
            self.contact.save(update_fields=['is_member'])

    def __str__(self):
        return f'{self.contact.full_name} — {self.program.title}'


class PracticeAssignment(models.Model):
    """A practice a student has been asked to do, optionally by a date.

    Status is derived from the timestamps rather than stored, so a row can
    never disagree with itself.
    """

    class Status(models.TextChoices):
        NOT_STARTED = 'not_started', 'Not started'
        IN_PROGRESS = 'in_progress', 'In progress'
        COMPLETED = 'completed', 'Completed'
        DUE_SOON = 'due_soon', 'Due soon'
        OVERDUE = 'overdue', 'Overdue'
        EXCUSED = 'excused', 'Excused'

    DUE_SOON_WINDOW = timedelta(days=2)

    contact = models.ForeignKey(
        'members.Contact', on_delete=models.CASCADE,
        related_name='practice_assignments')
    practice = models.ForeignKey(
        'practices.Practice', on_delete=models.CASCADE,
        related_name='assignments')
    enrolment = models.ForeignKey(
        Enrolment, on_delete=models.CASCADE, null=True, blank=True,
        related_name='practice_assignments')

    assigned_at = models.DateTimeField(default=timezone.now)
    due_at = models.DateTimeField(null=True, blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    required = models.BooleanField(default=True)
    excused = models.BooleanField(default=False)
    attempt_count = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ['due_at', '-assigned_at']

    def status(self, now=None):
        now = now or timezone.now()
        if self.completed_at is not None:
            return self.Status.COMPLETED
        if self.excused:
            return self.Status.EXCUSED
        if self.due_at is not None:
            if self.due_at < now:
                return self.Status.OVERDUE
            if self.due_at - now <= self.DUE_SOON_WINDOW:
                return self.Status.DUE_SOON
        if self.started_at is not None:
            return self.Status.IN_PROGRESS
        return self.Status.NOT_STARTED

    def __str__(self):
        return f'{self.contact_id} → {self.practice.title}'


class Milestone(models.Model):
    """A progress checkpoint on a programme, e.g. "Complete Level 2"."""

    program = models.ForeignKey(
        'programs.Program', on_delete=models.CASCADE,
        related_name='milestones')
    title = models.CharField(max_length=255)
    description = models.TextField(blank=True)
    required_progress = models.PositiveSmallIntegerField(
        default=100, help_text='Programme completion %% needed to achieve it.')
    order = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['order', 'required_progress']

    def status_for(self, percent):
        if percent >= self.required_progress:
            return 'achieved'
        return 'in_progress' if percent > 0 else 'locked'

    def __str__(self):
        return f'{self.title} ({self.required_progress}%)'


class Mentorship(models.Model):
    """The staff member supporting a student, and how they can be reached."""

    student = models.OneToOneField(
        'members.Contact', on_delete=models.CASCADE,
        related_name='mentorship')
    mentor = models.ForeignKey(
        'staff_mgmt.Worker', on_delete=models.CASCADE,
        related_name='mentees')
    availability = models.CharField(
        max_length=255, blank=True,
        help_text='e.g. "Weekdays, 9am - 5pm GMT".')
    next_check_in_at = models.DateTimeField(null=True, blank=True)
    # Messaging and booking are per-programme features, so they are opt-in
    # rather than assumed available.
    messaging_enabled = models.BooleanField(default=False)
    booking_enabled = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f'{self.student.full_name} ← {self.mentor.contact.full_name}'


class LevelCompletion(models.Model):
    """The moment a student completed a journey level (designs 6.15, 6.18).

    A level is a module of the enrolment's series (D-06 proposal). The row
    is written once, the first time the level's requirements are found met
    (D-07 working rule, see mobile_api/journey.py), and is never rewritten:
    certificates (D-168) key on it, so a later change to the curriculum
    cannot move a completion date or take a completion away. Deleting the
    row does not take its certificate away: staff revoke the certificate
    itself (D-192).

    The counts are a snapshot taken at completion, for the completed-levels
    list and the certificate.
    """

    contact = models.ForeignKey(
        'members.Contact', on_delete=models.CASCADE,
        related_name='level_completions')
    module = models.ForeignKey(
        'teachings.TeachingModule', on_delete=models.CASCADE,
        related_name='completions')
    enrolment = models.ForeignKey(
        Enrolment, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='level_completions')
    started_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(default=timezone.now)
    lessons_done = models.PositiveSmallIntegerField(default=0)
    practice_days = models.PositiveSmallIntegerField(default=0)
    reflections_done = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ['completed_at']
        constraints = [
            models.UniqueConstraint(
                fields=['contact', 'module'], name='uniq_level_completion'),
        ]

    def __str__(self):
        return f'{self.contact_id} completed {self.module}'


class LevelOpenSubscription(models.Model):
    """"Notify me when it opens" on a locked level (design 6.14, D-171).

    When the level stops being locked, the student gets an inbox
    notification (and a push, once FCM is configured) and `notified_at`
    is set, so they are told once.
    """

    contact = models.ForeignKey(
        'members.Contact', on_delete=models.CASCADE,
        related_name='level_open_subscriptions')
    module = models.ForeignKey(
        'teachings.TeachingModule', on_delete=models.CASCADE,
        related_name='open_subscriptions')
    created_at = models.DateTimeField(auto_now_add=True)
    notified_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['contact', 'module'],
                name='uniq_level_open_subscription'),
        ]

    def __str__(self):
        return f'{self.contact_id} waits for {self.module}'


class CertificateCounter(models.Model):
    """The last certificate number used in a year.

    Numbers are taken with an UPDATE on this row inside the issuing
    transaction, so two certificates issued at the same moment queue on the
    row lock and never share a number (D-168: JCF-C-YYYY-NNNN, sequential
    per year).
    """

    year = models.PositiveSmallIntegerField(unique=True)
    last = models.PositiveIntegerField(default=0)

    def __str__(self):
        return f'{self.year}: {self.last}'


class Certificate(models.Model):
    """A certificate of completion (designs 6.19–6.22, D-168–D-170).

    Issued automatically: one per student and level when a
    `LevelCompletion` is written, one per student and course when every
    lesson of a course is done (see studies/certificates.py). Never issued
    twice for the same level or course. Staff can revoke (and restore) it
    in the dashboard; a revoked certificate stays visible to its holder,
    marked revoked, and the public verification says so — its PDF is no
    longer served.

    The holder's name and the title are snapshots taken at issue, so a
    later rename of the module or the contact does not change a
    certificate already printed. Staff can re-issue the snapshot, which
    bumps `revision` (and so the cached PDF).
    """

    class Kind(models.TextChoices):
        LEVEL = 'level', 'Level'
        COURSE = 'course', 'Course'

    code = models.CharField(max_length=24, unique=True)
    year = models.PositiveSmallIntegerField()
    number = models.PositiveIntegerField()
    contact = models.ForeignKey(
        'members.Contact', on_delete=models.CASCADE,
        related_name='certificates')
    kind = models.CharField(max_length=10, choices=Kind.choices)
    # The level's module or the course. SET_NULL: a certificate outlives a
    # curriculum change — its title is a snapshot.
    module = models.ForeignKey(
        'teachings.TeachingModule', on_delete=models.SET_NULL,
        null=True, blank=True, related_name='certificates')
    series = models.ForeignKey(
        'teachings.TeachingSeries', on_delete=models.SET_NULL,
        null=True, blank=True, related_name='certificates')
    level_completion = models.ForeignKey(
        LevelCompletion, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='certificates')
    level_number = models.PositiveSmallIntegerField(null=True, blank=True)
    # "Level 1 · Grounding" or the course title.
    title = models.CharField(max_length=255)
    # "InnerSpace Programme" for a level; the course's category line for a
    # course. Shown under the title ("of the InnerSpace Programme").
    context_title = models.CharField(max_length=255, blank=True)
    # The legal name on the contact record when issued (D-168).
    holder_name = models.CharField(max_length=255)
    issued_at = models.DateTimeField(default=timezone.now)
    revoked_at = models.DateTimeField(null=True, blank=True)
    revoked_reason = models.CharField(max_length=255, blank=True)
    revoked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True,
        blank=True, related_name='+')
    # Bumped whenever what the PDF shows changes; the cached PDF is kept
    # for one revision (D-170).
    revision = models.PositiveIntegerField(default=1)
    pdf = models.FileField(upload_to='certificates/', blank=True)
    pdf_revision = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['-issued_at', '-id']
        constraints = [
            models.UniqueConstraint(
                fields=['year', 'number'], name='uniq_certificate_number'),
            models.UniqueConstraint(
                fields=['contact', 'module'],
                condition=models.Q(kind='level'),
                name='uniq_level_certificate'),
            models.UniqueConstraint(
                fields=['contact', 'series'],
                condition=models.Q(kind='course'),
                name='uniq_course_certificate'),
        ]

    def __str__(self):
        return f'{self.code} · {self.holder_name} · {self.title}'

    @property
    def is_revoked(self):
        return self.revoked_at is not None
