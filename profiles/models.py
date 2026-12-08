"""Profile & membership (design 20, D-79–D-85, D-314–D-321).

`members.Contact` stays the record the office keeps. The app never writes
to it directly: every edit is a `ProfileChangeRequest` (before → after per
field) that the office approves or declines (D-80). What the app owns on
its own lives in `MemberProfile`: the approved photo, the membership
number (D-82), the card's QR key (D-83) and the "centre leader can contact
me" choice (D-317).
"""
import hashlib
import secrets
import uuid
from datetime import timedelta

from django.conf import settings
from django.db import models
from django.utils import timezone

from .storage import get_private_photo_storage

EMAIL_CODE_TTL = timedelta(minutes=10)
EMAIL_CODE_MAX_ATTEMPTS = 5


def _photo_path(instance, filename):
    # A random name: the path never carries a name, a number or an email.
    return f'profile-photos/{uuid.uuid4().hex}.jpg'


def new_card_key():
    return secrets.token_urlsafe(18)


class MemberProfile(models.Model):
    contact = models.OneToOneField(
        'members.Contact', on_delete=models.CASCADE, related_name='app_profile')
    membership_number = models.CharField(
        max_length=16, unique=True, null=True, blank=True,
        help_text='JCF-M-#####, issued automatically on becoming a member (D-82).')
    membership_number_issued_at = models.DateTimeField(null=True, blank=True)
    # The approved photo (D-81). Private storage only, never the public bucket.
    photo = models.FileField(
        upload_to=_photo_path, storage=get_private_photo_storage, blank=True)
    photo_approved_at = models.DateTimeField(null=True, blank=True)
    # Phone and email shown to the centre leader (design 20.4, D-317).
    leader_may_contact = models.BooleanField(default=True)
    # What others see (design 21, D-329): a first name among fellow group
    # members (on by default, as before), and a name on published
    # testimonies (off by default).
    show_name_in_groups = models.BooleanField(default=True)
    show_name_on_testimonies = models.BooleanField(default=False)
    # The card's QR (D-83): a signed code over this key. Reissuing rotates
    # the key, so every older code stops working; revoking stops all codes.
    card_key = models.CharField(max_length=40, default=new_card_key, unique=True)
    card_revoked = models.BooleanField(default=False)
    card_reissued_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f'Profile of contact {self.contact_id}'

    def rotate_card_key(self):
        self.card_key = new_card_key()
        self.card_revoked = False
        self.card_reissued_at = timezone.now()
        self.save(update_fields=['card_key', 'card_revoked', 'card_reissued_at', 'updated_at'])


class MembershipNumberCounter(models.Model):
    """The last membership number used. One row, taken with an UPDATE inside
    a transaction so two members never share a number (D-82)."""

    name = models.CharField(max_length=20, unique=True, default='membership')
    last = models.PositiveIntegerField(default=0)

    def __str__(self):
        return f'{self.name}: {self.last}'


class ProfileChangeRequest(models.Model):
    """Changes a member sent together (20.6), each reviewed by the office.

    `changes` is a list of items:
        {'field': 'profession', 'before': 'Teacher', 'after': 'Head teacher',
         'status': 'pending' | 'approved' | 'declined', 'reason': ''}
    A photo is the item with field 'photo' and the file in `photo`.
    """

    class Status(models.TextChoices):
        PENDING = 'pending', 'Waiting'
        APPROVED = 'approved', 'Approved'
        PARTLY_APPROVED = 'partly_approved', 'Partly approved'
        DECLINED = 'declined', 'Declined'
        WITHDRAWN = 'withdrawn', 'Withdrawn'

    contact = models.ForeignKey(
        'members.Contact', on_delete=models.CASCADE, related_name='profile_change_requests')
    changes = models.JSONField(default=list)
    note = models.CharField(max_length=500, blank=True)
    photo = models.FileField(
        upload_to=_photo_path, storage=get_private_photo_storage, blank=True)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='profile_reviews')
    reviewed_at = models.DateTimeField(null=True, blank=True)
    withdrawn_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [models.Index(fields=['contact', 'status'])]

    def __str__(self):
        return f'Change request {self.pk} ({self.status})'

    @property
    def pending_fields(self):
        return [c['field'] for c in self.changes if c.get('status') == 'pending']

    def item(self, field):
        return next((c for c in self.changes if c.get('field') == field), None)


def _hash_code(code):
    return hashlib.sha256(code.encode()).hexdigest()


class EmailChangeCode(models.Model):
    """A code sent to a NEW sign-in email (design 20.4, S-09, D-80).

    Proves the member reads that inbox before the change goes to the
    office. Only the hash is stored.
    """

    contact = models.ForeignKey(
        'members.Contact', on_delete=models.CASCADE, related_name='email_change_codes')
    email = models.EmailField()
    code_hash = models.CharField(max_length=64)
    expires_at = models.DateTimeField()
    attempts = models.PositiveSmallIntegerField(default=0)
    consumed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    @classmethod
    def issue(cls, contact, email):
        cls.objects.filter(contact=contact, consumed_at__isnull=True).update(
            consumed_at=timezone.now())
        code = f'{secrets.randbelow(1_000_000):06d}'
        row = cls.objects.create(
            contact=contact, email=email, code_hash=_hash_code(code),
            expires_at=timezone.now() + EMAIL_CODE_TTL)
        return row, code

    @property
    def is_expired(self):
        return timezone.now() >= self.expires_at

    def matches(self, code):
        return secrets.compare_digest(self.code_hash, _hash_code(code))


class ActivityHide(models.Model):
    """An entry the member removed from My activity (D-85, D-319).

    Only practice and learning entries may be hidden; the record itself is
    kept (progress, streaks and certificates still count it).
    """

    class Kind(models.TextChoices):
        PRACTICE = 'practice', 'Practice'
        LEARNING = 'learning', 'Learning'
        LEVEL = 'level', 'Level completed'

    contact = models.ForeignKey(
        'members.Contact', on_delete=models.CASCADE, related_name='activity_hides')
    kind = models.CharField(max_length=10, choices=Kind.choices)
    object_id = models.PositiveBigIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['contact', 'kind', 'object_id'], name='uniq_activity_hide'),
        ]

    def __str__(self):
        return f'{self.contact_id} hid {self.kind}:{self.object_id}'
