"""
Mobile API auth models.

Members/students are existing `members.Contact` records (no Django user / no
password). They authenticate from the mobile app via a one-time code (OTP) sent
to their phone or email, and then carry a `MobileToken` (access + refresh).
"""
import hashlib
import secrets
from datetime import timedelta

from django.db import models
from django.utils import timezone

from members.models import Contact

# Lifetimes
CODE_TTL = timedelta(minutes=10)
ACCESS_TTL = timedelta(days=7)
REFRESH_TTL = timedelta(days=30)
MAX_CODE_ATTEMPTS = 5


def _hash_code(code: str) -> str:
    """Store only a hash of the OTP, never the plaintext."""
    return hashlib.sha256(code.encode()).hexdigest()


class LoginCode(models.Model):
    """A one-time login code issued to a Contact via SMS or email."""

    class Channel(models.TextChoices):
        SMS = 'sms', 'SMS'
        EMAIL = 'email', 'Email'

    contact = models.ForeignKey(
        Contact, on_delete=models.CASCADE, related_name='login_codes'
    )
    code_hash = models.CharField(max_length=64)
    channel = models.CharField(max_length=10, choices=Channel.choices)
    destination = models.CharField(max_length=255, help_text='Phone or email the code was sent to.')
    expires_at = models.DateTimeField()
    attempts = models.PositiveSmallIntegerField(default=0)
    consumed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [models.Index(fields=['contact', 'consumed_at'])]

    @classmethod
    def issue(cls, contact, channel, destination):
        """Create a fresh code, invalidating any prior unconsumed ones."""
        cls.objects.filter(contact=contact, consumed_at__isnull=True).update(
            consumed_at=timezone.now()
        )
        code = f'{secrets.randbelow(1_000_000):06d}'
        obj = cls.objects.create(
            contact=contact,
            code_hash=_hash_code(code),
            channel=channel,
            destination=destination,
            expires_at=timezone.now() + CODE_TTL,
        )
        return obj, code

    @property
    def is_expired(self):
        return timezone.now() >= self.expires_at

    def matches(self, code: str) -> bool:
        return secrets.compare_digest(self.code_hash, _hash_code(code))


class MobileToken(models.Model):
    """An access + refresh token pair bound to a Contact (mobile session)."""

    contact = models.ForeignKey(
        Contact, on_delete=models.CASCADE, related_name='mobile_tokens'
    )
    access_token = models.CharField(max_length=64, unique=True, db_index=True)
    refresh_token = models.CharField(max_length=64, unique=True, db_index=True)
    access_expires_at = models.DateTimeField()
    refresh_expires_at = models.DateTimeField()
    revoked = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    last_used_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']

    @classmethod
    def issue(cls, contact):
        now = timezone.now()
        return cls.objects.create(
            contact=contact,
            access_token=secrets.token_urlsafe(32),
            refresh_token=secrets.token_urlsafe(32),
            access_expires_at=now + ACCESS_TTL,
            refresh_expires_at=now + REFRESH_TTL,
        )

    def rotate_access(self):
        """Issue a new access token from a still-valid refresh token."""
        self.access_token = secrets.token_urlsafe(32)
        self.access_expires_at = timezone.now() + ACCESS_TTL
        self.save(update_fields=['access_token', 'access_expires_at'])
        return self

    @property
    def access_valid(self):
        return not self.revoked and timezone.now() < self.access_expires_at

    @property
    def refresh_valid(self):
        return not self.revoked and timezone.now() < self.refresh_expires_at


class SearchQuery(models.Model):
    """One executed app search, logged to power Popular Searches
    (design 30). Terms are stored lowercased and trimmed."""

    term = models.CharField(max_length=120, db_index=True)
    contact = models.ForeignKey(
        Contact, null=True, blank=True, on_delete=models.SET_NULL,
        related_name='searches')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name_plural = 'search queries'

    def __str__(self):
        return self.term


class SavedItem(models.Model):
    """Something a signed-in person saved for later (design 5.5, 5.22).

    One table for every kind, so the Saved screen can list teachings,
    chants and playlists together without a model per kind. `object_id`
    points into the kind's own table; a row whose object has gone is
    skipped when listed rather than shown broken.
    """

    # Inspirations, activities and live replays keep their own save
    # tables (InspirationSave, ActivitySave, LiveSave); `saved/` lists
    # them alongside these (D-147).
    class Kind(models.TextChoices):
        TEACHING = 'teaching', 'Teaching'
        # Any music.Track — chant, song, instrumental or sleep. Was
        # 'chant' before tracks existed; nothing was ever saved under it.
        TRACK = 'track', 'Track'
        PLAYLIST = 'playlist', 'Playlist'

    contact = models.ForeignKey(
        Contact, on_delete=models.CASCADE, related_name='saved_items')
    kind = models.CharField(max_length=16, choices=Kind.choices)
    object_id = models.PositiveIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at', '-id']
        constraints = [
            models.UniqueConstraint(
                fields=['contact', 'kind', 'object_id'],
                name='unique_saved_item'),
        ]
        indexes = [models.Index(fields=['contact', 'kind'])]

    def __str__(self):
        return f'{self.contact_id} saved {self.kind} {self.object_id}'


class ContentPreference(models.Model):
    """Which languages a person wants teachings in (design 5.27).

    Separate from the app language: someone can read the app in French
    and listen to teachings in Twi. Guests keep the same choice on the
    device only.
    """

    contact = models.OneToOneField(
        Contact, on_delete=models.CASCADE, related_name='content_preference')
    # Teaching.Language values, e.g. ["english", "twi"]. Empty = all.
    languages = models.JSONField(default=list, blank=True)
    fallback_english = models.BooleanField(
        default=True,
        help_text='Also show English teachings when one is not in the '
                  'chosen languages.')
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f'{self.contact_id}: {", ".join(self.languages) or "all"}'
