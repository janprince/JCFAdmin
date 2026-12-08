from django import forms
from django.forms import inlineformset_factory

from .models import Category, DeliveryZone, PickupCentre, Product, ProductImage, ProductVariant


def _style(form):
    """Bootstrap classes on every widget (Paces dashboard)."""
    for field in form.fields.values():
        widget = field.widget
        if isinstance(widget, forms.CheckboxInput):
            widget.attrs.setdefault('class', 'form-check-input')
        elif isinstance(widget, forms.Select):
            widget.attrs.setdefault('class', 'form-select')
        else:
            widget.attrs.setdefault('class', 'form-control')
    return form


class StyledModelForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _style(self)


class CategoryForm(StyledModelForm):
    class Meta:
        model = Category
        fields = ['name', 'slug', 'description', 'tone', 'order', 'is_active']


class ProductForm(StyledModelForm):
    class Meta:
        model = Product
        fields = ['category', 'title', 'slug', 'description', 'origin_note', 'tone', 'is_fresh',
                  'is_published', 'restock_note', 'popularity']
        widgets = {'description': forms.Textarea(attrs={'rows': 4})}


class VariantForm(StyledModelForm):
    class Meta:
        model = ProductVariant
        fields = ['label', 'price', 'stock', 'sku', 'order', 'is_active']


class ImageForm(StyledModelForm):
    class Meta:
        model = ProductImage
        fields = ['image', 'caption', 'alt_text', 'order']


VariantFormSet = inlineformset_factory(Product, ProductVariant, form=VariantForm, extra=2, can_delete=True)
ImageFormSet = inlineformset_factory(Product, ProductImage, form=ImageForm, extra=2, can_delete=True)


class DeliveryZoneForm(StyledModelForm):
    class Meta:
        model = DeliveryZone
        fields = ['name', 'region', 'fee', 'min_days', 'max_days', 'order', 'is_active']


class PickupCentreForm(StyledModelForm):
    class Meta:
        model = PickupCentre
        fields = ['centre', 'desk_hours', 'ready_days', 'order', 'is_active']


class StatusForm(forms.Form):
    status = forms.CharField(max_length=20)
    note = forms.CharField(max_length=255, required=False)
    rider_name = forms.CharField(max_length=80, required=False)
    rider_phone = forms.CharField(max_length=20, required=False)
    code = forms.CharField(max_length=4, required=False)
