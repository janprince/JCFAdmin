from django.contrib import admin

from .models import (Certificate, CertificateCounter, Enrolment,
                     LevelCompletion, LevelOpenSubscription, Mentorship,
                     Milestone, PracticeAssignment)


@admin.register(Enrolment)
class EnrolmentAdmin(admin.ModelAdmin):
    list_display = ['contact', 'program', 'cohort', 'status', 'is_primary']
    list_filter = ['status', 'is_primary', 'program']
    raw_id_fields = ['contact']


@admin.register(PracticeAssignment)
class PracticeAssignmentAdmin(admin.ModelAdmin):
    list_display = ['contact', 'practice', 'due_at', 'completed_at', 'required']
    list_filter = ['required', 'excused']
    raw_id_fields = ['contact']


@admin.register(Milestone)
class MilestoneAdmin(admin.ModelAdmin):
    list_display = ['title', 'program', 'required_progress', 'is_active']
    list_filter = ['program', 'is_active']


@admin.register(Mentorship)
class MentorshipAdmin(admin.ModelAdmin):
    list_display = ['student', 'mentor', 'next_check_in_at', 'is_active']
    list_filter = ['is_active', 'messaging_enabled']
    raw_id_fields = ['student']


@admin.register(LevelCompletion)
class LevelCompletionAdmin(admin.ModelAdmin):
    """Read the record; delete a row to revoke a completion."""
    list_display = ('contact', 'module', 'completed_at', 'lessons_done',
                    'practice_days', 'reflections_done')
    list_filter = ('module__series',)
    search_fields = ('contact__full_name', 'module__title')
    raw_id_fields = ('contact', 'enrolment')


@admin.register(LevelOpenSubscription)
class LevelOpenSubscriptionAdmin(admin.ModelAdmin):
    list_display = ('contact', 'module', 'created_at', 'notified_at')
    raw_id_fields = ('contact',)


@admin.register(Certificate)
class CertificateAdmin(admin.ModelAdmin):
    """Read-mostly: certificates are issued automatically (D-168). Revoke
    and restore from the dashboard's Certificates page."""

    list_display = ['code', 'holder_name', 'title', 'kind', 'issued_at',
                    'revoked_at']
    list_filter = ['kind', ('revoked_at', admin.EmptyFieldListFilter)]
    search_fields = ['code', 'holder_name', 'title', 'contact__full_name']
    raw_id_fields = ['contact', 'module', 'series', 'level_completion',
                     'revoked_by']
    readonly_fields = ['code', 'year', 'number', 'issued_at', 'revision',
                       'pdf', 'pdf_revision']


@admin.register(CertificateCounter)
class CertificateCounterAdmin(admin.ModelAdmin):
    list_display = ['year', 'last']
