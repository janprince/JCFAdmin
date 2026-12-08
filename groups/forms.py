from django import forms

from .models import Group


class GroupForm(forms.ModelForm):
    class Meta:
        model = Group
        fields = [
            'name', 'description', 'kind', 'image', 'centre', 'is_online', 'location',
            'meeting_weekday', 'meeting_start', 'meeting_end', 'meeting_note',
            'capacity', 'leader_name', 'leaders', 'whatsapp_link', 'is_active',
        ]
        widgets = {
            'name': forms.TextInput(attrs={'class': 'form-control'}),
            'description': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
            'kind': forms.Select(attrs={'class': 'form-select'}),
            'image': forms.ClearableFileInput(attrs={'class': 'form-control'}),
            'centre': forms.Select(attrs={'class': 'form-select'}),
            'is_online': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'location': forms.TextInput(attrs={'class': 'form-control'}),
            'meeting_weekday': forms.Select(attrs={'class': 'form-select'}),
            'meeting_start': forms.TimeInput(attrs={'class': 'form-control', 'type': 'time'}),
            'meeting_end': forms.TimeInput(attrs={'class': 'form-control', 'type': 'time'}),
            'meeting_note': forms.TextInput(attrs={'class': 'form-control'}),
            'capacity': forms.NumberInput(attrs={'class': 'form-control', 'min': 1}),
            'leader_name': forms.TextInput(attrs={'class': 'form-control'}),
            'leaders': forms.SelectMultiple(attrs={'class': 'form-select', 'size': 5}),
            'whatsapp_link': forms.URLInput(attrs={'class': 'form-control', 'placeholder': 'https://chat.whatsapp.com/...'}),
            'is_active': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
        }

    def clean_whatsapp_link(self):
        from urllib.parse import urlparse
        link = self.cleaned_data.get('whatsapp_link', '').strip()
        if link:
            host = (urlparse(link).hostname or '').lower()
            if urlparse(link).scheme != 'https' or host not in ('chat.whatsapp.com', 'wa.me'):
                raise forms.ValidationError('Use an https://chat.whatsapp.com/ or https://wa.me/ link.')
        return link


class GroupNoteForm(forms.Form):
    body = forms.CharField(
        max_length=1000,
        widget=forms.Textarea(attrs={'class': 'form-control', 'rows': 3,
                                     'placeholder': 'A short note to the members'}))
    author_name = forms.CharField(
        max_length=120, required=False,
        widget=forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Signed as (optional)'}))
