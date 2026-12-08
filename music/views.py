"""Dashboard authoring for Music & chants (designs 5.15–5.18): tracks,
and JCF's curated playlists with their ordered items. Members' own
playlists are made in the app and are not listed here (D-125)."""
from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.db import transaction
from django.db.models import Count, Q
from django.urls import reverse_lazy
from django.views.generic import CreateView, ListView, UpdateView

from .forms import PlaylistForm, PlaylistItemFormSet, TrackForm
from .models import Playlist, Track


class TrackListView(LoginRequiredMixin, ListView):
    model = Track
    template_name = 'music/track_list.html'
    context_object_name = 'tracks'
    paginate_by = 50

    def get_queryset(self):
        qs = Track.objects.all()
        kind = self.request.GET.get('kind')
        if kind in Track.Kind.values:
            qs = qs.filter(kind=kind)
        q = self.request.GET.get('q')
        if q:
            qs = qs.filter(Q(title__icontains=q) | Q(credit__icontains=q))
        return qs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['kinds'] = Track.Kind.choices
        context['current_kind'] = self.request.GET.get('kind', '')
        context['search_query'] = self.request.GET.get('q', '')
        return context


class TrackCreateView(LoginRequiredMixin, CreateView):
    model = Track
    form_class = TrackForm
    template_name = 'music/track_form.html'
    success_url = reverse_lazy('music:track_list')

    def form_valid(self, form):
        messages.success(self.request, 'Track added.')
        return super().form_valid(form)


class TrackUpdateView(LoginRequiredMixin, UpdateView):
    model = Track
    form_class = TrackForm
    template_name = 'music/track_form.html'
    success_url = reverse_lazy('music:track_list')

    def form_valid(self, form):
        messages.success(self.request, 'Track updated.')
        return super().form_valid(form)


class PlaylistListView(LoginRequiredMixin, ListView):
    template_name = 'music/playlist_list.html'
    context_object_name = 'playlists'
    paginate_by = 50

    def get_queryset(self):
        return (Playlist.objects.filter(owner__isnull=True)
                .annotate(item_count=Count('items')))

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['member_playlist_count'] = Playlist.objects.filter(
            owner__isnull=False).count()
        return context


class _PlaylistItemsMixin:
    """The playlist form with its items inline, in order."""

    success_message = ''

    def get_queryset(self):
        return Playlist.objects.filter(owner__isnull=True)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        if 'items' not in context:
            context['items'] = PlaylistItemFormSet(
                self.request.POST or None, instance=self.object,
                prefix='items')
        return context

    def form_valid(self, form):
        items = PlaylistItemFormSet(
            self.request.POST, instance=form.instance, prefix='items')
        if not items.is_valid():
            messages.warning(self.request, 'Please correct the item errors below.')
            return self.render_to_response(
                self.get_context_data(form=form, items=items))
        with transaction.atomic():
            response = super().form_valid(form)
            items.instance = self.object
            items.save()
        messages.success(self.request, self.success_message)
        return response


class PlaylistCreateView(LoginRequiredMixin, _PlaylistItemsMixin, CreateView):
    model = Playlist
    form_class = PlaylistForm
    template_name = 'music/playlist_form.html'
    success_url = reverse_lazy('music:playlist_list')
    success_message = 'Playlist created.'


class PlaylistUpdateView(LoginRequiredMixin, _PlaylistItemsMixin, UpdateView):
    model = Playlist
    form_class = PlaylistForm
    template_name = 'music/playlist_form.html'
    success_url = reverse_lazy('music:playlist_list')
    success_message = 'Playlist updated.'
