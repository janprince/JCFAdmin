from django.contrib import admin

from .models import Playlist, PlaylistItem, Track, TrackPlay


@admin.register(Track)
class TrackAdmin(admin.ModelAdmin):
    list_display = ('title', 'kind', 'credit', 'duration_seconds',
                    'audience', 'order', 'is_published')
    list_filter = ('kind', 'audience', 'language', 'is_published')
    list_editable = ('order', 'is_published')
    search_fields = ('title', 'credit', 'words')
    prepopulated_fields = {'slug': ('title',)}
    readonly_fields = ('file_size_bytes',)


class PlaylistItemInline(admin.TabularInline):
    model = PlaylistItem
    extra = 1
    fields = ('order', 'track', 'teaching')
    autocomplete_fields = ('track',)
    raw_id_fields = ('teaching',)


@admin.register(Playlist)
class PlaylistAdmin(admin.ModelAdmin):
    inlines = [PlaylistItemInline]
    list_display = ('title', 'owner', 'is_featured', 'is_published', 'order')
    list_filter = ('is_featured', 'is_published')
    search_fields = ('title',)
    raw_id_fields = ('owner',)

    def get_queryset(self, request):
        return super().get_queryset(request).select_related('owner')


@admin.register(TrackPlay)
class TrackPlayAdmin(admin.ModelAdmin):
    list_display = ('contact', 'track', 'play_count', 'last_played_at')
    raw_id_fields = ('contact', 'track')
