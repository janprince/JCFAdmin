import json

from django import forms

from .models import AGE_GROUPS, AccommodationTier, CostLineItem, Program, ProgramSession


class ProgramForm(forms.ModelForm):
    """Author a program. `form_schema` is edited as JSON in a textarea."""

    form_schema_text = forms.CharField(
        required=False,
        label='Registration form fields (JSON)',
        help_text=(
            'A list of extra fields the app shows at registration, e.g. '
            '[{"name": "emergency_contact", "label": "Emergency contact", '
            '"type": "text", "required": true}]. Types: text, textarea, number, email, phone, '
            'yes_no, choice (add "options": ["A", "B"]). Add "per_person": true to ask every '
            'participant, and "prefill": "phone" (or email, full_name, residence, country, '
            'profession, gender) to start from the member\'s record.'
        ),
        widget=forms.Textarea(attrs={'class': 'form-control font-monospace', 'rows': 5}),
    )

    class Meta:
        model = Program
        fields = [
            'title', 'year', 'program_type', 'summary', 'description', 'audience',
            'centre', 'is_online', 'online_link', 'is_featured',
            'starts_on', 'ends_on',
            'venue', 'venue_address', 'location', 'latitude', 'longitude',
            'image', 'registration_opens_at',
            'registration_closes_at', 'capacity', 'max_people_per_registration',
            'free_cancellation_until', 'requires_payment',
            'currency', 'is_published', 'guidelines_text', 'cancellation_policy_text',
            'before_you_go',
        ]
        labels = {'venue': 'Venue name', 'program_type': 'Type'}
        widgets = {
            'title': forms.TextInput(attrs={'class': 'form-control'}),
            'year': forms.NumberInput(attrs={'class': 'form-control'}),
            'description': forms.Textarea(attrs={'class': 'form-control', 'rows': 4}),
            'program_type': forms.Select(attrs={'class': 'form-select'}),
            'summary': forms.TextInput(attrs={'class': 'form-control', 'maxlength': 300}),
            'centre': forms.Select(attrs={'class': 'form-select'}),
            'is_online': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'online_link': forms.URLInput(attrs={'class': 'form-control', 'placeholder': 'https://'}),
            'is_featured': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'audience': forms.Select(attrs={'class': 'form-select'}),
            'starts_on': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
            'ends_on': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
            'venue': forms.TextInput(attrs={'class': 'form-control'}),
            'location': forms.TextInput(attrs={'class': 'form-control'}),
            'venue_address': forms.TextInput(attrs={'class': 'form-control'}),
            'latitude': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.000001'}),
            'longitude': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.000001'}),
            'max_people_per_registration': forms.NumberInput(attrs={'class': 'form-control', 'min': 1}),
            'free_cancellation_until': forms.DateTimeInput(
                attrs={'class': 'form-control', 'type': 'datetime-local'}),
            'image': forms.ClearableFileInput(attrs={'class': 'form-control'}),
            'registration_opens_at': forms.DateTimeInput(
                attrs={'class': 'form-control', 'type': 'datetime-local'}),
            'registration_closes_at': forms.DateTimeInput(
                attrs={'class': 'form-control', 'type': 'datetime-local'}),
            'capacity': forms.NumberInput(attrs={'class': 'form-control', 'min': 1}),
            'requires_payment': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'currency': forms.TextInput(attrs={'class': 'form-control'}),
            'is_published': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'guidelines_text': forms.Textarea(attrs={'class': 'form-control', 'rows': 4}),
            'cancellation_policy_text': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
            'before_you_go': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
        }

    whats_included_text = forms.CharField(
        required=False,
        label="What's included",
        help_text='One item per line, e.g. "Meals" or "Materials". Shown on the programme page.',
        widget=forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['centre'].required = False
        self.fields['centre'].empty_label = 'Foundation-wide (no centre)'
        self.fields['centre'].queryset = self.fields['centre'].queryset.filter(is_active=True)
        if self.instance.pk and not self.is_bound:
            self.fields['form_schema_text'].initial = json.dumps(
                self.instance.form_schema, indent=2) if self.instance.form_schema else ''
            self.fields['whats_included_text'].initial = '\n'.join(self.instance.whats_included or [])

    def clean_whats_included_text(self):
        raw = self.cleaned_data.get('whats_included_text') or ''
        return [line.strip()[:120] for line in raw.splitlines() if line.strip()][:20]

    def clean_form_schema_text(self):
        raw = (self.cleaned_data.get('form_schema_text') or '').strip()
        if not raw:
            return []
        try:
            schema = json.loads(raw)
        except json.JSONDecodeError as e:
            raise forms.ValidationError(f'Invalid JSON: {e.msg} (line {e.lineno}).')
        if not isinstance(schema, list):
            raise forms.ValidationError('The schema must be a JSON list of fields.')
        from .form_schema import PREFILL_FIELDS, TYPES

        for i, field in enumerate(schema, 1):
            if not isinstance(field, dict) or 'name' not in field or 'label' not in field:
                raise forms.ValidationError(
                    f'Field {i} must be an object with at least "name" and "label".')
            kind = field.get('type', 'text')
            if kind not in TYPES:
                raise forms.ValidationError(f'Field {i}: type must be one of {", ".join(TYPES)}.')
            if kind == 'choice' and not (isinstance(field.get('options'), list) and field['options']):
                raise forms.ValidationError(f'Field {i}: a choice field needs "options": ["…", "…"].')
            if field.get('prefill') and field['prefill'] not in PREFILL_FIELDS:
                raise forms.ValidationError(
                    f'Field {i}: prefill must be one of {", ".join(PREFILL_FIELDS)}.')
        return schema

    def clean(self):
        cleaned = super().clean()
        lat, lng = cleaned.get('latitude'), cleaned.get('longitude')
        if (lat is None) != (lng is None):
            raise forms.ValidationError('Give both latitude and longitude, or neither.')
        if cleaned.get('online_link') and not cleaned.get('is_online'):
            self.add_error('online_link', 'Tick "Held online" to use a joining link.')
        return cleaned

    def save(self, commit=True):
        self.instance.form_schema = self.cleaned_data.get('form_schema_text') or []
        self.instance.whats_included = self.cleaned_data.get('whats_included_text') or []
        return super().save(commit)


class TierForm(forms.ModelForm):
    class Meta:
        model = AccommodationTier
        fields = ['name', 'description', 'photo', 'price_per_person', 'total_rooms', 'beds_per_room',
                  'is_active', 'order']
        widgets = {
            'name': forms.TextInput(attrs={'class': 'form-control'}),
            'photo': forms.ClearableFileInput(attrs={'class': 'form-control'}),
            'description': forms.TextInput(attrs={'class': 'form-control'}),
            'price_per_person': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'total_rooms': forms.NumberInput(attrs={'class': 'form-control', 'min': 0}),
            'beds_per_room': forms.NumberInput(
                attrs={'class': 'form-control', 'min': 1, 'placeholder': 'Beds/room'}),
            'is_active': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'order': forms.NumberInput(attrs={'class': 'form-control', 'min': 0}),
        }


class CostItemForm(forms.ModelForm):
    age_groups = forms.MultipleChoiceField(
        required=False, choices=[(g, g.capitalize()) for g in AGE_GROUPS],
        widget=forms.CheckboxSelectMultiple(attrs={'class': 'form-check-input'}),
        help_text='Who pays this line. None ticked = everyone (D-13).')

    class Meta:
        model = CostLineItem
        fields = ['label', 'amount', 'unit', 'is_optional', 'description', 'age_groups', 'is_active', 'order']
        widgets = {
            'is_optional': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'description': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Description (optional)'}),
            'label': forms.TextInput(attrs={'class': 'form-control'}),
            'amount': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'unit': forms.Select(attrs={'class': 'form-select'}),
            'is_active': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'order': forms.NumberInput(attrs={'class': 'form-control', 'min': 0}),
        }


class SessionForm(forms.ModelForm):
    class Meta:
        model = ProgramSession
        fields = ['date', 'start_time', 'end_time', 'title', 'leader', 'location', 'order']
        widgets = {
            'date': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
            'start_time': forms.TimeInput(attrs={'class': 'form-control', 'type': 'time'}),
            'end_time': forms.TimeInput(attrs={'class': 'form-control', 'type': 'time'}),
            'title': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Title'}),
            'leader': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Led by'}),
            'location': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Where'}),
            'order': forms.NumberInput(attrs={'class': 'form-control', 'min': 0}),
        }
