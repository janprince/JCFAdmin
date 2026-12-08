from django import forms

from centres.models import Centre
from members.models import Contact

from .models import Consultation

_DT = {'class': 'form-control', 'type': 'datetime-local'}


class ConsultationForm(forms.ModelForm):
    """A booking the office makes itself (by phone or at the desk)."""

    contact = forms.ModelChoiceField(
        queryset=Contact.objects.all(),
        widget=forms.Select(attrs={'class': 'form-select'}),
        label='Contact',
    )
    starts_at = forms.DateTimeField(
        required=False, label='Time (optional)',
        widget=forms.DateTimeInput(attrs=_DT, format='%Y-%m-%dT%H:%M'),
        input_formats=['%Y-%m-%dT%H:%M'])

    class Meta:
        model = Consultation
        fields = ['contact', 'mode', 'centre', 'scheduled_date', 'starts_at',
                  'meeting_url', 'location_note']
        widgets = {
            'mode': forms.Select(attrs={'class': 'form-select'}),
            'centre': forms.Select(attrs={'class': 'form-select'}),
            'scheduled_date': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
            'meeting_url': forms.URLInput(attrs={'class': 'form-control'}),
            'location_note': forms.TextInput(attrs={'class': 'form-control'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['centre'].queryset = Centre.objects.filter(is_active=True)
        self.fields['centre'].required = False

    def clean(self):
        data = super().clean()
        start = data.get('starts_at')
        if start:
            data['scheduled_date'] = start.date()
        return data


class ConfirmForm(forms.Form):
    meeting_url = forms.URLField(required=False, widget=forms.URLInput(attrs={'class': 'form-control'}))
    location_note = forms.CharField(
        required=False, max_length=255, widget=forms.TextInput(attrs={'class': 'form-control'}))


class ProposeForm(forms.Form):
    starts_at = forms.DateTimeField(
        label='New time', widget=forms.DateTimeInput(attrs=_DT), input_formats=['%Y-%m-%dT%H:%M'])
    note = forms.CharField(
        required=False, max_length=300, label='Note to the member',
        widget=forms.TextInput(attrs={'class': 'form-control'}))
    answer_by = forms.DateTimeField(
        required=False, label='Answer by (optional)',
        widget=forms.DateTimeInput(attrs=_DT), input_formats=['%Y-%m-%dT%H:%M'])


class CancelForm(forms.Form):
    note = forms.CharField(
        required=False, max_length=300, label='Note to the member',
        widget=forms.TextInput(attrs={'class': 'form-control'}))


class StaffDetailsForm(forms.ModelForm):
    class Meta:
        model = Consultation
        fields = ['meeting_url', 'location_note', 'staff_notes']
        widgets = {
            'meeting_url': forms.URLInput(attrs={'class': 'form-control'}),
            'location_note': forms.TextInput(attrs={'class': 'form-control'}),
            'staff_notes': forms.Textarea(attrs={'class': 'form-control', 'rows': 4}),
        }
