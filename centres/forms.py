from django import forms
from .models import Centre


class CentreForm(forms.ModelForm):
    class Meta:
        model = Centre
        fields = [
            'name', 'location', 'address', 'country', 'image',
            'description', 'leader_name', 'leader_title', 'leader_avatar',
            'contact_email', 'contact_phone', 'whatsapp_link', 'telegram_link',
            'latitude', 'longitude', 'is_active',
            # Design 14: finder facts and visit planning (D-45, D-46).
            'kind', 'area', 'wheelchair_access', 'childrens_programme',
            'directions_note', 'first_visit_note', 'timezone_name',
            'office_days', 'office_opens', 'office_closes',
        ]
        widgets = {
            'name': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Centre Name'}),
            'location': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'City, e.g. Accra'}),
            'address': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Full Address'}),
            'country': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Country'}),
            'image': forms.ClearableFileInput(attrs={'class': 'form-control'}),
            'description': forms.Textarea(attrs={'class': 'form-control', 'rows': 4, 'placeholder': 'Description'}),
            'leader_name': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Leader Name'}),
            'leader_title': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'e.g. Centre Director'}),
            'leader_avatar': forms.ClearableFileInput(attrs={'class': 'form-control'}),
            'contact_email': forms.EmailInput(attrs={'class': 'form-control', 'placeholder': 'contact@example.com'}),
            'contact_phone': forms.TextInput(attrs={'class': 'form-control', 'placeholder': '+233...'}),
            'whatsapp_link': forms.URLInput(attrs={'class': 'form-control', 'placeholder': 'https://chat.whatsapp.com/...'}),
            'telegram_link': forms.URLInput(attrs={'class': 'form-control', 'placeholder': 'https://t.me/...'}),
            'latitude': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.000001', 'placeholder': 'e.g. 5.614818'}),
            'longitude': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.000001', 'placeholder': 'e.g. -0.205874'}),
            'is_active': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'kind': forms.Select(attrs={'class': 'form-select'}),
            'area': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'e.g. East Legon'}),
            'wheelchair_access': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'childrens_programme': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'directions_note': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Ask for "the meditation centre" near…'}),
            'first_visit_note': forms.Textarea(attrs={'class': 'form-control', 'rows': 3, 'placeholder': 'Arrive 15 minutes early and someone will show you around.'}),
            'timezone_name': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Africa/Accra'}),
            'office_days': forms.TextInput(attrs={'class': 'form-control', 'placeholder': '2,3,4,5,6 (Mon=1 … Sun=7)'}),
            'office_opens': forms.TimeInput(attrs={'class': 'form-control', 'type': 'time'}, format='%H:%M'),
            'office_closes': forms.TimeInput(attrs={'class': 'form-control', 'type': 'time'}, format='%H:%M'),
        }

    def clean_office_days(self):
        raw = self.cleaned_data.get('office_days', '') or ''
        days = []
        for part in raw.split(','):
            part = part.strip()
            if not part:
                continue
            if not part.isdigit() or not 1 <= int(part) <= 7:
                raise forms.ValidationError('Use weekday numbers 1 (Monday) to 7 (Sunday), separated by commas.')
            days.append(int(part))
        return ','.join(str(d) for d in sorted(set(days)))

    def clean_timezone_name(self):
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
        value = (self.cleaned_data.get('timezone_name') or 'Africa/Accra').strip()
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError):
            raise forms.ValidationError('Unknown time zone, e.g. Africa/Accra or Europe/London.')
        return value

    def clean(self):
        cleaned = super().clean()
        opens, closes = cleaned.get('office_opens'), cleaned.get('office_closes')
        if opens and closes and opens >= closes:
            self.add_error('office_closes', 'Closing time must be after opening time.')
        return cleaned
