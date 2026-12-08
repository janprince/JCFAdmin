from django.contrib import admin

from .models import MediaKitAsset, Wallpaper


@admin.register(Wallpaper)
class WallpaperAdmin(admin.ModelAdmin):
    list_display = ('title', 'category', 'audience', 'order', 'is_published')
    list_filter = ('category', 'audience', 'is_published')
    list_editable = ('order', 'is_published')
    search_fields = ('title',)
    readonly_fields = ('phone_width', 'phone_height', 'tablet_width',
                       'tablet_height', 'desktop_width', 'desktop_height')


@admin.register(MediaKitAsset)
class MediaKitAssetAdmin(admin.ModelAdmin):
    list_display = ('title', 'kind', 'size_bytes', 'order', 'is_published')
    list_filter = ('kind', 'is_published')
    list_editable = ('order', 'is_published')
    search_fields = ('title', 'description')
    readonly_fields = ('size_bytes',)
