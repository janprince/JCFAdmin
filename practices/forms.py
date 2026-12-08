import re

from django import forms
from django.core.exceptions import ValidationError

from teachings.models import TeachingModule

from .models import PRACTICE_LANGUAGES, Practice, validate_steps

LANGUAGE_LABELS = {'english': 'English', 'twi': 'Twi'}

_TIME = re.compile(r'^(\d{1,3}):([0-5]\d)$')


def steps_to_text(steps):
    """One step per line: ``m:ss | Title | detail`` (time and detail are
    optional), the way staff type them."""
    lines = []
    for step in steps or []:
        start = step.get('start_seconds')
        time = f'{start // 60}:{start % 60:02d}' if start is not None else ''
        parts = [time, step.get('title', '')]
        if step.get('detail'):
            parts.append(step['detail'])
        lines.append(' | '.join(parts))
    return '\n'.join(lines)


def text_to_steps(text):
    """The reverse of [steps_to_text]. Raises ValidationError with the line
    number on a malformed line."""
    steps = []
    for number, raw in enumerate((text or '').splitlines(), 1):
        line = raw.strip()
        if not line:
            continue
        parts = [part.strip() for part in line.split('|')]
        if len(parts) == 1:
            parts = ['', parts[0]]
        if len(parts) > 3:
            raise ValidationError(
                f'Line {number}: use "m:ss | Title | detail".')
        time, title = parts[0], parts[1]
        step = {'title': title}
        if len(parts) == 3 and parts[2]:
            step['detail'] = parts[2]
        if time:
            match = _TIME.match(time)
            if not match:
                raise ValidationError(
                    f'Line {number}: the start time must look like 3:00.')
            step['start_seconds'] = int(match[1]) * 60 + int(match[2])
        steps.append(step)
    validate_steps(steps)
    return steps


class LevelChoiceField(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        return f'{obj.series.title} — {obj.title}'


class PracticeForm(forms.ModelForm):
    languages = forms.MultipleChoiceField(
        required=False,
        choices=[(code, LANGUAGE_LABELS[code]) for code in PRACTICE_LANGUAGES],
        widget=forms.CheckboxSelectMultiple(attrs={'class': 'form-check-input'}),
    )
    level = LevelChoiceField(
        required=False,
        queryset=TeachingModule.objects.select_related('series')
        .order_by('series__title', 'order', 'id'),
        widget=forms.Select(attrs={'class': 'form-select'}),
        help_text='Optional. Shows "Level n" in the app; a students-only '
                  'practice opens when the student reaches this level.',
    )
    steps_text = forms.CharField(
        required=False,
        label='How it unfolds',
        widget=forms.Textarea(attrs={
            'class': 'form-control', 'rows': 4,
            'placeholder': '0:00 | Settle | posture and arrival\n'
                           '3:00 | Even breath | guided counting',
        }),
        help_text='One step per line: start time in the audio | title | '
                  'detail. The time and detail are optional.',
    )

    class Meta:
        model = Practice
        fields = ['title', 'description', 'category', 'minutes', 'audience',
                  'guide', 'languages', 'level',
                  'image', 'audio_file', 'audio_url', 'order', 'is_active']
        widgets = {
            'title': forms.TextInput(attrs={'class': 'form-control'}),
            'description': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
            'category': forms.Select(attrs={'class': 'form-select'}),
            'minutes': forms.NumberInput(attrs={'class': 'form-control', 'min': 1}),
            'audience': forms.Select(attrs={'class': 'form-select'}),
            'guide': forms.TextInput(attrs={'class': 'form-control'}),
            'image': forms.ClearableFileInput(attrs={'class': 'form-control'}),
            'audio_file': forms.ClearableFileInput(attrs={'class': 'form-control'}),
            'audio_url': forms.URLInput(attrs={'class': 'form-control'}),
            'order': forms.NumberInput(attrs={'class': 'form-control', 'min': 0}),
            'is_active': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance and self.instance.pk:
            self.initial.setdefault(
                'steps_text', steps_to_text(self.instance.steps))
            self.initial.setdefault('languages', self.instance.languages)

    def clean_steps_text(self):
        return text_to_steps(self.cleaned_data.get('steps_text'))

    def clean_languages(self):
        return list(self.cleaned_data.get('languages') or [])

    def save(self, commit=True):
        self.instance.steps = self.cleaned_data.get('steps_text') or []
        return super().save(commit=commit)
