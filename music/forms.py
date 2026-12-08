from django import forms
from django.forms import inlineformset_factory

from teachings.models import Teaching

from .models import Playlist, PlaylistItem, Track


class TrackForm(forms.ModelForm):
    class Meta:
        model = Track
        fields = [
            'title', 'kind', 'credit', 'audio_file', 'audio_url',
            'duration_seconds', 'file_size_bytes', 'cover', 'words',
            'meaning', 'language', 'audience', 'order', 'is_published',
        ]
        widgets = {
            'title': forms.TextInput(attrs={'class': 'form-control'}),
            'kind': forms.Select(attrs={'class': 'form-select'}),
            'credit': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'JCF Choir · Accra'}),
            'audio_file': forms.ClearableFileInput(attrs={'class': 'form-control', 'accept': 'audio/*'}),
            'audio_url': forms.URLInput(attrs={'class': 'form-control', 'placeholder': 'https://…/chant.mp3'}),
            'duration_seconds': forms.NumberInput(attrs={'class': 'form-control', 'min': 0, 'placeholder': 'e.g. 260'}),
            'file_size_bytes': forms.NumberInput(attrs={'class': 'form-control', 'min': 0}),
            'cover': forms.ClearableFileInput(attrs={'class': 'form-control'}),
            'words': forms.Textarea(attrs={'class': 'form-control', 'rows': 8}),
            'meaning': forms.Textarea(attrs={'class': 'form-control', 'rows': 6}),
            'language': forms.Select(attrs={'class': 'form-select'}),
            'audience': forms.Select(attrs={'class': 'form-select'}),
            'order': forms.NumberInput(attrs={'class': 'form-control', 'min': 0}),
            'is_published': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['file_size_bytes'].required = False
        self.fields['file_size_bytes'].help_text = (
            'Filled in from an uploaded file. Only type it for an external '
            'URL whose size you know.')

    def clean(self):
        cleaned = super().clean()
        audio_file = cleaned.get('audio_file')
        has_file = bool(audio_file) or (
            audio_file is None and bool(self.instance.audio_file))
        if audio_file is False:  # "Clear" ticked
            has_file = False
        if not has_file and not cleaned.get('audio_url'):
            raise forms.ValidationError('Upload an audio file or give its URL.')
        if audio_file:
            # A new upload: its size replaces whatever was there.
            cleaned['file_size_bytes'] = audio_file.size
        return cleaned


class PlaylistForm(forms.ModelForm):
    """A JCF (curated) playlist. Members' own are made in the app."""

    class Meta:
        model = Playlist
        fields = ['title', 'description', 'cover', 'is_featured',
                  'is_published', 'order']
        widgets = {
            'title': forms.TextInput(attrs={'class': 'form-control'}),
            'description': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
            'cover': forms.ClearableFileInput(attrs={'class': 'form-control'}),
            'is_featured': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'is_published': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'order': forms.NumberInput(attrs={'class': 'form-control', 'min': 0}),
        }


class PlaylistItemForm(forms.ModelForm):
    class Meta:
        model = PlaylistItem
        fields = ['order', 'track', 'teaching']
        widgets = {
            'order': forms.NumberInput(attrs={'class': 'form-control form-control-sm', 'min': 0, 'style': 'width: 80px'}),
            'track': forms.Select(attrs={'class': 'form-select form-select-sm'}),
            'teaching': forms.Select(attrs={'class': 'form-select form-select-sm'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['track'].queryset = Track.objects.order_by('kind', 'title')
        self.fields['track'].empty_label = '— Track —'
        self.fields['teaching'].queryset = Teaching.objects.filter(
            status=Teaching.Status.PUBLISHED).order_by('topic')
        self.fields['teaching'].empty_label = '— or a teaching —'

    def clean(self):
        cleaned = super().clean()
        if cleaned.get('DELETE'):
            return cleaned
        track, teaching = cleaned.get('track'), cleaned.get('teaching')
        if bool(track) == bool(teaching):
            raise forms.ValidationError('Pick a track or a teaching, not both.')
        return cleaned


PlaylistItemFormSet = inlineformset_factory(
    Playlist, PlaylistItem, form=PlaylistItemForm, extra=3, can_delete=True)
