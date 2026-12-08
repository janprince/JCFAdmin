"""Guidance requests (design 12): a member writes privately to the master
for guidance or prayer, and the reply comes back in the app.

Kept apart from ``members.Inquiry`` (D-264): an Inquiry is the office's own
note about a contact; a guidance request is the member's letter and the
replies to it. Only the member and the guidance team (staff holding the
``guidance.view_guidancerequest`` permission, D-266) can read a thread.
Message bodies are never logged.
"""
from django.conf import settings
from django.db import models
from django.utils import timezone

from members.models import Contact

BODY_MAX_LENGTH = 3000
TITLE_MAX_LENGTH = 120


class GuidanceCategory(models.Model):
    """What a request is about (12.3). Editable in JCFAdmin (D-36)."""

    name = models.CharField(max_length=80)
    description = models.CharField(max_length=160, blank=True)
    sort_order = models.PositiveSmallIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['sort_order', 'name']
        verbose_name_plural = 'guidance categories'

    def __str__(self):
        return self.name


class GuidanceRequest(models.Model):
    class Kind(models.TextChoices):
        GUIDANCE = 'guidance', 'Guidance'
        PRAYER = 'prayer', 'Prayer request'

    class Status(models.TextChoices):
        # Statuses describe the request, not the people (12.8).
        SENT = 'sent', 'Sent'
        WITH_MASTER = 'with_master', 'With the master'
        ANSWERED = 'answered', 'Answered'
        CLOSED = 'closed', 'Closed'
        WITHDRAWN = 'withdrawn', 'Withdrawn'

    class ClosedBy(models.TextChoices):
        MEMBER = 'member', 'Member'
        STAFF = 'staff', 'Staff'

    OPEN = (Status.SENT, Status.WITH_MASTER)

    contact = models.ForeignKey(Contact, on_delete=models.CASCADE, related_name='guidance_requests')
    reference = models.CharField(max_length=16, unique=True, blank=True, null=True)
    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.GUIDANCE)
    category = models.ForeignKey(
        GuidanceCategory, null=True, blank=True, on_delete=models.SET_NULL, related_name='requests')
    title = models.CharField(max_length=TITLE_MAX_LENGTH)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.SENT)
    follow_up_of = models.ForeignKey(
        'self', null=True, blank=True, on_delete=models.SET_NULL, related_name='follow_ups')
    assigned_to = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name='guidance_requests')
    # "Was this reply helpful to you?" (12.10).
    helpful = models.BooleanField(null=True, blank=True)
    with_master_at = models.DateTimeField(null=True, blank=True)
    answered_at = models.DateTimeField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    closed_by = models.CharField(max_length=6, choices=ClosedBy.choices, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-updated_at']

    def __str__(self):
        # Never the title: it is the member's words.
        return self.reference or f'Guidance request {self.pk}'

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        if not self.reference:
            year = timezone.localtime(self.created_at).year
            self.reference = f'G-{year}-{self.pk:04d}'
            GuidanceRequest.objects.filter(pk=self.pk).update(reference=self.reference)

    @property
    def is_open(self):
        return self.status in self.OPEN


class GuidanceMessage(models.Model):
    """One letter in a thread: the member's request or addition, or a
    reply from the guidance team (signed as the master's reply, D-35)."""

    class Author(models.TextChoices):
        MEMBER = 'member', 'Member'
        STAFF = 'staff', 'Guidance team'

    request = models.ForeignKey(GuidanceRequest, on_delete=models.CASCADE, related_name='messages')
    author = models.CharField(max_length=6, choices=Author.choices)
    staff_user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name='+')
    body = models.TextField()
    suggested_teaching = models.ForeignKey(
        'teachings.Teaching', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    # When the other side first read it.
    read_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['created_at', 'id']

    def __str__(self):
        return f'{self.get_author_display()} message on {self.request}'
