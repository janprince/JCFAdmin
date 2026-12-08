"""
Groups: admin-created member/student groups with an approval-gated join flow.

Staff create groups in the dashboard; members/students request to join from
the app; a request only becomes membership once staff approve it.
"""
from django.conf import settings
from django.db import models


class Group(models.Model):
    """A staff-created group. Joining is always a request a leader approves
    (design 15). Meeting facts are shown in the app's directory and detail."""

    class Kind(models.TextChoices):
        STUDY = 'study', 'Study'
        SERVICE = 'service', 'Service'
        MUSIC = 'music', 'Music'
        PRAYER = 'prayer', 'Prayer'
        OTHER = 'other', 'Other'

    class Weekday(models.IntegerChoices):
        MONDAY = 1, 'Monday'
        TUESDAY = 2, 'Tuesday'
        WEDNESDAY = 3, 'Wednesday'
        THURSDAY = 4, 'Thursday'
        FRIDAY = 5, 'Friday'
        SATURDAY = 6, 'Saturday'
        SUNDAY = 7, 'Sunday'

    name = models.CharField(max_length=255, unique=True)
    description = models.TextField(blank=True)
    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.OTHER)
    image = models.ImageField(
        upload_to='groups/', blank=True,
        help_text='Public picture shown on the group card (15.1, 15.3).')
    meeting_weekday = models.PositiveSmallIntegerField(
        choices=Weekday.choices, null=True, blank=True,
        help_text='The day the group usually meets (ISO weekday).')
    meeting_start = models.TimeField(
        null=True, blank=True, help_text="Start time, in the centre's time zone.")
    meeting_end = models.TimeField(null=True, blank=True)
    meeting_note = models.CharField(
        max_length=120, blank=True,
        help_text='Shown instead of a weekly day when the rhythm is different, e.g. "First Saturday".')
    location = models.CharField(
        max_length=200, blank=True, help_text='Room or place, e.g. "Library room".')
    is_online = models.BooleanField(default=False, help_text='Meets online, not at a centre.')
    leader_name = models.CharField(
        max_length=120, blank=True, help_text='Shown in the app as "Led by".')
    leaders = models.ManyToManyField(
        settings.AUTH_USER_MODEL, blank=True, related_name='groups_led',
        help_text='Staff who may approve and decline requests for this group (D-50).')
    whatsapp_link = models.URLField(
        blank=True, help_text='Group chat invite link, shown to members only (D-53).')
    centre = models.ForeignKey(
        'centres.Centre', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='groups', help_text='Optional home centre for the group.',
    )
    capacity = models.PositiveIntegerField(
        null=True, blank=True, help_text='Optional cap on approved members.',
    )
    is_active = models.BooleanField(
        default=True, help_text='Inactive groups are hidden from the app.',
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='groups_created',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name

    @property
    def member_count(self):
        return self.memberships.filter(status=GroupMembership.Status.APPROVED).count()

    @property
    def pending_count(self):
        return self.memberships.filter(status=GroupMembership.Status.PENDING).count()

    @property
    def is_full(self):
        return self.capacity is not None and self.member_count >= self.capacity

    @property
    def places_left(self):
        if self.capacity is None:
            return None
        return max(self.capacity - self.member_count, 0)


class GroupMembership(models.Model):
    """A Contact's relationship to a Group — a join request until approved."""

    class Status(models.TextChoices):
        PENDING = 'pending', 'Pending approval'
        APPROVED = 'approved', 'Approved'
        DECLINED = 'declined', 'Declined'

    group = models.ForeignKey(Group, on_delete=models.CASCADE, related_name='memberships')
    contact = models.ForeignKey(
        'members.Contact', on_delete=models.CASCADE, related_name='group_memberships'
    )
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    message = models.CharField(
        max_length=255, blank=True, help_text='Optional note from the requester.',
    )
    decision_note = models.CharField(
        max_length=500, blank=True,
        help_text="Optional message from the leader, shown on a declined request (D-51).",
    )
    requested_at = models.DateTimeField(auto_now_add=True)
    decided_at = models.DateTimeField(null=True, blank=True)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='group_decisions',
    )

    class Meta:
        ordering = ['-requested_at']
        constraints = [
            models.UniqueConstraint(fields=['group', 'contact'], name='unique_group_contact'),
        ]

    def __str__(self):
        return f'{self.contact.full_name} -> {self.group.name} ({self.status})'


class GroupNote(models.Model):
    """A short note from a group's leader, shown to members (15.9, D-53)."""

    group = models.ForeignKey(Group, on_delete=models.CASCADE, related_name='notes')
    body = models.TextField(max_length=1000)
    author_name = models.CharField(max_length=120, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='group_notes',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.group.name}: {self.body[:40]}'


class GroupWatch(models.Model):
    """"Tell me when a place opens" on a full group (15.10, D-54): a follow,
    not a queue. Removed once the person is told, or joins."""

    group = models.ForeignKey(Group, on_delete=models.CASCADE, related_name='watches')
    contact = models.ForeignKey(
        'members.Contact', on_delete=models.CASCADE, related_name='group_watches')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['group', 'contact'], name='unique_group_watch'),
        ]
