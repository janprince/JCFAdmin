from django import forms

from .models import MediaKitAsset, Wallpaper


class WallpaperForm(forms.ModelForm):
    class Meta:
        model = Wallpaper
        fields = ['title', 'category', 'image_phone', 'image_tablet',
                  'image_desktop', 'audience', 'order', 'is_published']
        widgets = {
            'title': forms.TextInput(attrs={'class': 'form-control'}),
            'category': forms.Select(attrs={'class': 'form-select'}),
            'image_phone': forms.ClearableFileInput(attrs={'class': 'form-control', 'accept': 'image/*'}),
            'image_tablet': forms.ClearableFileInput(attrs={'class': 'form-control', 'accept': 'image/*'}),
            'image_desktop': forms.ClearableFileInput(attrs={'class': 'form-control', 'accept': 'image/*'}),
            'audience': forms.Select(attrs={'class': 'form-select'}),
            'order': forms.NumberInput(attrs={'class': 'form-control', 'min': 0}),
            'is_published': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
        }


class MediaKitAssetForm(forms.ModelForm):
    class Meta:
        model = MediaKitAsset
        fields = ['title', 'description', 'kind', 'file', 'thumbnail',
                  'order', 'is_published']
        widgets = {
            'title': forms.TextInput(attrs={'class': 'form-control'}),
            'description': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
            'kind': forms.Select(attrs={'class': 'form-select'}),
            'file': forms.ClearableFileInput(attrs={'class': 'form-control'}),
            'thumbnail': forms.ClearableFileInput(attrs={'class': 'form-control', 'accept': 'image/*'}),
            'order': forms.NumberInput(attrs={'class': 'form-control', 'min': 0}),
            'is_published': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
        }
