from django.contrib import admin

from .models import (
    Category, DeliveryZone, Order, OrderEvent, OrderItem, OrderPayment, PickupCentre, Product,
    ProductImage, ProductVariant,
)


class VariantInline(admin.TabularInline):
    model = ProductVariant
    extra = 0


class ImageInline(admin.TabularInline):
    model = ProductImage
    extra = 0


@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):
    list_display = ('title', 'category', 'is_fresh', 'is_published', 'popularity')
    list_filter = ('category', 'is_fresh', 'is_published')
    search_fields = ('title',)
    prepopulated_fields = {'slug': ('title',)}
    inlines = [VariantInline, ImageInline]


@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):
    list_display = ('name', 'order', 'is_active')
    prepopulated_fields = {'slug': ('name',)}


admin.site.register(DeliveryZone)
admin.site.register(PickupCentre)


class ItemInline(admin.TabularInline):
    model = OrderItem
    extra = 0
    readonly_fields = ('title', 'variant_label', 'unit_price', 'quantity', 'line_total')


class EventInline(admin.TabularInline):
    model = OrderEvent
    extra = 0
    readonly_fields = ('status', 'note', 'by', 'by_label', 'created_at')


class PaymentInline(admin.TabularInline):
    model = OrderPayment
    extra = 0
    readonly_fields = ('reference', 'status', 'amount', 'failure_status', 'created_at')


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    list_display = ('reference', 'name', 'fulfilment', 'status', 'total', 'paid_at')
    list_filter = ('status', 'fulfilment')
    search_fields = ('reference', 'name', 'email', 'phone', 'paystack_reference')
    readonly_fields = ('reference', 'access_token', 'paystack_reference', 'receipt_number', 'amount_paid')
    inlines = [ItemInline, PaymentInline, EventInline]
