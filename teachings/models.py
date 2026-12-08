from django.db import models
from django.utils.text import slugify


class TeachingSeries(models.Model):
    """A grouping of teachings (e.g. an InnerSpace course or lecture series).

    This is what the mobile app calls a *course*.
    """

    class Category(models.TextChoices):
        """Drives which packaged artwork the app falls back to when a
        series has no cover of its own."""
        AWARENESS = 'awareness', 'Awareness & foundations'
        PRACTICE = 'practice', 'Meditation & practice'
        COMMUNICATION = 'communication', 'Communication & relationships'
        OTHER = 'other', 'Other'

    title = models.CharField(max_length=255, unique=True)
    slug = models.SlugField(max_length=255, unique=True, blank=True)
    description = models.TextField(blank=True)
    cover = models.ImageField(upload_to='teachings/series/', blank=True)
    category = models.CharField(
        max_length=16, choices=Category.choices, default=Category.OTHER)
    facilitator = models.CharField(
        max_length=255, blank=True, default='Dr. Baffour Jan')
    order = models.PositiveIntegerField(default=0, help_text='Lower numbers appear first.')
    is_published = models.BooleanField(default=True)
    is_recommended = models.BooleanField(
        default=False,
        help_text='Eligible for the Recommended for You row.')
    recommendation_reason = models.CharField(
        max_length=120, blank=True,
        help_text='Shown verbatim, e.g. "Continue your learning path".')
    start_here = models.BooleanField(
        default=False,
        help_text='The "Start here" course on the Learn tab. Only one '
                  'series carries it; without one, the app falls back to '
                  'the first recommended series.')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name_plural = 'teaching series'
        ordering = ['order', 'title']

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = slugify(self.title)
        super().save(*args, **kwargs)
        if self.start_here:
            # One "Start here" at a time: ticking it on a series moves it.
            TeachingSeries.objects.filter(start_here=True).exclude(
                pk=self.pk).update(start_here=False)

    def __str__(self):
        return self.title


class TeachingTopic(models.Model):
    """A subject a teaching is about (Awareness, Healing, Service…).

    Staff edit the list in the dashboard; the app's library filters by it
    and the teaching page shows the first one as a badge. Separate from a
    series' category, which only picks fallback artwork.
    """

    name = models.CharField(max_length=80, unique=True)
    slug = models.SlugField(max_length=80, unique=True, blank=True)
    order = models.PositiveIntegerField(
        default=0, help_text='Lower numbers appear first.')
    is_active = models.BooleanField(
        default=True, help_text='Inactive topics are hidden from the app.')

    class Meta:
        ordering = ['order', 'name']

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = slugify(self.name)
        super().save(*args, **kwargs)

    def __str__(self):
        return self.name


class TeachingModule(models.Model):
    """A chapter within a series.

    Optional on purpose: series authored before modules existed keep their
    lessons attached straight to the series, and the app reports a module
    count of zero rather than inventing one.
    """

    series = models.ForeignKey(
        TeachingSeries, on_delete=models.CASCADE, related_name='modules')
    class Icon(models.TextChoices):
        """The level's badge on the journey map (design 6.11). The app
        draws a packaged icon for each; blank uses the default star."""
        DEFAULT = '', 'Default (star)'
        SEED = 'seed', 'Seed'
        LOTUS = 'lotus', 'Lotus'
        MOUNTAIN = 'mountain', 'Mountain'
        SUN = 'sun', 'Sun'
        MOON = 'moon', 'Moon'
        HEART = 'heart', 'Heart'
        EYE = 'eye', 'Eye'

    title = models.CharField(max_length=255)
    description = models.TextField(blank=True)
    order = models.PositiveIntegerField(default=0)
    is_published = models.BooleanField(default=True)

    # The module as a journey level (designs 6.11–6.14, D-06 proposal,
    # D-07 working rule): a level is complete when every lesson in it is
    # done, the practice-days requirement (if any) is met and the
    # reflection lesson (if any) is done.
    summary = models.CharField(
        max_length=255, blank=True,
        help_text='One line shown under the level title in the app, e.g. '
                  '"Learn to notice your inner states without being '
                  'carried by them." Falls back to the description.')
    required_practice_days = models.PositiveSmallIntegerField(
        null=True, blank=True,
        help_text='Days of practice needed to complete this level, counted '
                  'from the day the student starts it. Blank: none.')
    reflection_lesson = models.ForeignKey(
        'Teaching', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='reflection_for_levels',
        limit_choices_to={'lesson_type': 'reflection'},
        help_text='A reflection lesson the student must complete to finish '
                  'this level. Blank: none.')
    icon = models.CharField(
        max_length=12, choices=Icon.choices, blank=True, default='',
        help_text='The badge drawn for this level on the journey map.')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['order', 'id']
        constraints = [
            models.UniqueConstraint(
                fields=['series', 'title'], name='uniq_module_title_in_series'),
        ]

    def clean(self):
        from django.core.exceptions import ValidationError
        lesson = self.reflection_lesson
        if lesson is not None:
            if lesson.lesson_type != 'reflection':
                raise ValidationError(
                    {'reflection_lesson': 'Pick a lesson of type Reflection.'})
            if self.series_id and lesson.series_id != self.series_id:
                raise ValidationError(
                    {'reflection_lesson': 'Pick a lesson from this course.'})

    def __str__(self):
        return f'{self.series.title} — {self.title}'


def _upload_size(field_file, current):
    """The size of [field_file] when freshly uploaded or not yet known;
    None once the file is cleared."""
    if not field_file:
        return None
    fresh = not getattr(field_file, '_committed', True)
    if fresh or current is None:
        try:
            return field_file.size
        except (OSError, ValueError, NotImplementedError):
            return current
    return current


class Teaching(models.Model):
    class Format(models.TextChoices):
        LECTURE = 'lecture', 'Lecture'
        INTERVIEW = 'interview', 'Interview'
        LIVE = 'live', 'Live'
        DOCUMENTARY = 'documentary', 'Documentary'
        PROMOTIONAL = 'promotional', 'Promotional'

    class Status(models.TextChoices):
        PENDING = 'pending', 'Pending'
        ARCHIVE = 'archive', 'Archive'
        PUBLISHED = 'published', 'Published'

    class Language(models.TextChoices):
        ENGLISH = 'english', 'English'
        TWI = 'twi', 'Twi'

    class Tier(models.TextChoices):
        GENERAL = 'general', 'General (open to everyone)'
        PREMIUM = 'premium', 'Private (students only)'

    class MediaKind(models.TextChoices):
        VIDEO = 'video', 'Video'
        AUDIO = 'audio', 'Audio'

    class LessonType(models.TextChoices):
        """How the app opens this lesson. Wider than `media_kind`, which
        only ever described a media file."""
        VIDEO = 'video', 'Video'
        AUDIO = 'audio', 'Audio'
        WRITTEN = 'written', 'Written'
        REFLECTION = 'reflection', 'Reflection'
        PRACTICE = 'practice', 'Practice'
        QUIZ = 'quiz', 'Quiz'
        LIVE = 'live', 'Live session'
        RESOURCE = 'resource', 'Downloadable resource'

    topic = models.CharField(max_length=255, unique=True)
    slug = models.SlugField(max_length=255, unique=True, blank=True)
    author = models.CharField(
        max_length=255, default='Dr. Baffour Jan',
        help_text='Shown as the teaching attribution in the app.')
    format = models.CharField(max_length=50, choices=Format.choices, default=Format.LECTURE)
    language = models.CharField(max_length=50, choices=Language.choices, default=Language.ENGLISH)
    status = models.CharField(max_length=50, choices=Status.choices, default=Status.PENDING)
    description = models.TextField(blank=True)

    # Access tier — premium content is gated to members/students.
    tier = models.CharField(max_length=10, choices=Tier.choices, default=Tier.GENERAL)

    # Grouping
    series = models.ForeignKey(
        TeachingSeries, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='teachings',
    )
    module = models.ForeignKey(
        TeachingModule, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='teachings')
    order = models.PositiveIntegerField(default=0, help_text='Order within a series.')
    lesson_type = models.CharField(
        max_length=12, choices=LessonType.choices, default=LessonType.VIDEO)
    prerequisite = models.ForeignKey(
        'self', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='unlocks',
        help_text='Lesson that must be completed before this one opens.')
    topics = models.ManyToManyField(
        TeachingTopic, blank=True, related_name='teachings',
        help_text='What the teaching is about. The first is shown as its '
                  'badge in the app.')
    downloadable = models.BooleanField(
        default=False,
        help_text='Whether this lesson may be taken offline. Not every '
                  'lesson can be — licensing and live sessions differ.')

    # Media — supports BOTH a YouTube link and/or an R2-hosted file.
    media_kind = models.CharField(max_length=10, choices=MediaKind.choices, default=MediaKind.VIDEO)
    youtube_url = models.URLField(blank=True, help_text='YouTube URL, if hosted on YouTube.')
    media_file = models.FileField(upload_to='teachings/media/', blank=True,
                                  help_text='Video/audio file hosted on R2.')
    media_size_bytes = models.PositiveBigIntegerField(
        null=True, blank=True,
        help_text='Filled from the upload. The "Standard" download size.')
    media_file_high = models.FileField(
        upload_to='teachings/media/high/', blank=True,
        help_text='Optional higher-quality video for "High" downloads; the '
                  'standard file is the media file above.')
    media_high_size_bytes = models.PositiveBigIntegerField(
        null=True, blank=True,
        help_text='Filled from the upload. The "High" download size.')
    thumbnail = models.ImageField(upload_to='teachings/thumbs/', blank=True)
    duration_seconds = models.PositiveIntegerField(null=True, blank=True)
    captions_url = models.URLField(
        blank=True,
        help_text='WebVTT captions for the video (a .vtt link). The app '
                  'shows a CC button only when this is set.')

    # Written teachings (design 5.8).
    body = models.TextField(
        blank=True,
        help_text='The text of a written teaching, in Markdown: blank lines '
                  'between paragraphs, "# " for a heading, "> " for a '
                  'quote, "- " for a list, **bold** and *italic*. Raw HTML '
                  'is shown as plain text.')
    translation_of = models.ForeignKey(
        'self', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='translations',
        help_text='The original this teaching translates. Links the '
                  'versions so the app can offer "Also in Twi".')

    view_count = models.PositiveIntegerField(
        default=0, help_text='Times the teaching was opened in the app.')

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['order', '-created_at']

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = slugify(self.topic)
        # A fresh upload knows its size (as music.Track does); a cleared
        # file has none.
        self.media_size_bytes = _upload_size(
            self.media_file, self.media_size_bytes)
        self.media_high_size_bytes = _upload_size(
            self.media_file_high, self.media_high_size_bytes)
        super().save(*args, **kwargs)

    @property
    def is_premium(self):
        return self.tier == self.Tier.PREMIUM

    @property
    def kind(self):
        """Video, audio or written — what the library's format chips mean.

        Derived from the lesson type and media kind, not from `format`,
        which says whether it was a lecture or an interview.
        """
        if self.lesson_type == self.LessonType.WRITTEN:
            return 'written'
        return self.media_kind

    @property
    def word_count(self):
        return len(self.body.split()) if self.body else 0

    @property
    def read_minutes(self):
        """Minutes to read the body at 200 words a minute, rounded up;
        None without a body."""
        words = self.word_count
        if not words:
            return None
        return max(1, -(-words // 200))

    def translation_group(self):
        """Every version of this teaching, itself included: the original
        and everything that names it as `translation_of`."""
        root = self.translation_of or self
        return Teaching.objects.filter(
            models.Q(pk=root.pk) | models.Q(translation_of=root))

    @property
    def media_url(self):
        """Public R2 URL for the uploaded media file, if any."""
        if self.media_file:
            return self.media_file.url
        return ''

    def __str__(self):
        return self.topic


class TeachingChapter(models.Model):
    """A titled point in a video or audio teaching (design 5.5).

    The app lists chapters under the description; tapping one starts
    playback there.
    """

    teaching = models.ForeignKey(
        Teaching, on_delete=models.CASCADE, related_name='chapters')
    at_seconds = models.PositiveIntegerField(
        help_text='Where the chapter starts, in seconds from the beginning.')
    title = models.CharField(max_length=120)
    order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['order', 'at_seconds', 'id']

    def __str__(self):
        return f'{self.teaching.topic} @ {self.at_seconds}s — {self.title}'


class TeachingProgress(models.Model):
    """A member's position in a teaching — powers Continue Learning
    (design 26). Rows are created on first open; completion is an explicit
    member action until the in-app player reports playback position."""

    contact = models.ForeignKey(
        'members.Contact', on_delete=models.CASCADE,
        related_name='teaching_progress')
    teaching = models.ForeignKey(
        Teaching, on_delete=models.CASCADE, related_name='progress_rows')
    percent = models.PositiveSmallIntegerField(default=0)
    position_seconds = models.PositiveIntegerField(null=True, blank=True)
    completed = models.BooleanField(default=False)
    last_viewed_at = models.DateTimeField(auto_now=True)
    created_at = models.DateTimeField(auto_now_add=True)
    # Set when the member removes this row from their history (or clears
    # it all). The progress itself is kept (D-127). Written with
    # queryset.update() so `last_viewed_at` is not bumped: the row shows
    # again only once it is viewed after this moment.
    history_hidden_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-last_viewed_at']
        verbose_name_plural = 'teaching progress'
        constraints = [
            models.UniqueConstraint(
                fields=['contact', 'teaching'], name='unique_contact_teaching'),
        ]

    def __str__(self):
        return f'{self.contact_id} -> {self.teaching.topic}: {self.percent}%'


class TeachingResource(models.Model):
    """Something to take away from a lesson (design 5.11): a worksheet, a
    link or an audio track.

    A resource follows its teaching's tier — it is only sent with an open
    teaching page, never with the locked preview — so it has no access
    setting of its own.
    """

    class Kind(models.TextChoices):
        PDF = 'pdf', 'PDF'
        LINK = 'link', 'Link'
        AUDIO = 'audio', 'Audio'

    teaching = models.ForeignKey(
        Teaching, on_delete=models.CASCADE, related_name='resources')
    title = models.CharField(max_length=120)
    kind = models.CharField(
        max_length=8, choices=Kind.choices, default=Kind.PDF)
    file = models.FileField(
        upload_to='teachings/resources/', blank=True,
        help_text='A file hosted on R2 (a PDF or an audio track).')
    url = models.URLField(
        blank=True, help_text='Or a link, when the resource lives elsewhere.')
    order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['order', 'id']

    def clean(self):
        from django.core.exceptions import ValidationError
        if not self.file and not self.url:
            raise ValidationError('Upload a file or give a link.')
        if self.file and self.url:
            raise ValidationError('Give a file or a link, not both.')

    @property
    def link(self):
        """Where the app opens it: the R2 file, else the link."""
        if self.file:
            return self.file.url
        return self.url

    def __str__(self):
        return f'{self.teaching.topic} — {self.title}'
