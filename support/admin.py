from django.contrib import admin

from .models import (AccountDeletionRequest, DataExportRequest, FaqEntry,
                     ProblemReport, SupportSettings)


@admin.register(SupportSettings)
class SupportSettingsAdmin(admin.ModelAdmin):
    list_display = ('__str__', 'email', 'phone', 'whatsapp', 'updated_at')


@admin.register(FaqEntry)
class FaqEntryAdmin(admin.ModelAdmin):
    list_display = ('question', 'language', 'category', 'order', 'is_published',
                    'helpful_yes', 'helpful_no')
    list_filter = ('language', 'category', 'is_published')
    search_fields = ('question', 'answer')
    readonly_fields = ('helpful_yes', 'helpful_no')


@admin.register(ProblemReport)
class ProblemReportAdmin(admin.ModelAdmin):
    list_display = ('reference', 'category', 'status', 'contact', 'created_at')
    list_filter = ('status', 'category')
    search_fields = ('reference',)
    raw_id_fields = ('contact',)
    # The screenshot is viewed in the dashboard queue, never by a public link.
    exclude = ('screenshot',)
    readonly_fields = ('reference', 'replied_by', 'replied_at', 'created_at')


@admin.register(DataExportRequest)
class DataExportRequestAdmin(admin.ModelAdmin):
    list_display = ('pk', 'contact', 'status', 'created_at', 'completed_at')
    list_filter = ('status',)
    raw_id_fields = ('contact',)
    readonly_fields = ('created_at',)


@admin.register(AccountDeletionRequest)
class AccountDeletionRequestAdmin(admin.ModelAdmin):
    list_display = ('pk', 'contact', 'status', 'created_at', 'completed_at')
    list_filter = ('status',)
    raw_id_fields = ('contact',)
    readonly_fields = ('created_at',)
