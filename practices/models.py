"""
Guided practices + daily practice logging — the InnerSpace practice engine
(design 27): today's practice, streaks, weekly goal, practice library.
"""
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils.text import slugify

# The weekly goal is the member's own, 1–7 days a week (D-164).
WEEKLY_GOAL = 5
WEEKLY_GOAL_RANGE = (1, 7)

# The language codes a practice can be guided in. The same codes as a
# teaching's language, so the app translates them with the labels it
# already has.
PRACTICE_LANGUAGES = ('english', 'twi')

# A practice's length band, for the library's length chips (D-162):
# short is up to 10 minutes, medium 11–20, long over 20.
LENGTH_BANDS = {
    'short': (0, 10),
    'medium': (11, 20),
    'long': (21, None),
}


def validate_steps(value):
    """"How it unfolds" (design 6.3): an ordered list of
    ``{"title": str, "detail": str?, "start_seconds": int?}``.

    ``start_seconds`` is where the step begins in the guided audio, so the
    session screen can follow along; when given, each step must start
    after the one before.
    """
    if not isinstance(value, list):
        raise ValidationError('Steps must be a list.')
    last = -1
    for index, step in enumerate(value, 1):
        if not isinstance(step, dict):
            raise ValidationError(f'Step {index} must be an object.')
        title = step.get('title')
        if not isinstance(title, str) or not title.strip():
            raise ValidationError(f'Step {index} needs a title.')
        detail = step.get('detail', '')
        if not isinstance(detail, str):
            raise ValidationError(f'Step {index}: detail must be text.')
        start = step.get('start_seconds')
        if start is not None:
            if not isinstance(start, int) or isinstance(start, bool) \
                    or start < 0:
                raise ValidationError(
                    f'Step {index}: start must be whole seconds, 0 or more.')
            if start <= last:
                raise ValidationError(
                    f'Step {index} must start after step {index - 1}.')
            last = start
        extra = set(step) - {'title', 'detail', 'start_seconds'}
        if extra:
            raise ValidationError(
                f'Step {index} has unknown keys: {", ".join(sorted(extra))}.')


class Practice(models.Model):
    class Category(models.TextChoices):
        # The design's four categories (D-162). Migration 0005 moved the
        # old values: breathing -> breath; morning, reflection and
        # general -> meditation.
        MEDITATION = 'meditation', 'Meditation'
        BREATH = 'breath', 'Breath'
        BODY = 'body', 'Body'
        SLEEP = 'sleep', 'Sleep'

    class Audience(models.TextChoices):
        # Three tiers, matching who may open what:
        #   public   — everyone, signed in or not
        #   members  — signed-in members and students
        #   students — private; students only
        PUBLIC = 'public', 'Public (free intro)'
        MEMBERS = 'members', 'Members & students'
        STUDENTS = 'students', 'Private (students only)'

    title = models.CharField(max_length=255, unique=True)
    slug = models.SlugField(max_length=255, unique=True, blank=True)
    description = models.TextField(blank=True)
    category = models.CharField(
        max_length=12, choices=Category.choices, default=Category.MEDITATION)
    minutes = models.PositiveSmallIntegerField(default=10)
    guide = models.CharField(
        max_length=120, blank=True,
        help_text='Who guides it, e.g. "Dr. Baffour Jan".')
    languages = models.JSONField(
        default=list, blank=True,
        help_text='Language codes the guidance is in, e.g. ["english", "twi"].')
    steps = models.JSONField(
        default=list, blank=True, validators=[validate_steps],
        help_text='"How it unfolds": [{"title", "detail", "start_seconds"}].')
    level = models.ForeignKey(
        'teachings.TeachingModule', on_delete=models.SET_NULL,
        null=True, blank=True, related_name='practices',
        help_text='The journey level (a course module) this practice '
                  'belongs to. A students-only practice stays locked until '
                  'the student reaches it (D-167).')
    audience = models.CharField(
        max_length=10, choices=Audience.choices, default=Audience.MEMBERS)
    image = models.ImageField(
        upload_to='practices/images/', blank=True,
        help_text="Artwork for the app's practice cards (square works best).")
    audio_file = models.FileField(
        upload_to='practices/audio/', blank=True,
        help_text='Guided audio hosted on R2.')
    audio_url = models.URLField(
        blank=True, help_text='External audio URL (used when no file).')
    order = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['order', 'id']

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = slugify(self.title)
        super().save(*args, **kwargs)

    @property
    def is_free(self):
        """A free intro practice: open to everyone, guests included.

        Derived from the audience rather than stored, so the "Free" badge
        in the app can never disagree with who may actually open it.
        """
        return self.audience == self.Audience.PUBLIC

    @property
    def length_band(self):
        """short / medium / long (D-162)."""
        for band, (low, high) in LENGTH_BANDS.items():
            if self.minutes >= low and (high is None or self.minutes <= high):
                return band
        return 'short'

    def clean(self):
        super().clean()
        unknown = [code for code in (self.languages or [])
                   if code not in PRACTICE_LANGUAGES]
        if not isinstance(self.languages, list) or unknown:
            raise ValidationError(
                {'languages': f'Use the codes {", ".join(PRACTICE_LANGUAGES)}.'})

    @property
    def resolved_audio_url(self):
        if self.audio_file:
            return self.audio_file.url
        return self.audio_url

    def __str__(self):
        return self.title


class PracticeLog(models.Model):
    """One completed practice session on a given day (D-163).

    A guided session or a timer sitting is logged by the app when it ends;
    anything done away from the phone is logged by hand. Timer and
    hand-logged sessions may have no practice. The mood and note are the
    member's own: they are never shown to anyone else, and the member can
    clear the note or delete the whole entry.
    """

    class Kind(models.TextChoices):
        GUIDED = 'guided', 'Guided session'
        TIMER = 'timer', 'Timer'
        LOGGED = 'logged', 'Logged by hand'

    class Mood(models.TextChoices):
        RESTLESS = 'restless', 'Restless'
        TIRED = 'tired', 'Tired'
        STEADY = 'steady', 'Steady'
        CALM = 'calm', 'Calm'
        CLEAR = 'clear', 'Clear'

    contact = models.ForeignKey(
        'members.Contact', on_delete=models.CASCADE,
        related_name='practice_logs')
    practice = models.ForeignKey(
        Practice, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='logs')
    # Logs made before kinds existed were the "Mark as done" button, so
    # they are hand-logged.
    kind = models.CharField(
        max_length=8, choices=Kind.choices, default=Kind.LOGGED)
    date = models.DateField()
    started_at = models.DateTimeField(null=True, blank=True)
    minutes = models.PositiveSmallIntegerField(default=0)
    mood = models.CharField(max_length=10, choices=Mood.choices, blank=True)
    note = models.TextField(blank=True, max_length=1000)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-date', '-created_at']
        indexes = [models.Index(fields=['contact', 'date'])]

    def __str__(self):
        return f'{self.contact_id} on {self.date}'


class PracticePreference(models.Model):
    """A member's practice settings, kept on the server so they follow
    the member to a new phone (D-164). Reminders are not here: they stay
    on the device (D-171)."""

    contact = models.OneToOneField(
        'members.Contact', on_delete=models.CASCADE,
        related_name='practice_preference')
    weekly_goal = models.PositiveSmallIntegerField(
        default=WEEKLY_GOAL,
        validators=[MinValueValidator(WEEKLY_GOAL_RANGE[0]),
                    MaxValueValidator(WEEKLY_GOAL_RANGE[1])],
        help_text='Days a week the member aims to practise (1–7).')
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f'{self.contact_id}: {self.weekly_goal} days a week'


def weekly_goal_for(contact):
    """The member's weekly goal, or the default when never set."""
    pref = PracticePreference.objects.filter(contact=contact).first()
    return pref.weekly_goal if pref else WEEKLY_GOAL
