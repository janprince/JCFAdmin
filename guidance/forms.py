from django import forms

from teachings.models import Teaching

from .models import BODY_MAX_LENGTH


class ReplyForm(forms.Form):
    body = forms.CharField(
        max_length=BODY_MAX_LENGTH, label='Reply',
        widget=forms.Textarea(attrs={'class': 'form-control', 'rows': 8}))
    suggested_teaching = forms.ModelChoiceField(
        queryset=Teaching.objects.filter(status=Teaching.Status.PUBLISHED).order_by('topic'),
        required=False, label='Suggested teaching (optional)',
        widget=forms.Select(attrs={'class': 'form-select'}))
