"""Settings: data & privacy, contact & support, about (design 21) and the
shared system screens FAQ and report a problem (design 22).

- `SupportSettings`: how to reach the office, and the About facts (D-324).
- `FaqEntry`: the help centre's questions, per language (D-328).
- `ProblemReport`: "Report a problem", guests included (D-325).
- `DataExportRequest` / `AccountDeletionRequest`: the member's data rights,
  handled by the office within 30 days (D-326, D-327).
"""
import uuid
from datetime import time, timedelta

from django.conf import settings
from django.db import models

from profiles.storage import get_private_photo_storage

REQUEST_DAYS = 30


class SupportSettings(models.Model):
    """One row: the office's contact channels and hours, and the links the
    About screen shows (D-324).

    D-91 working assumption: the office WhatsApp, email and phone, weekdays
    9 to 5. Every value stays blank until the office sets it; the app hides
    a channel that is blank.
    """

    whatsapp = models.CharField(
        max_length=20, blank=True, help_text='WhatsApp number in international form, e.g. +233201234567.')
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=20, blank=True, help_text='e.g. +233302123456')
    office_days = models.CharField(
        max_length=20, default='1,2,3,4,5',
        help_text='Office days as ISO weekday numbers (1 = Monday), e.g. 1,2,3,4,5.')
    office_opens = models.TimeField(default=time(9, 0))
    office_closes = models.TimeField(default=time(17, 0))
    website = models.URLField(blank=True)
    story_url = models.URLField(blank=True, help_text='"Our story" page on the website.')
    social = models.JSONField(
        default=list, blank=True, help_text='A list of {"name": "...", "url": "..."}.')
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Support settings'
        verbose_name_plural = 'Support settings'

    def __str__(self):
        return 'Support settings'

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)

    @classmethod
    def load(cls):
        row, _ = cls.objects.get_or_create(pk=1)
        return row

    def office_weekdays(self):
        days = set()
        for part in (self.office_days or '').split(','):
            part = part.strip()
            if part.isdigit() and 1 <= int(part) <= 7:
                days.add(int(part))
        return sorted(days)

    def social_links(self):
        links = []
        for item in self.social or []:
            if isinstance(item, dict) and item.get('name') and item.get('url'):
                links.append({'name': str(item['name']), 'url': str(item['url'])})
        return links


class FaqEntry(models.Model):
    """A help-centre question and its answer, in one language (D-328).

    Plain text only. The app falls back to English when a language has no
    published entries at all.
    """

    class Category(models.TextChoices):
        ACCOUNT = 'account', 'Account & sign-in'
        PAYMENTS = 'payments', 'Payments & giving'
        PRACTICE = 'practice', 'Practice'
        LEARNING = 'learning', 'Learning'
        PROGRAMMES = 'programmes', 'Programmes'
        APP = 'app', 'Using the app'

    category = models.CharField(max_length=20, choices=Category.choices)
    question = models.CharField(max_length=300)
    answer = models.TextField()
    language = models.CharField(max_length=8, default='en', help_text='Two-letter code, e.g. en, fr.')
    order = models.PositiveIntegerField(default=0)
    is_published = models.BooleanField(default=True)
    helpful_yes = models.PositiveIntegerField(default=0)
    helpful_no = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['language', 'category', 'order', 'id']
        verbose_name = 'FAQ entry'
        verbose_name_plural = 'FAQ entries'
        indexes = [models.Index(fields=['language', 'is_published'])]

    def __str__(self):
        return self.question


def _screenshot_path(instance, filename):
    # A random name: the path never carries who sent it.
    return f'problem-screenshots/{uuid.uuid4().hex}.jpg'


class ProblemReport(models.Model):
    """"Report a problem" (22, D-325). Guests may report, so the contact is
    optional. Device details are kept only when the sender chose to include
    them. The screenshot lives in private storage, never the public bucket.
    """

    class Category(models.TextChoices):
        BROKEN = 'broken', 'Something is broken'
        PAYMENT = 'payment', 'Payment problem'
        CONTENT = 'content', 'Content problem'
        OTHER = 'other', 'Something else'

    class Status(models.TextChoices):
        OPEN = 'open', 'Open'
        IN_PROGRESS = 'in_progress', 'In progress'
        RESOLVED = 'resolved', 'Resolved'
        CLOSED = 'closed', 'Closed'

    contact = models.ForeignKey(
        'members.Contact', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='problem_reports')
    # JCF-PR-######, from the primary key once the row exists (unique, so
    # two reports can never share one).
    reference = models.CharField(max_length=20, unique=True, null=True, blank=True)
    category = models.CharField(max_length=10, choices=Category.choices)
    details = models.CharField(max_length=1000)
    include_context = models.BooleanField(default=False)
    app_version = models.CharField(max_length=64, blank=True)
    platform = models.CharField(max_length=64, blank=True)
    os_version = models.CharField(max_length=64, blank=True)
    device_model = models.CharField(max_length=120, blank=True)
    locale = models.CharField(max_length=64, blank=True)
    screen = models.CharField(max_length=120, blank=True)
    screenshot = models.FileField(
        upload_to=_screenshot_path, storage=get_private_photo_storage, blank=True)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.OPEN)
    staff_reply = models.TextField(blank=True)
    replied_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='problem_replies')
    replied_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [models.Index(fields=['status', 'created_at'])]

    def __str__(self):
        return self.reference or f'Problem report {self.pk}'


class _OfficeRequest(models.Model):
    class Status(models.TextChoices):
        PENDING = 'pending', 'Waiting'
        IN_PROGRESS = 'in_progress', 'In progress'
        COMPLETED = 'completed', 'Completed'
        DECLINED = 'declined', 'Declined'
        CANCELLED = 'cancelled', 'Cancelled'

    OPEN_STATUSES = (Status.PENDING, Status.IN_PROGRESS)

    status = models.CharField(max_length=12, choices=Status.choices, default=Status.PENDING)
    created_at = models.DateTimeField(auto_now_add=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    staff_note = models.TextField(blank=True)

    class Meta:
        abstract = True
        ordering = ['-created_at']

    @property
    def due_by(self):
        return self.created_at + timedelta(days=REQUEST_DAYS)

    @property
    def is_open(self):
        return self.status in self.OPEN_STATUSES

    @property
    def is_overdue(self):
        from django.utils import timezone

        return self.is_open and timezone.now() > self.due_by


class DataExportRequest(_OfficeRequest):
    """"Download my data" (21, D-326). D-89: the office emails a summary of
    what JCF holds within 30 days."""

    contact = models.ForeignKey(
        'members.Contact', on_delete=models.CASCADE, related_name='data_export_requests')
    handled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='data_exports_handled')

    class Meta(_OfficeRequest.Meta):
        indexes = [models.Index(fields=['contact', 'status'])]

    def __str__(self):
        return f'Data export {self.pk} ({self.status})'


class AccountDeletionRequest(_OfficeRequest):
    """"Delete my account" (21, D-327). D-88: asked in the app; the office
    completes it within 30 days. Gift and order records are kept as the law
    requires, so completing a request never deletes them."""

    contact = models.ForeignKey(
        'members.Contact', on_delete=models.CASCADE, related_name='account_deletion_requests')
    reason = models.CharField(max_length=500, blank=True)
    handled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='account_deletions_handled')

    class Meta(_OfficeRequest.Meta):
        indexes = [models.Index(fields=['contact', 'status'])]

    def __str__(self):
        return f'Account deletion {self.pk} ({self.status})'
