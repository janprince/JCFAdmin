from django.contrib import admin

from .models import Practice, PracticeLog, PracticePreference


@admin.register(Practice)
class PracticeAdmin(admin.ModelAdmin):
    list_display = ['title', 'category', 'minutes', 'audience', 'level', 'is_active']
    list_filter = ['category', 'audience', 'is_active']


@admin.register(PracticeLog)
class PracticeLogAdmin(admin.ModelAdmin):
    list_display = ['contact', 'practice', 'kind', 'date', 'minutes']
    list_filter = ['date', 'kind']
    raw_id_fields = ['contact']
    # The mood and note are private to the member (D-163).
    exclude = ['mood', 'note']


@admin.register(PracticePreference)
class PracticePreferenceAdmin(admin.ModelAdmin):
    list_display = ['contact', 'weekly_goal', 'updated_at']
    raw_id_fields = ['contact']
