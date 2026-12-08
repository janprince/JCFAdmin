from datetime import datetime, time

from django import forms
from django.utils import timezone

from .models import Activity


class ActivityForm(forms.ModelForm):
    class Meta:
        model = Activity
        fields = ['title', 'description', 'kind', 'category', 'centre',
                  'program', 'starts_at', 'duration_minutes', 'all_day',
                  'repeats_weekly', 'repeat_until', 'activity_format',
                  'venue', 'online_platform', 'online_url', 'session_type',
                  'questions_enabled', 'meeting_id', 'meeting_passcode',
                  'recording_url', 'recording_duration_seconds', 'audience',
                  'is_active']
        widgets = {
            'title': forms.TextInput(attrs={'class': 'form-control'}),
            'description': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
            'kind': forms.Select(attrs={'class': 'form-select'}),
            'category': forms.Select(attrs={'class': 'form-select'}),
            'centre': forms.Select(attrs={'class': 'form-select'}),
            'program': forms.Select(attrs={'class': 'form-select'}),
            'starts_at': forms.DateTimeInput(
                attrs={'class': 'form-control', 'type': 'datetime-local'},
                format='%Y-%m-%dT%H:%M'),
            'duration_minutes': forms.NumberInput(attrs={'class': 'form-control', 'min': 5}),
            'all_day': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'repeats_weekly': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'repeat_until': forms.DateInput(
                attrs={'class': 'form-control', 'type': 'date'},
                format='%Y-%m-%d'),
            'activity_format': forms.Select(attrs={'class': 'form-select'}),
            'venue': forms.TextInput(attrs={'class': 'form-control',
                                            'placeholder': 'Blank = Online'}),
            'online_platform': forms.TextInput(attrs={'class': 'form-control',
                                                      'placeholder': 'Zoom, JCF Live …'}),
            'online_url': forms.URLInput(attrs={'class': 'form-control'}),
            'session_type': forms.Select(attrs={'class': 'form-select'}),
            'questions_enabled': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'meeting_id': forms.TextInput(attrs={'class': 'form-control'}),
            'meeting_passcode': forms.TextInput(attrs={'class': 'form-control'}),
            'recording_url': forms.URLInput(attrs={'class': 'form-control'}),
            'recording_duration_seconds': forms.NumberInput(attrs={'class': 'form-control', 'min': 0}),
            'audience': forms.Select(attrs={'class': 'form-select'}),
            'is_active': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Special days have their own page; blank = worked out on save.
        self.fields['category'].choices = [
            ('', 'Automatic (from programme / format)'),
            *[(v, l) for v, l in Activity.Category.choices
              if v != Activity.Category.SPECIAL_DAY],
        ]
        self.fields['centre'].empty_label = 'Foundation-wide (no centre)'
        self.fields['program'].empty_label = 'Not part of a programme'

    def clean(self):
        data = super().clean()
        until = data.get('repeat_until')
        starts = data.get('starts_at')
        if until and not data.get('repeats_weekly'):
            self.add_error('repeat_until', 'Only a weekly event has an end date.')
        if until and starts and until < timezone.localtime(starts).date():
            self.add_error('repeat_until', 'The last date is before the first.')
        return data


class SpecialDayForm(forms.ModelForm):
    """An observance or special day (design 8.7, D-203, D-235): an all-day,
    public Activity in the special_day category."""

    date = forms.DateField(
        widget=forms.DateInput(attrs={'class': 'form-control', 'type': 'date'},
                               format='%Y-%m-%d'))

    class Meta:
        model = Activity
        fields = ['title', 'description', 'image', 'repeats_yearly',
                  'repeat_until', 'online_url', 'is_active']
        widgets = {
            'title': forms.TextInput(attrs={'class': 'form-control'}),
            'description': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
            'image': forms.ClearableFileInput(attrs={'class': 'form-control'}),
            'repeats_yearly': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'repeat_until': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'},
                                            format='%Y-%m-%d'),
            'online_url': forms.URLInput(attrs={'class': 'form-control'}),
            'is_active': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
        }
        labels = {'repeats_yearly': 'Every year on this date',
                  'online_url': 'Link (optional, e.g. a shared sitting online)'}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            self.fields['date'].initial = timezone.localtime(
                self.instance.starts_at).date()

    def save(self, commit=True):
        day = self.instance
        day.starts_at = timezone.make_aware(
            datetime.combine(self.cleaned_data['date'], time.min),
            timezone.get_current_timezone())
        day.duration_minutes = 24 * 60
        day.category = Activity.Category.SPECIAL_DAY
        day.kind = Activity.Kind.GATHERING
        day.activity_type = Activity.ActivityType.OTHER
        day.activity_format = (Activity.Format.ONLINE if day.online_url
                               else Activity.Format.IN_PERSON)
        day.repeats_weekly = False
        # save() also forces public + all day for this category.
        return super().save(commit)
