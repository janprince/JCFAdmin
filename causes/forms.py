from django import forms
from .models import Cause, CauseCategory, CauseUpdate, Donation, GivingPlan


class CauseCategoryForm(forms.ModelForm):
    class Meta:
        model = CauseCategory
        fields = ['name', 'slug']
        widgets = {
            'name': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Category name'}),
            'slug': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'category-slug'}),
        }


class CauseForm(forms.ModelForm):
    class Meta:
        model = Cause
        fields = [
            'title', 'slug', 'description', 'content', 'image', 'gallery',
            'type', 'goal_amount', 'currency', 'impact_statement',
            'category', 'is_active', 'is_featured', 'suggested_amounts', 'amount_impacts',
        ]
        widgets = {
            'title': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Cause title'}),
            'slug': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'cause-slug'}),
            'description': forms.Textarea(attrs={'class': 'form-control', 'rows': 3, 'placeholder': 'Short summary for listing cards'}),
            'content': forms.HiddenInput(),
            'image': forms.ClearableFileInput(attrs={'class': 'form-control'}),
            'gallery': forms.HiddenInput(),
            'type': forms.Select(attrs={'class': 'form-select'}),
            'goal_amount': forms.NumberInput(attrs={'class': 'form-control', 'placeholder': '0.00', 'step': '0.01'}),
            'currency': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'GHS'}),
            'impact_statement': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'e.g. Reaching seekers across the world'}),
            'category': forms.Select(attrs={'class': 'form-select'}),
            'is_active': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'is_featured': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'suggested_amounts': forms.Textarea(attrs={'class': 'form-control', 'rows': 1, 'placeholder': '[50, 100, 200, 500, 1000]'}),
            'amount_impacts': forms.Textarea(attrs={'class': 'form-control', 'rows': 3, 'placeholder': '[{"amount": 200, "text": "covers one night\'s bedding for a retreat guest"}]'}),
        }

    def clean_suggested_amounts(self):
        value = self.cleaned_data.get('suggested_amounts') or []
        if not isinstance(value, list) or not all(isinstance(v, (int, float)) and 0 < v <= 100000 for v in value):
            raise forms.ValidationError('A list of amounts, e.g. [50, 100, 200].')
        return value

    def clean_amount_impacts(self):
        value = self.cleaned_data.get('amount_impacts') or []
        ok = isinstance(value, list) and all(
            isinstance(v, dict) and isinstance(v.get('amount'), (int, float)) and str(v.get('text') or '').strip()
            for v in value)
        if not ok:
            raise forms.ValidationError('A list like [{"amount": 200, "text": "…"}].')
        return value


class CauseUpdateForm(forms.ModelForm):
    class Meta:
        model = CauseUpdate
        fields = ['body', 'posted_at', 'is_published']
        widgets = {
            'body': forms.Textarea(attrs={'class': 'form-control', 'rows': 2, 'maxlength': 500,
                                          'placeholder': 'The roof is on the east wing. Next: windows and floors.'}),
            'posted_at': forms.DateTimeInput(attrs={'class': 'form-control', 'type': 'datetime-local'}),
            'is_published': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
        }


class GivingPlanForm(forms.ModelForm):
    class Meta:
        model = GivingPlan
        fields = ['name', 'amount', 'description', 'order', 'is_highlighted', 'is_active']
        widgets = {
            'name': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Partner'}),
            'amount': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'description': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Feeds the retreat kitchen for a day'}),
            'order': forms.NumberInput(attrs={'class': 'form-control'}),
            'is_highlighted': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'is_active': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
        }


class DonationForm(forms.ModelForm):
    donated_at = forms.DateTimeField(
        widget=forms.DateTimeInput(attrs={'class': 'form-control', 'type': 'datetime-local'}),
    )
    amount = forms.DecimalField(
        max_digits=12, decimal_places=2,
        widget=forms.NumberInput(attrs={'class': 'form-control', 'placeholder': '0.00', 'step': '0.01'}),
    )

    class Meta:
        model = Donation
        fields = [
            'cause', 'contact', 'centre', 'donor_name', 'donor_email', 'donor_phone', 'amount',
            'currency', 'method', 'status', 'reference', 'paystack_reference',
            'notes', 'is_anonymous', 'donated_at',
        ]
        help_texts = {
            'contact': "Link the member so the gift appears in their app's My giving (D-69).",
            'status': 'Refunds are made by the finance office only; a refunded gift shows as "Refunded" (D-71).',
        }
        widgets = {
            'contact': forms.Select(attrs={'class': 'form-select'}),
            'centre': forms.Select(attrs={'class': 'form-select'}),
            'cause': forms.Select(attrs={'class': 'form-select'}),
            'donor_name': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Donor full name'}),
            'donor_email': forms.EmailInput(attrs={'class': 'form-control', 'placeholder': 'email@example.com'}),
            'donor_phone': forms.TextInput(attrs={'class': 'form-control', 'placeholder': '+233...'}),
            'currency': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'GHS'}),
            'method': forms.Select(attrs={'class': 'form-select'}),
            'status': forms.Select(attrs={'class': 'form-select'}),
            'reference': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Bank/MoMo reference'}),
            'paystack_reference': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Paystack ref'}),
            'notes': forms.Textarea(attrs={'class': 'form-control', 'rows': 3, 'placeholder': 'Additional notes'}),
            'is_anonymous': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
        }
