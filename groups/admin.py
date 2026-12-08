from django.contrib import admin

from .models import Group, GroupMembership, GroupNote, GroupWatch


class GroupMembershipInline(admin.TabularInline):
    model = GroupMembership
    extra = 0
    raw_id_fields = ['contact']
    readonly_fields = ['requested_at', 'decided_at', 'decided_by']


class GroupNoteInline(admin.TabularInline):
    model = GroupNote
    extra = 0
    readonly_fields = ['created_at', 'created_by']


@admin.register(Group)
class GroupAdmin(admin.ModelAdmin):
    list_display = ['name', 'kind', 'centre', 'capacity', 'is_active', 'created_at']
    list_filter = ['is_active', 'kind', 'is_online', 'centre']
    search_fields = ['name']
    filter_horizontal = ['leaders']
    inlines = [GroupMembershipInline, GroupNoteInline]


@admin.register(GroupMembership)
class GroupMembershipAdmin(admin.ModelAdmin):
    list_display = ['contact', 'group', 'status', 'requested_at', 'decided_at']
    list_filter = ['status', 'group']
    search_fields = ['contact__full_name', 'contact__email']
    raw_id_fields = ['contact']


@admin.register(GroupWatch)
class GroupWatchAdmin(admin.ModelAdmin):
    list_display = ['contact', 'group', 'created_at']
    raw_id_fields = ['contact']
