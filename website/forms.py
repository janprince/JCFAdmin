from django import forms
from .models import (
    GalleryItem, VolunteerOpportunity, VolunteerShift, Testimonial, TeamMember, ImpactStat,
)


class GalleryItemForm(forms.ModelForm):
    class Meta:
        model = GalleryItem
        fields = ['title', 'description', 'image', 'thumbnail', 'video_url',
                  'type', 'category', 'date', 'is_published']
        widgets = {
            'title': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Title'}),
            'description': forms.Textarea(attrs={'class': 'form-control', 'rows': 3, 'placeholder': 'Description'}),
            'image': forms.ClearableFileInput(attrs={'class': 'form-control'}),
            'thumbnail': forms.ClearableFileInput(attrs={'class': 'form-control'}),
            'video_url': forms.URLInput(attrs={'class': 'form-control', 'placeholder': 'https://youtube.com/...'}),
            'type': forms.Select(attrs={'class': 'form-select'}),
            'category': forms.Select(attrs={'class': 'form-select'}),
            'date': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
            'is_published': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
        }


class VolunteerOpportunityForm(forms.ModelForm):
    skills_text = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={
            'class': 'form-control', 'rows': 2,
            'placeholder': 'One skill per line',
        }),
        help_text='Enter one skill per line.',
    )

    class Meta:
        model = VolunteerOpportunity
        fields = ['title', 'description', 'location', 'commitment', 'is_active',
                  # App (design 16).
                  'category', 'centre', 'image', 'show_in_app', 'needs_approval', 'min_age',
                  'coordinator_name', 'coordinator_role', 'coordinator_phone']
        widgets = {
            'category': forms.Select(attrs={'class': 'form-select'}),
            'centre': forms.Select(attrs={'class': 'form-select'}),
            'image': forms.ClearableFileInput(attrs={'class': 'form-control'}),
            'show_in_app': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'needs_approval': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'min_age': forms.NumberInput(attrs={'class': 'form-control', 'min': 0}),
            'coordinator_name': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'e.g. Sister Esi Boateng'}),
            'coordinator_role': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'e.g. Farm coordinator'}),
            'coordinator_phone': forms.TextInput(attrs={'class': 'form-control', 'placeholder': '+233…'}),
            'title': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Opportunity Title'}),
            'description': forms.Textarea(attrs={'class': 'form-control', 'rows': 3, 'placeholder': 'Description'}),
            'location': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Location'}),
            'commitment': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'e.g. 2 hours per week'}),
            'is_active': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
        }

    bring_text = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={'class': 'form-control', 'rows': 2,
                                     'placeholder': 'One item per line, e.g. Hat'}),
        help_text='What to bring, shown on the volunteer\'s shift (16.7).',
    )

    APP_FIELDS = ('category', 'show_in_app', 'needs_approval')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # The website's quick-add form doesn't show the app fields.
        for name in self.APP_FIELDS:
            self.fields[name].required = False
        if self.instance and self.instance.pk and self.instance.skills:
            self.fields['skills_text'].initial = '\n'.join(self.instance.skills)
        if self.instance and self.instance.pk and self.instance.bring:
            self.fields['bring_text'].initial = '\n'.join(self.instance.bring)

    def clean_category(self):
        return self.cleaned_data.get('category') or VolunteerOpportunity.Category.CENTRE

    def save(self, commit=True):
        instance = super().save(commit=False)
        raw = self.cleaned_data.get('skills_text', '')
        instance.skills = [s.strip() for s in raw.splitlines() if s.strip()]
        if 'bring_text' in self.data:
            raw = self.cleaned_data.get('bring_text', '')
            instance.bring = [s.strip()[:40] for s in raw.splitlines() if s.strip()][:12]
        if commit:
            instance.save()
        return instance


class TestimonialForm(forms.ModelForm):
    class Meta:
        model = Testimonial
        fields = ['name', 'role', 'avatar', 'quote', 'is_published', 'order']
        widgets = {
            'name': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Full Name'}),
            'role': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'e.g. Community Member'}),
            'avatar': forms.ClearableFileInput(attrs={'class': 'form-control'}),
            'quote': forms.Textarea(attrs={'class': 'form-control', 'rows': 3, 'placeholder': 'Testimonial quote'}),
            'is_published': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'order': forms.NumberInput(attrs={'class': 'form-control', 'placeholder': '0'}),
        }


class TeamMemberForm(forms.ModelForm):
    class Meta:
        model = TeamMember
        fields = ['name', 'role', 'bio', 'image', 'order', 'is_active']
        widgets = {
            'name': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Full Name'}),
            'role': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Role / Title'}),
            'bio': forms.Textarea(attrs={'class': 'form-control', 'rows': 3, 'placeholder': 'Short biography'}),
            'image': forms.ClearableFileInput(attrs={'class': 'form-control'}),
            'order': forms.NumberInput(attrs={'class': 'form-control', 'placeholder': '0'}),
            'is_active': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
        }


class ImpactStatForm(forms.ModelForm):
    class Meta:
        model = ImpactStat
        fields = ['label', 'value', 'prefix', 'suffix', 'order']
        widgets = {
            'label': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'e.g. Lives Transformed'}),
            'value': forms.NumberInput(attrs={'class': 'form-control', 'placeholder': '0'}),
            'prefix': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'e.g. $'}),
            'suffix': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'e.g. +'}),
            'order': forms.NumberInput(attrs={'class': 'form-control', 'placeholder': '0'}),
        }


class VolunteerShiftForm(forms.ModelForm):
    class Meta:
        model = VolunteerShift
        fields = ['starts_at', 'ends_at', 'capacity', 'note', 'meeting_point', 'transport_note']
        widgets = {
            'starts_at': forms.DateTimeInput(attrs={'class': 'form-control', 'type': 'datetime-local'}),
            'ends_at': forms.DateTimeInput(attrs={'class': 'form-control', 'type': 'datetime-local'}),
            'capacity': forms.NumberInput(attrs={'class': 'form-control', 'min': 1}),
            'note': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'This time: …'}),
            'meeting_point': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Where to meet'}),
            'transport_note': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Bus leaves … at …'}),
        }

    def clean(self):
        data = super().clean()
        if data.get('starts_at') and data.get('ends_at') and data['ends_at'] <= data['starts_at']:
            raise forms.ValidationError('The shift must end after it starts.')
        return data
