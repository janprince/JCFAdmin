from django import forms

from .models import (
    Teaching, TeachingChapter, TeachingModule, TeachingResource, TeachingSeries,
    TeachingTopic)


class TeachingForm(forms.ModelForm):
    class Meta:
        model = Teaching
        fields = [
            'topic', 'author', 'format', 'language', 'status', 'description',
            'tier', 'series', 'module', 'order', 'prerequisite', 'topics',
            'lesson_type', 'media_kind', 'youtube_url', 'media_file',
            'media_file_high', 'downloadable', 'thumbnail', 'duration_seconds', 'captions_url',
            'body', 'translation_of',
        ]
        widgets = {
            'topic': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Topic Title'}),
            'author': forms.TextInput(attrs={'class': 'form-control'}),
            'format': forms.Select(attrs={'class': 'form-select'}),
            'language': forms.Select(attrs={'class': 'form-select'}),
            'status': forms.Select(attrs={'class': 'form-select'}),
            'description': forms.Textarea(attrs={'class': 'form-control', 'rows': 3, 'placeholder': 'Description'}),
            'tier': forms.Select(attrs={'class': 'form-select'}),
            'series': forms.Select(attrs={'class': 'form-select'}),
            'module': forms.Select(attrs={'class': 'form-select'}),
            'prerequisite': forms.Select(attrs={'class': 'form-select'}),
            'order': forms.NumberInput(attrs={'class': 'form-control', 'min': 0}),
            'topics': forms.CheckboxSelectMultiple(attrs={'class': 'form-check-input'}),
            'media_kind': forms.Select(attrs={'class': 'form-select'}),
            'youtube_url': forms.URLInput(attrs={'class': 'form-control', 'placeholder': 'https://youtube.com/…'}),
            'media_file': forms.ClearableFileInput(attrs={'class': 'form-control'}),
            'media_file_high': forms.ClearableFileInput(attrs={'class': 'form-control'}),
            'downloadable': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'thumbnail': forms.ClearableFileInput(attrs={'class': 'form-control'}),
            'duration_seconds': forms.NumberInput(attrs={'class': 'form-control', 'min': 0, 'placeholder': 'e.g. 1800'}),
            'lesson_type': forms.Select(attrs={'class': 'form-select'}),
            'captions_url': forms.URLInput(attrs={'class': 'form-control', 'placeholder': 'https://…/captions.vtt'}),
            'body': forms.Textarea(attrs={'class': 'form-control font-monospace', 'rows': 14,
                                          'placeholder': 'Write in Markdown. Blank line between paragraphs; "> " for a quote.'}),
            'translation_of': forms.Select(attrs={'class': 'form-select'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Quick-add on the list page posts only the basics; everything else
        # falls back to model defaults here.
        for name in ('tier', 'order', 'media_kind', 'duration_seconds', 'series',
                     'author', 'topics', 'lesson_type', 'captions_url', 'body',
                     'translation_of', 'module', 'prerequisite'):
            self.fields[name].required = False
        self.fields['module'].queryset = (
            TeachingModule.objects.select_related('series')
            .order_by('series__title', 'order', 'id'))
        self.fields['module'].empty_label = '— No module —'
        others = Teaching.objects.order_by('topic')
        if self.instance.pk:
            others = others.exclude(pk=self.instance.pk)
        self.fields['prerequisite'].queryset = others
        self.fields['prerequisite'].empty_label = '— None —'
        # A translation points at an original, never at itself or at
        # another translation, so every group has one root.
        originals = Teaching.objects.filter(translation_of__isnull=True)
        if self.instance.pk:
            originals = originals.exclude(pk=self.instance.pk)
        self.fields['translation_of'].queryset = originals.order_by('topic')
        self.fields['translation_of'].empty_label = '— Not a translation —'
        # Retired topics stay on teachings that have them, but are not
        # offered for new tagging.
        active = TeachingTopic.objects.filter(is_active=True)
        if self.instance.pk:
            active = active | self.instance.topics.all()
        self.fields['topics'].queryset = active.distinct()

    def clean_author(self):
        return self.cleaned_data.get('author') or 'Dr. Baffour Jan'

    def clean_tier(self):
        return self.cleaned_data.get('tier') or Teaching.Tier.GENERAL

    def clean_media_kind(self):
        return self.cleaned_data.get('media_kind') or Teaching.MediaKind.VIDEO

    def clean_lesson_type(self):
        return self.cleaned_data.get('lesson_type') or Teaching.LessonType.VIDEO

    def clean_translation_of(self):
        original = self.cleaned_data.get('translation_of')
        if original is None:
            return None
        if self.instance.pk and self.instance.translations.exists():
            raise forms.ValidationError(
                'Other teachings are translations of this one, so it '
                'cannot itself be a translation.')
        language = self.cleaned_data.get('language') or self.data.get('language')
        if language and original.language == language:
            raise forms.ValidationError(
                'A translation must be in a different language from the '
                'original.')
        return original

    def clean(self):
        cleaned = super().clean()
        module = cleaned.get('module')
        series = cleaned.get('series')
        if module is not None and module.series_id != getattr(series, 'id', None):
            self.add_error(
                'module', 'Pick a module of the teaching\'s own series.')
        return cleaned

    def clean_order(self):
        value = self.cleaned_data.get('order')
        return 0 if value in (None, '') else value



class SeriesForm(forms.ModelForm):
    class Meta:
        model = TeachingSeries
        fields = ['title', 'description', 'cover', 'category', 'facilitator',
                  'order', 'is_published', 'is_recommended', 'start_here']
        widgets = {
            'category': forms.Select(attrs={'class': 'form-select'}),
            'facilitator': forms.TextInput(attrs={'class': 'form-control'}),
            'is_recommended': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'start_here': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'title': forms.TextInput(attrs={'class': 'form-control'}),
            'description': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
            'cover': forms.ClearableFileInput(attrs={'class': 'form-control'}),
            'order': forms.NumberInput(attrs={'class': 'form-control', 'min': 0}),
            'is_published': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
        }


class TopicForm(forms.ModelForm):
    class Meta:
        model = TeachingTopic
        fields = ['name', 'order', 'is_active']
        widgets = {
            'name': forms.TextInput(attrs={'class': 'form-control'}),
            'order': forms.NumberInput(attrs={'class': 'form-control', 'min': 0}),
            'is_active': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
        }


ChapterFormSet = forms.inlineformset_factory(
    Teaching, TeachingChapter,
    fields=['order', 'at_seconds', 'title'],
    extra=2, can_delete=True,
    widgets={
        'order': forms.NumberInput(attrs={'class': 'form-control', 'min': 0}),
        'at_seconds': forms.NumberInput(attrs={'class': 'form-control', 'min': 0,
                                               'placeholder': 'e.g. 400'}),
        'title': forms.TextInput(attrs={'class': 'form-control',
                                        'placeholder': 'Chapter title'}),
    },
)


ResourceFormSet = forms.inlineformset_factory(
    Teaching, TeachingResource,
    fields=['order', 'title', 'kind', 'file', 'url'],
    extra=2, can_delete=True,
    widgets={
        'order': forms.NumberInput(attrs={'class': 'form-control', 'min': 0}),
        'title': forms.TextInput(attrs={'class': 'form-control',
                                        'placeholder': 'e.g. Witnessing worksheet'}),
        'kind': forms.Select(attrs={'class': 'form-select'}),
        'file': forms.ClearableFileInput(attrs={'class': 'form-control'}),
        'url': forms.URLInput(attrs={'class': 'form-control',
                                     'placeholder': 'https://…'}),
    },
)


class BaseModuleFormSet(forms.BaseInlineFormSet):
    """Offers only this course's reflection lessons as a level's
    reflection requirement (designs 6.12, 6.14)."""

    def add_fields(self, form, index):
        super().add_fields(form, index)
        field = form.fields.get('reflection_lesson')
        if field is None:
            return
        qs = Teaching.objects.filter(
            lesson_type=Teaching.LessonType.REFLECTION).order_by('topic')
        if self.instance is not None and self.instance.pk:
            qs = qs.filter(series=self.instance)
        else:
            qs = qs.none()
        field.queryset = qs
        field.required = False


ModuleFormSet = forms.inlineformset_factory(
    TeachingSeries, TeachingModule,
    formset=BaseModuleFormSet,
    fields=['order', 'title', 'summary', 'description', 'is_published',
            'required_practice_days', 'reflection_lesson', 'icon'],
    extra=2, can_delete=True,
    labels={
        'required_practice_days': 'Practice days',
        'reflection_lesson': 'Reflection',
    },
    widgets={
        'summary': forms.TextInput(attrs={
            'class': 'form-control',
            'placeholder': 'One line for the app'}),
        'required_practice_days': forms.NumberInput(
            attrs={'class': 'form-control', 'min': 0,
                   'placeholder': 'None'}),
        'reflection_lesson': forms.Select(attrs={'class': 'form-select'}),
        'icon': forms.Select(attrs={'class': 'form-select'}),
        'order': forms.NumberInput(attrs={'class': 'form-control', 'min': 0}),
        'title': forms.TextInput(attrs={'class': 'form-control',
                                        'placeholder': 'e.g. The Observer'}),
        'description': forms.TextInput(attrs={'class': 'form-control'}),
        'is_published': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
    },
)
