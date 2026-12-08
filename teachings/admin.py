from django.contrib import admin
from .models import (
    Teaching, TeachingChapter, TeachingModule, TeachingResource, TeachingSeries,
    TeachingTopic)


class TeachingModuleInline(admin.TabularInline):
    model = TeachingModule
    extra = 1
    fields = ('order', 'title', 'summary', 'description', 'is_published',
              'required_practice_days', 'reflection_lesson', 'icon')
    raw_id_fields = ('reflection_lesson',)


@admin.register(TeachingSeries)
class TeachingSeriesAdmin(admin.ModelAdmin):
    inlines = [TeachingModuleInline]
    list_display = ('title', 'order', 'is_published', 'is_recommended', 'start_here')
    list_filter = ('is_published', 'is_recommended', 'start_here')
    search_fields = ('title',)
    prepopulated_fields = {'slug': ('title',)}


@admin.register(TeachingTopic)
class TeachingTopicAdmin(admin.ModelAdmin):
    list_display = ('name', 'order', 'is_active')
    list_editable = ('order', 'is_active')
    search_fields = ('name',)
    prepopulated_fields = {'slug': ('name',)}


class TeachingChapterInline(admin.TabularInline):
    model = TeachingChapter
    extra = 1
    fields = ('order', 'at_seconds', 'title')


class TeachingResourceInline(admin.TabularInline):
    model = TeachingResource
    extra = 1
    fields = ('order', 'title', 'kind', 'file', 'url')


@admin.register(Teaching)
class TeachingAdmin(admin.ModelAdmin):
    list_display = ('topic', 'tier', 'format', 'language', 'status', 'series', 'order')
    list_filter = ('tier', 'format', 'language', 'status', 'series', 'topics')
    search_fields = ('topic', 'description')
    prepopulated_fields = {'slug': ('topic',)}
    list_editable = ('tier', 'status', 'order')
    filter_horizontal = ('topics',)
    inlines = [TeachingChapterInline, TeachingResourceInline]
