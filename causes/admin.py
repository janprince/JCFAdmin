from django.contrib import admin
from .models import CauseCategory, Cause, Donation


@admin.register(CauseCategory)
class CauseCategoryAdmin(admin.ModelAdmin):
    list_display = ('name', 'slug')
    prepopulated_fields = {'slug': ('name',)}
    search_fields = ('name',)


@admin.register(Cause)
class CauseAdmin(admin.ModelAdmin):
    list_display = ('title', 'type', 'category', 'goal_amount', 'raised_amount', 'is_active', 'created_at')
    list_filter = ('is_active', 'type', 'category', 'currency')
    search_fields = ('title', 'description')
    prepopulated_fields = {'slug': ('title',)}
    readonly_fields = ('created_at', 'updated_at')


@admin.register(Donation)
class DonationAdmin(admin.ModelAdmin):
    list_display = ('donor_name', 'amount', 'currency', 'method', 'cause', 'status', 'donated_at')
    list_filter = ('status', 'method', 'currency', 'cause')
    search_fields = ('donor_name', 'donor_email', 'reference', 'paystack_reference')
    readonly_fields = ('created_at',)


from .models import CauseUpdate, DonationReceiptCounter, GivingPlan, MonthlyGift, PaystackPlan  # noqa: E402


@admin.register(CauseUpdate)
class CauseUpdateAdmin(admin.ModelAdmin):
    list_display = ('cause', 'body', 'posted_at', 'is_published')
    list_filter = ('is_published', 'cause')


@admin.register(GivingPlan)
class GivingPlanAdmin(admin.ModelAdmin):
    list_display = ('name', 'amount', 'currency', 'order', 'is_highlighted', 'is_active')
    list_editable = ('order', 'is_highlighted', 'is_active')


@admin.register(MonthlyGift)
class MonthlyGiftAdmin(admin.ModelAdmin):
    list_display = ('contact', 'amount', 'cause', 'day_of_month', 'status', 'next_charge_date', 'created_at')
    list_filter = ('status',)
    search_fields = ('contact__full_name', 'contact__email', 'paystack_subscription_code', 'setup_reference')
    readonly_fields = ('setup_reference', 'paystack_customer_code', 'paystack_authorization_code',
                       'paystack_plan_code', 'paystack_subscription_code', 'paystack_email_token',
                       'created_at', 'updated_at')


@admin.register(DonationReceiptCounter)
class DonationReceiptCounterAdmin(admin.ModelAdmin):
    list_display = ('year', 'last')


@admin.register(PaystackPlan)
class PaystackPlanAdmin(admin.ModelAdmin):
    list_display = ('amount', 'plan_code', 'created_at')
