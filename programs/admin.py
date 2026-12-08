from django.contrib import admin

from .models import (
    AccommodationTier, CostLineItem, Participant, Program, ProgramSession, ReceiptCounter, Registration,
    TierWaitlist,
)


class AccommodationTierInline(admin.TabularInline):
    model = AccommodationTier
    extra = 0


class CostLineItemInline(admin.TabularInline):
    model = CostLineItem
    extra = 0
    fields = ('label', 'amount', 'unit', 'is_optional', 'description', 'age_groups', 'is_active', 'order')


class ProgramSessionInline(admin.TabularInline):
    """The schedule (7.7)."""

    model = ProgramSession
    extra = 0
    fields = ('date', 'start_time', 'end_time', 'title', 'leader', 'location', 'order')


@admin.register(TierWaitlist)
class TierWaitlistAdmin(admin.ModelAdmin):
    list_display = ('contact', 'tier', 'people', 'created_at', 'notified_at')
    list_filter = ('tier__program',)
    search_fields = ('contact__full_name',)


@admin.register(Program)
class ProgramAdmin(admin.ModelAdmin):
    list_display = ('title', 'year', 'audience', 'requires_payment', 'is_published')
    list_filter = ('audience', 'requires_payment', 'is_published', 'year')
    search_fields = ('title',)
    prepopulated_fields = {'slug': ('title',)}
    inlines = [CostLineItemInline, AccommodationTierInline, ProgramSessionInline]


class ParticipantInline(admin.TabularInline):
    model = Participant
    extra = 0
    readonly_fields = ('code',)


@admin.register(Registration)
class RegistrationAdmin(admin.ModelAdmin):
    list_display = ('reference', 'program', 'contact', 'quantity', 'amount', 'status',
                    'receipt_number', 'payment_issue', 'created_at')
    list_filter = ('status', 'payment_issue', 'program')
    search_fields = ('reference', 'contact__full_name', 'paystack_reference', 'receipt_number')
    readonly_fields = ('reference', 'qr', 'created_at', 'confirmed_at', 'cancelled_at', 'receipt_number',
                       'paid_at', 'amount_paid', 'payment_channel', 'payment_brand', 'card_last4',
                       'rooms_reserved', 'price_lines')
    inlines = [ParticipantInline]


@admin.register(ReceiptCounter)
class ReceiptCounterAdmin(admin.ModelAdmin):
    list_display = ('year', 'last')
