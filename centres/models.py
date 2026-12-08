from django.db import models
from django.utils.text import slugify
from phonenumber_field.modelfields import PhoneNumberField


class Centre(models.Model):
    name = models.CharField(max_length=255)
    slug = models.SlugField(max_length=255, unique=True)
    location = models.CharField(max_length=255, help_text='City name, e.g. Accra')
    address = models.CharField(max_length=500)
    country = models.CharField(max_length=100, default='Ghana')
    image = models.ImageField(upload_to='centres/', blank=True)
    description = models.TextField()
    leader_name = models.CharField(max_length=255)
    leader_title = models.CharField(max_length=255, help_text='e.g. Centre Director')
    leader_avatar = models.ImageField(upload_to='centres/leaders/', blank=True)
    contact_email = models.EmailField()
    contact_phone = PhoneNumberField()
    whatsapp_link = models.URLField(blank=True, help_text='WhatsApp group invite link.')
    telegram_link = models.URLField(blank=True, help_text='Telegram group invite link.')
    latitude = models.DecimalField(max_digits=9, decimal_places=6, blank=True, null=True)
    longitude = models.DecimalField(max_digits=9, decimal_places=6, blank=True, null=True)
    # Design 14 (D-45, D-46): the facts the finder filters on and the
    # visit-planning text, all edited in the dashboard.
    kind = models.CharField(
        max_length=20, choices=[
            ('centre', 'Centre'),
            ('home_circle', 'Home circle'),
            ('retreat_house', 'Retreat house'),
        ], default='centre',
        help_text='A home circle shows its area only, never the street address (D-45).')
    area = models.CharField(
        max_length=255, blank=True,
        help_text='Neighbourhood shown in lists, e.g. East Legon.')
    wheelchair_access = models.BooleanField(default=False)
    childrens_programme = models.BooleanField(default=False)
    directions_note = models.CharField(
        max_length=300, blank=True,
        help_text='How to find the door, e.g. "Ask for the meditation centre near the police station."')
    first_visit_note = models.TextField(
        blank=True,
        help_text='What a newcomer should know before a first visit (14.5, plan a visit).')
    timezone_name = models.CharField(
        max_length=64, default='Africa/Accra',
        help_text='The centre\'s time zone, used for office hours.')
    office_days = models.CharField(
        max_length=20, blank=True,
        help_text='Office days as ISO weekday numbers, e.g. 2,3,4,5,6 for Tue-Sat.')
    office_opens = models.TimeField(null=True, blank=True)
    office_closes = models.TimeField(null=True, blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['name']

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = slugify(self.name)
        super().save(*args, **kwargs)

    @property
    def member_count(self):
        # If set by .annotate(), use that; otherwise query
        if hasattr(self, '_member_count'):
            return self._member_count
        return self.members.count()

    @member_count.setter
    def member_count(self, value):
        self._member_count = value

    def __str__(self):
        return f'{self.name} ({self.country})'


    def office_weekdays(self):
        days = set()
        for part in (self.office_days or '').split(','):
            part = part.strip()
            if part.isdigit() and 1 <= int(part) <= 7:
                days.add(int(part))
        return sorted(days)


class CentreFollow(models.Model):
    """A contact following a centre for its news (14.5 Follow, 14.10).
    D-47: anyone signed in may follow many; the home centre
    (`Contact.centre`) is separate and changes only through staff."""

    contact = models.ForeignKey(
        'members.Contact', on_delete=models.CASCADE, related_name='centre_follows')
    centre = models.ForeignKey(
        Centre, on_delete=models.CASCADE, related_name='follows')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['contact', 'centre'], name='uniq_centre_follow'),
        ]

    def __str__(self):
        return f'{self.contact_id} follows {self.centre_id}'
