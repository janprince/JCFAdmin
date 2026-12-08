"""Music & chants (designs 5.15–5.18).

Staff author tracks — chants, songs, instrumentals and sleep audio — and
curate playlists in the dashboard. Members make their own private
playlists in the app (D-125); a playlist may hold chants and teachings.
"""
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q
from django.utils.text import slugify

from mobile_api import tiers


def _unique_slug(model, title, pk=None, max_length=255):
    """A slug from [title], suffixed -2, -3… until no other row has it."""
    base = slugify(title)[:max_length - 6] or 'item'
    slug = base
    n = 2
    while model.objects.filter(slug=slug).exclude(pk=pk).exists():
        slug = f'{base}-{n}'
        n += 1
    return slug


class Track(models.Model):
    """One piece of audio in the Music & chants library."""

    class Kind(models.TextChoices):
        # The library's chips, in this order (design 5.15).
        CHANT = 'chant', 'Chant'
        SONG = 'song', 'Song'
        INSTRUMENTAL = 'instrumental', 'Instrumental'
        SLEEP = 'sleep', 'Sleep'

    class Audience(models.TextChoices):
        # The three tiers of mobile_api/tiers.py.
        PUBLIC = tiers.PUBLIC, 'Public (everyone)'
        MEMBERS = tiers.MEMBERS, 'Members & students'
        STUDENTS = tiers.STUDENTS, 'Private (students only)'

    class Language(models.TextChoices):
        ENGLISH = 'english', 'English'
        TWI = 'twi', 'Twi'
        NONE = 'none', 'No words'

    title = models.CharField(max_length=255)
    slug = models.SlugField(max_length=255, unique=True, blank=True)
    kind = models.CharField(
        max_length=16, choices=Kind.choices, default=Kind.CHANT)
    credit = models.CharField(
        max_length=255, blank=True,
        help_text='Who sings or plays it, shown under the title, e.g. '
                  '"JCF Choir · Accra" or "Kumasi Centre".')
    audio_file = models.FileField(
        upload_to='music/audio/', blank=True,
        help_text='The audio, hosted on R2.')
    audio_url = models.URLField(
        blank=True, help_text='Or an external audio URL (used when no file).')
    duration_seconds = models.PositiveIntegerField(null=True, blank=True)
    file_size_bytes = models.PositiveBigIntegerField(
        null=True, blank=True,
        help_text='Filled from the upload. Powers "Download all · 41 MB".')
    cover = models.ImageField(
        upload_to='music/covers/', blank=True,
        help_text='Square artwork works best.')
    words = models.TextField(
        blank=True,
        help_text='The words, as sung. One line per line; a blank line '
                  'between verses.')
    meaning = models.TextField(
        blank=True,
        help_text='What the words mean, or a translation.')
    language = models.CharField(
        max_length=16, choices=Language.choices, default=Language.ENGLISH)
    audience = models.CharField(
        max_length=10, choices=Audience.choices, default=Audience.PUBLIC)
    order = models.PositiveIntegerField(
        default=0, help_text='Lower numbers appear first.')
    is_published = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['order', '-created_at', 'id']
        indexes = [models.Index(fields=['kind', 'is_published'])]

    def clean(self):
        if not self.audio_file and not self.audio_url:
            raise ValidationError('Upload an audio file or give its URL.')

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = _unique_slug(Track, self.title, self.pk)
        # A fresh upload knows its size; an external URL does not.
        # Staff may type a size for a linked file; otherwise it is unknown.
        if self.audio_file:
            fresh = not getattr(self.audio_file, '_committed', True)
            if fresh or self.file_size_bytes is None:
                try:
                    self.file_size_bytes = self.audio_file.size
                except (OSError, ValueError, NotImplementedError):
                    pass
        super().save(*args, **kwargs)

    @property
    def resolved_audio_url(self):
        if self.audio_file:
            return self.audio_file.url
        return self.audio_url

    @property
    def cover_url(self):
        return self.cover.url if self.cover else ''

    def __str__(self):
        return self.title


class Playlist(models.Model):
    """A list of tracks and teachings.

    Without an owner it is curated by JCF, authored in the dashboard and
    shown to everyone who may open it. With an owner it is a member's own,
    private to them (D-125).
    """

    title = models.CharField(max_length=120)
    slug = models.SlugField(max_length=140, unique=True, blank=True)
    description = models.TextField(blank=True)
    cover = models.ImageField(upload_to='music/playlists/', blank=True)
    owner = models.ForeignKey(
        'members.Contact', on_delete=models.CASCADE, null=True, blank=True,
        related_name='playlists',
        help_text='Empty for a JCF playlist; set for a member\'s own.')
    is_featured = models.BooleanField(
        default=False,
        help_text='"Playlist of the week" on the Music & chants page. '
                  'Only one playlist carries it.')
    is_published = models.BooleanField(default=True)
    order = models.PositiveIntegerField(
        default=0, help_text='Lower numbers appear first.')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['order', '-created_at', 'id']
        indexes = [models.Index(fields=['owner', 'is_published'])]

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = _unique_slug(Playlist, self.title, self.pk, 140)
        if self.owner_id is not None:
            # A member's playlist is never the playlist of the week.
            self.is_featured = False
        super().save(*args, **kwargs)
        if self.is_featured:
            Playlist.objects.filter(is_featured=True).exclude(
                pk=self.pk).update(is_featured=False)

    @property
    def is_curated(self):
        return self.owner_id is None

    @property
    def cover_url(self):
        return self.cover.url if self.cover else ''

    def __str__(self):
        return self.title


class PlaylistItem(models.Model):
    """One entry of a playlist: a track or a teaching, never both."""

    playlist = models.ForeignKey(
        Playlist, on_delete=models.CASCADE, related_name='items')
    track = models.ForeignKey(
        Track, on_delete=models.CASCADE, null=True, blank=True,
        related_name='playlist_items')
    teaching = models.ForeignKey(
        'teachings.Teaching', on_delete=models.CASCADE, null=True,
        blank=True, related_name='playlist_items')
    order = models.PositiveIntegerField(default=0)
    added_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['order', 'id']
        constraints = [
            models.CheckConstraint(
                condition=(Q(track__isnull=False, teaching__isnull=True)
                           | Q(track__isnull=True, teaching__isnull=False)),
                name='playlist_item_track_xor_teaching'),
        ]

    def clean(self):
        if bool(self.track_id) == bool(self.teaching_id):
            raise ValidationError('Pick a track or a teaching, not both.')

    @property
    def kind(self):
        return 'track' if self.track_id else 'teaching'

    def __str__(self):
        return f'{self.playlist.title} #{self.order}'


class TrackPlay(models.Model):
    """When a member last played a track: "Recently played" (5.15)."""

    contact = models.ForeignKey(
        'members.Contact', on_delete=models.CASCADE,
        related_name='track_plays')
    track = models.ForeignKey(
        Track, on_delete=models.CASCADE, related_name='plays')
    play_count = models.PositiveIntegerField(default=1)
    last_played_at = models.DateTimeField()

    class Meta:
        ordering = ['-last_played_at']
        constraints = [
            models.UniqueConstraint(
                fields=['contact', 'track'], name='unique_track_play'),
        ]

    def __str__(self):
        return f'{self.contact_id} played {self.track_id}'
