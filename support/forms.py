from django import forms

from .models import FaqEntry, ProblemReport, SupportSettings


class FaqEntryForm(forms.ModelForm):
    class Meta:
        model = FaqEntry
        fields = ['language', 'category', 'question', 'answer', 'order', 'is_published']
        widgets = {
            'language': forms.TextInput(attrs={'class': 'form-control', 'maxlength': 8}),
            'category': forms.Select(attrs={'class': 'form-select'}),
            'question': forms.TextInput(attrs={'class': 'form-control'}),
            'answer': forms.Textarea(attrs={'class': 'form-control', 'rows': 6}),
            'order': forms.NumberInput(attrs={'class': 'form-control'}),
            'is_published': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
        }

    def clean_language(self):
        value = (self.cleaned_data.get('language') or '').strip().lower()[:2]
        if len(value) != 2 or not value.isalpha():
            raise forms.ValidationError('Use a two-letter language code, e.g. en or fr.')
        return value


class SupportSettingsForm(forms.ModelForm):
    social_text = forms.CharField(
        label='Social links', required=False,
        widget=forms.Textarea(attrs={'class': 'form-control', 'rows': 4}),
        help_text='One per line: Name | https://link')

    class Meta:
        model = SupportSettings
        fields = ['whatsapp', 'email', 'phone', 'office_days', 'office_opens',
                  'office_closes', 'website', 'story_url']
        widgets = {
            'whatsapp': forms.TextInput(attrs={'class': 'form-control'}),
            'email': forms.EmailInput(attrs={'class': 'form-control'}),
            'phone': forms.TextInput(attrs={'class': 'form-control'}),
            'office_days': forms.TextInput(attrs={'class': 'form-control'}),
            'office_opens': forms.TimeInput(attrs={'class': 'form-control', 'type': 'time'}, format='%H:%M'),
            'office_closes': forms.TimeInput(attrs={'class': 'form-control', 'type': 'time'}, format='%H:%M'),
            'website': forms.URLInput(attrs={'class': 'form-control'}),
            'story_url': forms.URLInput(attrs={'class': 'form-control'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance and not self.is_bound:
            self.fields['social_text'].initial = '\n'.join(
                f"{s['name']} | {s['url']}" for s in self.instance.social_links())

    def clean_office_days(self):
        raw = self.cleaned_data.get('office_days') or ''
        days = []
        for part in raw.split(','):
            part = part.strip()
            if not part:
                continue
            if not part.isdigit() or not 1 <= int(part) <= 7:
                raise forms.ValidationError('Use weekday numbers 1 (Monday) to 7 (Sunday), e.g. 1,2,3,4,5.')
            days.append(int(part))
        return ','.join(str(d) for d in sorted(set(days)))

    def clean(self):
        cleaned = super().clean()
        opens, closes = cleaned.get('office_opens'), cleaned.get('office_closes')
        if opens and closes and closes <= opens:
            self.add_error('office_closes', 'Closing time must be after opening time.')
        return cleaned

    def clean_social_text(self):
        links = []
        validate = forms.URLField()
        for line in (self.cleaned_data.get('social_text') or '').splitlines():
            if not line.strip():
                continue
            name, sep, url = line.partition('|')
            if not sep or not name.strip() or not url.strip():
                raise forms.ValidationError('Each line needs a name and a link: Name | https://link')
            links.append({'name': name.strip()[:40], 'url': validate.clean(url.strip())})
        return links

    def save(self, commit=True):
        self.instance.social = self.cleaned_data.get('social_text', [])
        return super().save(commit=commit)


class ProblemReplyForm(forms.Form):
    reply = forms.CharField(
        required=False, max_length=2000,
        widget=forms.Textarea(attrs={'class': 'form-control', 'rows': 4}))
    status = forms.ChoiceField(
        choices=ProblemReport.Status.choices, widget=forms.Select(attrs={'class': 'form-select'}))
