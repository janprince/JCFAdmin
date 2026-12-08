from django.contrib import admin
from .models import Centre, CentreFollow


@admin.register(Centre)
class CentreAdmin(admin.ModelAdmin):
    list_display = ('name', 'kind', 'location', 'country', 'leader_name', 'member_count', 'is_active')
    list_filter = ('country', 'kind', 'is_active', 'wheelchair_access', 'childrens_programme')
    search_fields = ('name', 'location', 'area', 'country', 'leader_name')
    prepopulated_fields = {'slug': ('name',)}


@admin.register(CentreFollow)
class CentreFollowAdmin(admin.ModelAdmin):
    list_display = ('contact', 'centre', 'created_at')
    raw_id_fields = ['contact']
