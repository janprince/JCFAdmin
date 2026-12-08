"""Dashboard authoring for wallpapers and the media kit (D-126): staff
upload, the app lists. Staff only."""
from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin
from django.urls import reverse_lazy
from django.views.generic import CreateView, DeleteView, ListView, UpdateView

from .forms import MediaKitAssetForm, WallpaperForm
from .models import MediaKitAsset, Wallpaper


class StaffRequiredMixin(LoginRequiredMixin, UserPassesTestMixin):
    """Signed in to the dashboard and marked staff."""

    def test_func(self):
        return self.request.user.is_staff


# --------------------------------------------------------------------------
# wallpapers
# --------------------------------------------------------------------------

class WallpaperListView(StaffRequiredMixin, ListView):
    model = Wallpaper
    template_name = 'media_library/wallpaper_list.html'
    context_object_name = 'wallpapers'
    paginate_by = 50

    def get_queryset(self):
        qs = Wallpaper.objects.all()
        category = self.request.GET.get('category')
        if category in Wallpaper.Category.values:
            qs = qs.filter(category=category)
        return qs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['categories'] = Wallpaper.Category.choices
        context['current_category'] = self.request.GET.get('category', '')
        return context


class WallpaperCreateView(StaffRequiredMixin, CreateView):
    model = Wallpaper
    form_class = WallpaperForm
    template_name = 'media_library/wallpaper_form.html'
    success_url = reverse_lazy('media_library:wallpaper_list')

    def form_valid(self, form):
        messages.success(self.request, 'Wallpaper added.')
        return super().form_valid(form)


class WallpaperUpdateView(StaffRequiredMixin, UpdateView):
    model = Wallpaper
    form_class = WallpaperForm
    template_name = 'media_library/wallpaper_form.html'
    success_url = reverse_lazy('media_library:wallpaper_list')

    def form_valid(self, form):
        messages.success(self.request, 'Wallpaper updated.')
        return super().form_valid(form)


class WallpaperDeleteView(StaffRequiredMixin, DeleteView):
    model = Wallpaper
    template_name = 'media_library/confirm_delete.html'
    success_url = reverse_lazy('media_library:wallpaper_list')

    def form_valid(self, form):
        messages.success(self.request, f'{self.object.title} deleted.')
        return super().form_valid(form)


# --------------------------------------------------------------------------
# media kit
# --------------------------------------------------------------------------

class MediaKitListView(StaffRequiredMixin, ListView):
    model = MediaKitAsset
    template_name = 'media_library/mediakit_list.html'
    context_object_name = 'assets'
    paginate_by = 50

    def get_queryset(self):
        qs = MediaKitAsset.objects.all()
        kind = self.request.GET.get('kind')
        if kind in MediaKitAsset.Kind.values:
            qs = qs.filter(kind=kind)
        return qs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['kinds'] = MediaKitAsset.Kind.choices
        context['current_kind'] = self.request.GET.get('kind', '')
        return context


class MediaKitCreateView(StaffRequiredMixin, CreateView):
    model = MediaKitAsset
    form_class = MediaKitAssetForm
    template_name = 'media_library/mediakit_form.html'
    success_url = reverse_lazy('media_library:mediakit_list')

    def form_valid(self, form):
        messages.success(self.request, 'Media kit item added.')
        return super().form_valid(form)


class MediaKitUpdateView(StaffRequiredMixin, UpdateView):
    model = MediaKitAsset
    form_class = MediaKitAssetForm
    template_name = 'media_library/mediakit_form.html'
    success_url = reverse_lazy('media_library:mediakit_list')

    def form_valid(self, form):
        messages.success(self.request, 'Media kit item updated.')
        return super().form_valid(form)


class MediaKitDeleteView(StaffRequiredMixin, DeleteView):
    model = MediaKitAsset
    template_name = 'media_library/confirm_delete.html'
    success_url = reverse_lazy('media_library:mediakit_list')

    def form_valid(self, form):
        messages.success(self.request, f'{self.object.title} deleted.')
        return super().form_valid(form)
