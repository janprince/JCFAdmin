from django.contrib import admin

from .models import ActivityHide, MemberProfile, MembershipNumberCounter, ProfileChangeRequest


@admin.register(MemberProfile)
class MemberProfileAdmin(admin.ModelAdmin):
    list_display = ('contact', 'membership_number', 'card_revoked', 'leader_may_contact',
                    'show_name_in_groups', 'show_name_on_testimonies')
    search_fields = ('contact__full_name', 'membership_number')
    raw_id_fields = ('contact',)
    # The photo is reviewed in the dashboard queue, never by a public link.
    exclude = ('photo', 'card_key')
    readonly_fields = ('membership_number_issued_at', 'photo_approved_at', 'card_reissued_at')


@admin.register(ProfileChangeRequest)
class ProfileChangeRequestAdmin(admin.ModelAdmin):
    list_display = ('contact', 'status', 'created_at', 'reviewed_by')
    list_filter = ('status',)
    raw_id_fields = ('contact',)
    exclude = ('photo',)
    readonly_fields = ('changes', 'note', 'reviewed_by', 'reviewed_at', 'withdrawn_at')


admin.site.register(MembershipNumberCounter)
admin.site.register(ActivityHide)
