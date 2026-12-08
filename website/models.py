from decimal import Decimal

from django.conf import settings
from django.db import models
from phonenumber_field.modelfields import PhoneNumberField


class GalleryItem(models.Model):
    class Type(models.TextChoices):
        IMAGE = 'image', 'Image'
        VIDEO = 'video', 'Video'

    CATEGORY_CHOICES = [
        ('events', 'Events'),
        ('community', 'Community'),
        ('spiritual', 'Spiritual'),
        ('centres', 'Centres'),
    ]

    title = models.CharField(max_length=255)
    description = models.TextField(blank=True)
    image = models.ImageField(upload_to='gallery/', blank=True, help_text='For image type items.')
    thumbnail = models.ImageField(upload_to='gallery/thumbs/', blank=True, help_text='Auto-generated if left blank.')
    video_url = models.URLField(blank=True, help_text='YouTube/Vimeo URL for video type.')
    type = models.CharField(max_length=10, choices=Type.choices, default=Type.IMAGE)
    category = models.CharField(max_length=50, choices=CATEGORY_CHOICES)
    date = models.DateField()
    is_published = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-date']

    def __str__(self):
        return self.title


class VolunteerOpportunity(models.Model):
    """An ongoing way to serve (design 16), shown on the website and, with
    dated shifts, in the app (D-56: extended rather than replaced)."""

    class Category(models.TextChoices):
        RETREAT = 'retreat', 'Retreat'
        FARM = 'farm', 'Farm'
        CENTRE = 'centre', 'Centre'
        ONLINE = 'online', 'Online'

    title = models.CharField(max_length=255)
    description = models.TextField()
    location = models.CharField(max_length=255)
    commitment = models.CharField(max_length=255, help_text='e.g. 2 hours per week')
    skills = models.JSONField(default=list, help_text='List of required/preferred skills.')
    is_active = models.BooleanField(default=True)
    # App fields (design 16).
    category = models.CharField(max_length=10, choices=Category.choices, default=Category.CENTRE)
    centre = models.ForeignKey(
        'centres.Centre', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='volunteer_opportunities')
    image = models.ImageField(upload_to='volunteer/', blank=True, help_text='Public picture.')
    show_in_app = models.BooleanField(default=True, help_text='List it in the app (needs shifts to sign up).')
    needs_approval = models.BooleanField(
        default=False,
        help_text='A coordinator confirms each sign-up before it counts, e.g. work with children (D-57).')
    min_age = models.PositiveSmallIntegerField(
        null=True, blank=True, help_text='Minimum age, if any (D-60).')
    bring = models.JSONField(default=list, blank=True, help_text='What to bring, e.g. ["Hat", "Water bottle"].')
    coordinator_name = models.CharField(max_length=120, blank=True)
    coordinator_role = models.CharField(max_length=120, blank=True)
    coordinator_phone = models.CharField(max_length=40, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name_plural = 'volunteer opportunities'
        ordering = ['-created_at']

    def __str__(self):
        return self.title


class VolunteerShift(models.Model):
    """One dated time to serve. Signing up means choosing shifts (16.4)."""

    opportunity = models.ForeignKey(VolunteerOpportunity, on_delete=models.CASCADE, related_name='shifts')
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    capacity = models.PositiveIntegerField(null=True, blank=True, help_text='Blank for no limit.')
    note = models.CharField(max_length=300, blank=True, help_text='"This time": what the shift is about.')
    meeting_point = models.CharField(max_length=200, blank=True, help_text='Where to meet.')
    transport_note = models.CharField(
        max_length=200, blank=True, help_text='e.g. "Bus leaves East Legon at 6:00 AM". Offers transport when set.')
    is_cancelled = models.BooleanField(default=False)
    completed_at = models.DateTimeField(null=True, blank=True, help_text='Marked done; hours recorded.')

    class Meta:
        ordering = ['starts_at']

    def __str__(self):
        return f'{self.opportunity.title} · {self.starts_at:%Y-%m-%d %H:%M}'

    @property
    def taken(self):
        """Places held: confirmed and waiting sign-ups both hold one."""
        return self.signups.filter(status__in=VolunteerSignup.HOLDING).count()

    @property
    def places_left(self):
        if self.capacity is None:
            return None
        return max(self.capacity - self.taken, 0)

    @property
    def is_full(self):
        return self.capacity is not None and self.taken >= self.capacity

    @property
    def hours(self):
        seconds = max((self.ends_at - self.starts_at).total_seconds(), 0)
        return (Decimal(seconds) / Decimal(3600)).quantize(Decimal('0.1'))


class VolunteerSignup(models.Model):
    class Status(models.TextChoices):
        PENDING = 'pending', 'Waiting for the coordinator'
        CONFIRMED = 'confirmed', 'Confirmed'
        DECLINED = 'declined', 'Declined'
        CANCELLED = 'cancelled', 'Cancelled'

    HOLDING = (Status.PENDING, Status.CONFIRMED)

    shift = models.ForeignKey(VolunteerShift, on_delete=models.CASCADE, related_name='signups')
    contact = models.ForeignKey('members.Contact', on_delete=models.CASCADE, related_name='volunteer_signups')
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.CONFIRMED)
    needs_transport = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    decided_at = models.DateTimeField(null=True, blank=True)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='volunteer_decisions')
    cancelled_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['shift__starts_at']
        constraints = [
            models.UniqueConstraint(fields=['shift', 'contact'], name='unique_shift_contact'),
        ]

    def __str__(self):
        return f'{self.contact.full_name} -> {self.shift} ({self.status})'


class ServiceHours(models.Model):
    """Hours of service (16.8, 16.9). From a shift when the coordinator
    marks it done (confirmed at once), or logged by hand and confirmed by
    the opportunity's coordinator before they count (D-58)."""

    class Source(models.TextChoices):
        SHIFT = 'shift', 'From a shift'
        SELF = 'self', 'Logged by the volunteer'

    class Status(models.TextChoices):
        PENDING = 'pending', 'Waiting for confirmation'
        CONFIRMED = 'confirmed', 'Confirmed'
        DECLINED = 'declined', 'Not confirmed'

    contact = models.ForeignKey('members.Contact', on_delete=models.CASCADE, related_name='service_hours')
    signup = models.OneToOneField(
        VolunteerSignup, on_delete=models.SET_NULL, null=True, blank=True, related_name='service_hours')
    opportunity = models.ForeignKey(
        VolunteerOpportunity, on_delete=models.SET_NULL, null=True, blank=True, related_name='service_hours')
    title = models.CharField(max_length=120)
    date = models.DateField()
    hours = models.DecimalField(max_digits=4, decimal_places=1)
    note = models.CharField(max_length=300, blank=True)
    source = models.CharField(max_length=10, choices=Source.choices, default=Source.SELF)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='service_hours_decisions')
    decided_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name_plural = 'service hours'
        ordering = ['-date', '-created_at']

    def __str__(self):
        return f'{self.contact.full_name}: {self.hours} h on {self.date}'


class Testimonial(models.Model):
    """A testimony. Staff-entered quotes (source=staff) feed the website as
    before; member-submitted ones (source=app, design 17) go through
    moderation and appear on the website only with website consent (D-61)."""

    class Source(models.TextChoices):
        STAFF = 'staff', 'Entered by staff'
        APP = 'app', 'Shared in the app'

    class Status(models.TextChoices):
        SUBMITTED = 'submitted', 'Waiting for review'
        IN_REVIEW = 'in_review', 'Being reviewed'
        CHANGES_SUGGESTED = 'changes_suggested', 'Edit suggested, writer to answer'
        PUBLISHED = 'published', 'Published'
        DECLINED = 'declined', 'Declined'
        WITHDRAWN = 'withdrawn', 'Withdrawn'

    class Theme(models.TextChoices):
        PEACE = 'peace', 'Peace'
        PRACTICE = 'practice', 'Practice'
        FAMILY = 'family', 'Family'
        GRATITUDE = 'gratitude', 'Gratitude'
        OTHER = 'other', 'Other'

    class NameDisplay(models.TextChoices):
        SHORT = 'short', 'First name, initial and centre'
        FULL = 'full', 'Full name'
        ANONYMOUS = 'anonymous', 'No name shown'

    name = models.CharField(max_length=255)
    role = models.CharField(max_length=255, help_text='e.g. Community Member')
    avatar = models.ImageField(upload_to='testimonials/', blank=True)
    quote = models.TextField()
    is_published = models.BooleanField(default=True)
    order = models.PositiveIntegerField(default=0, help_text='Lower numbers appear first.')
    created_at = models.DateTimeField(auto_now_add=True)
    # App testimonies (design 17).
    source = models.CharField(max_length=10, choices=Source.choices, default=Source.STAFF)
    contact = models.ForeignKey(
        'members.Contact', on_delete=models.SET_NULL, null=True, blank=True, related_name='testimonies')
    centre = models.ForeignKey(
        'centres.Centre', on_delete=models.SET_NULL, null=True, blank=True, related_name='testimonies')
    title = models.CharField(max_length=120, blank=True)
    theme = models.CharField(max_length=10, choices=Theme.choices, blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PUBLISHED)
    name_display = models.CharField(max_length=10, choices=NameDisplay.choices, default=NameDisplay.FULL)
    website_consent = models.BooleanField(
        default=False, help_text='The writer agreed to the website and printed materials.')
    consented_at = models.DateTimeField(null=True, blank=True)
    suggested_quote = models.TextField(blank=True, help_text="The editor's shortened version (D-63).")
    editor_note = models.CharField(max_length=500, blank=True, help_text='Shown to the writer with the suggestion.')
    writer_kept_original = models.BooleanField(default=False)
    decline_reason = models.CharField(max_length=500, blank=True, help_text='Shown to the writer.')
    health_note = models.BooleanField(
        default=False, help_text='Show "A personal experience, not medical advice" (D-62).')
    published_at = models.DateTimeField(null=True, blank=True)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='testimonies_reviewed')
    updated_at = models.DateTimeField(auto_now=True, null=True)

    class Meta:
        ordering = ['order', '-created_at']

    def __str__(self):
        return f'{self.name} — {self.title or self.role}'

    @property
    def is_live(self):
        return self.is_published and self.status == self.Status.PUBLISHED


class TeamMember(models.Model):
    name = models.CharField(max_length=255)
    role = models.CharField(max_length=255)
    bio = models.TextField()
    image = models.ImageField(upload_to='team/', blank=True)
    order = models.PositiveIntegerField(default=0, help_text='Lower numbers appear first.')
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['order', 'name']

    def __str__(self):
        return f'{self.name} — {self.role}'


class ImpactStat(models.Model):
    label = models.CharField(max_length=100, help_text='e.g. Lives Transformed')
    value = models.PositiveIntegerField()
    prefix = models.CharField(max_length=10, blank=True, help_text='e.g. $')
    suffix = models.CharField(max_length=10, blank=True, help_text='e.g. +')
    order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['order']

    def __str__(self):
        return f'{self.label}: {self.prefix}{self.value}{self.suffix}'


class ContactSubmission(models.Model):
    name = models.CharField(max_length=255)
    email = models.EmailField()
    subject = models.CharField(max_length=255)
    message = models.TextField()
    is_read = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.name} — {self.subject}'


class VolunteerApplication(models.Model):
    class Status(models.TextChoices):
        PENDING = 'pending', 'Pending'
        REVIEWED = 'reviewed', 'Reviewed'
        ACCEPTED = 'accepted', 'Accepted'
        DECLINED = 'declined', 'Declined'

    name = models.CharField(max_length=255)
    email = models.EmailField()
    phone = PhoneNumberField()
    centre_preference = models.CharField(max_length=255, blank=True)
    skills = models.TextField(blank=True)
    availability = models.CharField(max_length=255)
    message = models.TextField(blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.name} — {self.get_status_display()}'


class JoinCentreRequest(models.Model):
    class Status(models.TextChoices):
        PENDING = 'pending', 'Pending'
        APPROVED = 'approved', 'Approved'
        DECLINED = 'declined', 'Declined'

    name = models.CharField(max_length=255)
    email = models.EmailField()
    phone = PhoneNumberField()
    centre = models.ForeignKey('centres.Centre', on_delete=models.CASCADE, related_name='join_requests')
    message = models.TextField(blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.name} → {self.centre.name}'


class NewsletterSubscriber(models.Model):
    email = models.EmailField(unique=True)
    is_active = models.BooleanField(default=True)
    subscribed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-subscribed_at']

    def __str__(self):
        return self.email
