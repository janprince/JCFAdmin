"""
Engagement: announcements, push device tokens, and in-app notifications.
"""
from math import ceil

from django.db import models
from django.utils.text import slugify


class Announcement(models.Model):
    class Audience(models.TextChoices):
        # Three tiers, matching who may open what:
        #   public   — everyone, signed in or not
        #   members  — signed-in members and students
        #   students — private; students only
        PUBLIC = 'public', 'Public (everyone)'
        MEMBERS = 'members', 'Members & students'
        STUDENTS = 'students', 'Private (students only)'

    title = models.CharField(max_length=255)
    summary = models.CharField(
        max_length=200, blank=True,
        help_text='One line for the app list; the start of the message is used when blank.')
    body = models.TextField()
    audience = models.CharField(max_length=10, choices=Audience.choices, default=Audience.PUBLIC)
    # D-98: an optional centre narrows the audience to that centre's
    # members. Deleting the centre deletes its announcements rather than
    # widening them to everyone.
    centre = models.ForeignKey(
        'centres.Centre', on_delete=models.CASCADE, null=True, blank=True,
        related_name='announcements',
        help_text="Only this centre's members see it. Leave blank for everyone in the audience.")
    image = models.ImageField(upload_to='announcements/', blank=True)
    is_published = models.BooleanField(default=True)
    pinned = models.BooleanField(default=False)
    # D-40: a pin drops off by itself after this moment (13.5 "Pinned
    # until 1 Feb"). Blank keeps it pinned until staff unpin it.
    pinned_until = models.DateTimeField(
        null=True, blank=True,
        help_text='Optional. The announcement stops being pinned after this date.')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-pinned', '-created_at']

    def __str__(self):
        return self.title

    def is_pinned_at(self, now):
        return self.pinned and (self.pinned_until is None or self.pinned_until > now)

    SUMMARY_FALLBACK_LENGTH = 140

    @property
    def summary_text(self):
        """The list line: the authored summary, else the body trimmed on a
        word boundary."""
        if self.summary.strip():
            return self.summary.strip()
        body = ' '.join(self.body.split())
        limit = self.SUMMARY_FALLBACK_LENGTH
        if len(body) <= limit:
            return body
        cut = body[:limit].rsplit(' ', 1)[0] or body[:limit]
        return cut.rstrip(' ,.;:') + '…'


class AnnouncementRead(models.Model):
    """A member has opened an announcement — clears its unread dot."""

    contact = models.ForeignKey(
        'members.Contact', on_delete=models.CASCADE,
        related_name='announcement_reads')
    announcement = models.ForeignKey(
        Announcement, on_delete=models.CASCADE, related_name='reads')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['contact', 'announcement'],
                name='uniq_announcement_read'),
        ]

    def __str__(self):
        return f'{self.contact_id} read {self.announcement_id}'


class DeviceToken(models.Model):
    """An FCM registration token for a device. Linked to a Contact if known."""

    class Platform(models.TextChoices):
        IOS = 'ios', 'iOS'
        ANDROID = 'android', 'Android'

    contact = models.ForeignKey(
        'members.Contact', on_delete=models.CASCADE, null=True, blank=True,
        related_name='device_tokens',
    )
    token = models.CharField(max_length=255, unique=True)
    platform = models.CharField(max_length=10, choices=Platform.choices)
    # The app's own idempotency handle for one install: a secure random
    # value it keeps in preferences, never a hardware identifier. It lets a
    # rotated token replace its predecessor instead of accumulating rows,
    # and it is the only handle used to deactivate a registration — tokens
    # never travel in a URL.
    registration_key = models.CharField(max_length=64, blank=True, db_index=True)
    locale = models.CharField(max_length=16, blank=True)
    timezone = models.CharField(max_length=64, blank=True)
    app_version = models.CharField(max_length=32, blank=True)
    # What the operating system last told the app. Recorded so a send can
    # skip devices that have revoked permission, and so "allowed but never
    # delivered to" is visible rather than guessed at.
    permission_status = models.CharField(max_length=32, blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    last_seen_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-last_seen_at']

    def __str__(self):
        who = self.contact.full_name if self.contact_id else 'guest'
        return f'{self.platform} token ({who})'


class Notification(models.Model):
    """An in-app notification for a member."""

    contact = models.ForeignKey(
        'members.Contact', on_delete=models.CASCADE, related_name='notifications'
    )
    title = models.CharField(max_length=255)
    body = models.TextField(blank=True)
    data = models.JSONField(default=dict, blank=True, help_text='Optional deep-link payload.')
    read_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [models.Index(fields=['contact', 'read_at'])]

    @property
    def is_read(self):
        return self.read_at is not None

    def __str__(self):
        return f'{self.title} -> {self.contact.full_name}'


class DailyInspiration(models.Model):
    """One scheduled quote/teaching per day for the app's Home hero
    (designs 19/22). The app shows the entry for today, falling back to the
    most recent published past entry."""

    date = models.DateField(unique=True, help_text='The day this inspiration is shown.')
    slug = models.SlugField(max_length=255, unique=True, blank=True)
    category = models.CharField(max_length=80, blank=True, default='Awareness')
    title = models.CharField(
        max_length=255, blank=True,
        help_text='Headline for the detail screen; falls back to the quote.')
    quote = models.TextField()
    author = models.CharField(max_length=255, default='Dr. Baffour Jan')
    reflection = models.TextField(
        blank=True, help_text='A short reflection prompt shown under the quote.')
    share_excerpt = models.TextField(
        blank=True,
        help_text='Short line used on share cards; falls back to the quote.')
    hero_image = models.ImageField(upload_to='inspirations/', blank=True)
    hero_alt_text = models.CharField(max_length=255, blank=True)
    prompt_question = models.TextField(
        blank=True, help_text='The "Pause and Reflect" question.')
    prompt_guidance = models.TextField(blank=True)
    audio_file = models.FileField(upload_to='inspirations/audio/', blank=True)
    audio_url = models.URLField(blank=True)
    audio_duration_seconds = models.PositiveIntegerField(null=True, blank=True)
    sharing_allowed = models.BooleanField(default=True)
    related_teaching = models.ForeignKey(
        'teachings.Teaching', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='inspirations',
        help_text='Optional teaching linked from the inspiration page.')
    is_published = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-date']

    def save(self, *args, **kwargs):
        if not self.slug:
            base = slugify(self.title or self.quote)[:200] or 'inspiration'
            self.slug = f'{base}-{self.date:%Y-%m-%d}'
        super().save(*args, **kwargs)

    @property
    def display_title(self):
        return self.title or self.quote

    @property
    def resolved_audio_url(self):
        if self.audio_file:
            return self.audio_file.url
        return self.audio_url

    def reading_time_minutes(self):
        """Rounded up from the body at ~200 words a minute, never below 1."""
        words = len((self.reflection or '').split())
        for block in self.blocks.all():
            words += len((block.text or '').split())
            words += sum(len(str(item).split()) for item in (block.items or []))
        return max(1, ceil(words / 200))

    def __str__(self):
        return f'{self.date}: {self.quote[:40]}'


class InspirationBlock(models.Model):
    """One block of an inspiration's reflection body. Structured rather than
    raw HTML, so the app renders only types it understands."""

    class Kind(models.TextChoices):
        PARAGRAPH = 'paragraph', 'Paragraph'
        HEADING = 'heading', 'Heading'
        SUBHEADING = 'subheading', 'Subheading'
        PULL_QUOTE = 'pull_quote', 'Pull quote'
        IMAGE = 'image', 'Image'
        BULLET_LIST = 'bullet_list', 'Bullet list'
        NUMBERED_LIST = 'numbered_list', 'Numbered list'
        DIVIDER = 'divider', 'Divider'

    inspiration = models.ForeignKey(
        DailyInspiration, on_delete=models.CASCADE, related_name='blocks')
    block_type = models.CharField(
        max_length=16, choices=Kind.choices, default=Kind.PARAGRAPH)
    text = models.TextField(blank=True)
    source = models.CharField(
        max_length=255, blank=True, help_text='Attribution for a pull quote.')
    image = models.ImageField(upload_to='inspirations/body/', blank=True)
    alt_text = models.CharField(max_length=255, blank=True)
    caption = models.CharField(max_length=255, blank=True)
    items = models.JSONField(
        default=list, blank=True, help_text='List entries, for list blocks.')
    order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['order', 'id']

    def __str__(self):
        return f'{self.get_block_type_display()} #{self.order}'


class InspirationSave(models.Model):
    """A member has saved an inspiration for later."""

    contact = models.ForeignKey(
        'members.Contact', on_delete=models.CASCADE,
        related_name='inspiration_saves')
    inspiration = models.ForeignKey(
        DailyInspiration, on_delete=models.CASCADE, related_name='saves')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['contact', 'inspiration'], name='uniq_inspiration_save'),
        ]


class InspirationReflection(models.Model):
    """A member has marked an inspiration as reflected on."""

    contact = models.ForeignKey(
        'members.Contact', on_delete=models.CASCADE,
        related_name='inspiration_reflections')
    inspiration = models.ForeignKey(
        DailyInspiration, on_delete=models.CASCADE,
        related_name='reflections')
    reflected_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['contact', 'inspiration'],
                name='uniq_inspiration_reflection'),
        ]

class LegalDocument(models.Model):
    """Terms of Use and Privacy Policy, authored by the foundation.

    Versioned because acceptance is recorded against a version: "the user
    agreed" means nothing without saying to what. The app never invents or
    caches its own copy of this text - if nothing is published, it says so
    rather than showing words nobody approved.
    """

    class Kind(models.TextChoices):
        TERMS = 'terms', 'Terms of Use'
        PRIVACY = 'privacy', 'Privacy Policy'

    kind = models.CharField(max_length=10, choices=Kind.choices)
    version = models.CharField(
        max_length=20,
        help_text='e.g. "2026-09" or "1.2". Acceptance is recorded '
                  'against this exact value.')
    language = models.CharField(
        max_length=10, default='en',
        help_text='Language code. English is the fallback when a '
                  'translation has not been authored.')
    title = models.CharField(max_length=255)
    body = models.TextField(help_text='Markdown or plain text.')
    is_published = models.BooleanField(default=False)
    effective_from = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['kind', '-effective_from', '-created_at']
        constraints = [
            models.UniqueConstraint(
                fields=['kind', 'version', 'language'],
                name='uniq_legal_version_per_language'),
        ]

    def __str__(self):
        return f'{self.get_kind_display()} {self.version} ({self.language})'


class NotificationPreference(models.Model):
    """What a person wants pushed to their phone (13.7, D-86: kept on the
    server so a send can stop at the source). The inbox keeps every entry
    whatever the switches say; receipts and booking changes are always
    pushed (D-42, engagement.notify.ALWAYS_SENT)."""

    DEFAULTS = {
        'announcements': True,
        'replies': True,
        'reminders': True,
        'daily_inspiration': False,
        'giving': False,
    }

    contact = models.OneToOneField(
        'members.Contact', on_delete=models.CASCADE,
        related_name='notification_preference')
    announcements = models.BooleanField(default=True)
    replies = models.BooleanField(default=True)
    reminders = models.BooleanField(default=True)
    daily_inspiration = models.BooleanField(default=False)
    giving = models.BooleanField(default=False)
    # "Also send by" (D-41: SMS for bookings only; email optional).
    sms_bookings = models.BooleanField(default=True)
    email = models.BooleanField(default=False)
    # D-43: quiet hours on by default, 10 PM - 6 AM in the phone's zone.
    quiet_hours_enabled = models.BooleanField(default=True)
    quiet_start = models.TimeField(default='22:00')
    quiet_end = models.TimeField(default='06:00')
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f'Notification preferences ({self.contact_id})'

    @classmethod
    def default_for(cls, topic):
        return cls.DEFAULTS.get(topic, True)

    def allows(self, topic):
        if topic not in self.DEFAULTS:
            return True
        return bool(getattr(self, topic))
