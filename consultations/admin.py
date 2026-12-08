from django.contrib import admin

from .models import Consultation, ConsultationEvent, ConsultationHours


@admin.register(ConsultationHours)
class ConsultationHoursAdmin(admin.ModelAdmin):
    """Where slots come from (D-25): staff add a row per centre and weekday;
    a row with no centre is for video consultations."""

    list_display = ('__str__', 'centre', 'weekday', 'starts', 'ends', 'is_active')
    list_filter = ('centre', 'weekday', 'is_active')


class ConsultationEventInline(admin.TabularInline):
    model = ConsultationEvent
    extra = 0
    readonly_fields = ('kind', 'actor', 'staff_user', 'starts_at', 'created_at')
    can_delete = False


@admin.register(Consultation)
class ConsultationAdmin(admin.ModelAdmin):
    list_display = ('contact', 'mode', 'centre', 'scheduled_date', 'status', 'source', 'done')
    list_filter = ('status', 'mode', 'centre', 'source', 'done')
    search_fields = ('contact__full_name',)
    inlines = [ConsultationEventInline]
