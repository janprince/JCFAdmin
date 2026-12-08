from django.contrib import admin

from .models import GuidanceCategory, GuidanceMessage, GuidanceRequest


@admin.register(GuidanceCategory)
class GuidanceCategoryAdmin(admin.ModelAdmin):
    """Categories are editable here (D-36)."""

    list_display = ('name', 'description', 'sort_order', 'is_active')
    list_editable = ('sort_order', 'is_active')


@admin.register(GuidanceRequest)
class GuidanceRequestAdmin(admin.ModelAdmin):
    """Metadata only: titles and letters are read in the guidance inbox,
    by the guidance team (D-266)."""

    list_display = ('reference', 'kind', 'category', 'status', 'created_at', 'answered_at')
    list_filter = ('status', 'kind', 'category')
    search_fields = ('reference',)
    exclude = ('title',)
    readonly_fields = ('reference', 'contact', 'follow_up_of')

    def has_add_permission(self, request):
        return False


@admin.register(GuidanceMessage)
class GuidanceMessageAdmin(admin.ModelAdmin):
    list_display = ('request', 'author', 'created_at', 'read_at')
    exclude = ('body',)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False
