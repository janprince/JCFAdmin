"""Wallpapers and the media kit (D-126).

Staff upload both in the dashboard. Wallpapers are public, though one may
be kept for members through its audience; the media kit — logos, photos
and documents for members to use when they speak about JCF — is always
members-only. A wallpaper comes in up to three sizes: phone (required),
tablet and desktop. Each image records its own width and height.
"""
from django.db import models

from mobile_api import tiers


class Wallpaper(models.Model):

    class Category(models.TextChoices):
        # The app's chips, in this order.
        COSMIC = 'cosmic', 'Cosmic'
        NATURE = 'nature', 'Nature'
        LIGHT = 'light', 'Light'
        SYMBOLS = 'symbols', 'Symbols'

    class Audience(models.TextChoices):
        PUBLIC = tiers.PUBLIC, 'Public (everyone)'
        MEMBERS = tiers.MEMBERS, 'Members & students'

    title = models.CharField(max_length=120)
    category = models.CharField(
        max_length=16, choices=Category.choices, default=Category.COSMIC)
    image_phone = models.ImageField(
        upload_to='wallpapers/phone/',
        width_field='phone_width', height_field='phone_height',
        help_text='Portrait, e.g. 1290 × 2796. Also the thumbnail.')
    phone_width = models.PositiveIntegerField(null=True, blank=True, editable=False)
    phone_height = models.PositiveIntegerField(null=True, blank=True, editable=False)
    image_tablet = models.ImageField(
        upload_to='wallpapers/tablet/', blank=True,
        width_field='tablet_width', height_field='tablet_height',
        help_text='Optional, e.g. 2048 × 2732.')
    tablet_width = models.PositiveIntegerField(null=True, blank=True, editable=False)
    tablet_height = models.PositiveIntegerField(null=True, blank=True, editable=False)
    image_desktop = models.ImageField(
        upload_to='wallpapers/desktop/', blank=True,
        width_field='desktop_width', height_field='desktop_height',
        help_text='Optional, landscape, e.g. 2560 × 1440.')
    desktop_width = models.PositiveIntegerField(null=True, blank=True, editable=False)
    desktop_height = models.PositiveIntegerField(null=True, blank=True, editable=False)
    audience = models.CharField(
        max_length=10, choices=Audience.choices, default=Audience.PUBLIC)
    order = models.PositiveIntegerField(
        default=0, help_text='Lower numbers appear first.')
    is_published = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['order', '-created_at', 'id']
        indexes = [models.Index(fields=['is_published', 'audience'])]

    def save(self, *args, **kwargs):
        # A cleared optional size keeps no stale dimensions.
        if not self.image_tablet:
            self.tablet_width = self.tablet_height = None
        if not self.image_desktop:
            self.desktop_width = self.desktop_height = None
        super().save(*args, **kwargs)

    def sizes(self):
        """{size: (file, width, height)} for the sizes uploaded."""
        found = {}
        for name in ('phone', 'tablet', 'desktop'):
            image = getattr(self, f'image_{name}')
            if image:
                found[name] = (image, getattr(self, f'{name}_width'),
                               getattr(self, f'{name}_height'))
        return found

    def __str__(self):
        return self.title


class MediaKitAsset(models.Model):
    """A logo, photo or document for members (always members-only)."""

    class Kind(models.TextChoices):
        LOGO = 'logo', 'Logo'
        PHOTO = 'photo', 'Photo'
        DOCUMENT = 'document', 'Document'

    title = models.CharField(max_length=120)
    description = models.TextField(blank=True)
    kind = models.CharField(
        max_length=10, choices=Kind.choices, default=Kind.LOGO)
    file = models.FileField(upload_to='media-kit/')
    thumbnail = models.ImageField(
        upload_to='media-kit/thumbs/', blank=True,
        help_text='Optional preview, e.g. for a document.')
    size_bytes = models.PositiveBigIntegerField(
        null=True, blank=True, help_text='Filled from the upload.')
    order = models.PositiveIntegerField(
        default=0, help_text='Lower numbers appear first.')
    is_published = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['order', '-created_at', 'id']
        verbose_name = 'media kit asset'

    def save(self, *args, **kwargs):
        if self.file:
            fresh = not getattr(self.file, '_committed', True)
            if fresh or self.size_bytes is None:
                try:
                    self.size_bytes = self.file.size
                except (OSError, ValueError, NotImplementedError):
                    pass
        super().save(*args, **kwargs)

    def __str__(self):
        return self.title
