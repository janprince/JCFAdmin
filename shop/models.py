"""JCF Organic shop (design section 19).

What the Aburi farm grows and makes, sold through the app (and later the
website). Anyone can browse; guests and members can check out. Rules that
live here and in shop.services:

- Prices are the server's. The app keeps its cart on the device and the
  server re-prices every line when it quotes and when the order is made
  (D-302). Prices include any tax and there is no member pricing (D-77).
- Fresh produce is pickup only (D-26). Delivery fees come from the zone the
  address's region falls in (Accra/Tema GHS 25, Kumasi GHS 40, D-26, D-304).
- Stock is reserved when payment starts and released after 30 minutes if no
  payment arrives (D-75). Paid after the hold ran out and the stock had gone:
  the order is flagged `refund_due` for the shop manager (D-76, D-305).
- Shop payments are purchases, never donations (D-27): their own order
  reference (JCF-SHOP-YYYY-NNNN), Paystack references that start with it,
  metadata `kind: shop_order`, their own receipt series (SR-YYYY-NNNNN) and
  never a Donation row.
- Pickup orders get a 4-digit code when they are ready and are held 7 days
  (D-74). Tracking is the steps staff mark, with times; no live map (D-73).
"""
from django.conf import settings
from django.db import models
from django.utils import timezone

TONES = [
    ('fresh', 'Fresh green'),
    ('honey', 'Honey'),
    ('green', 'Leaf green'),
    ('lime', 'Lime'),
    ('grain', 'Grain'),
    ('shea', 'Shea'),
    ('rose', 'Rose'),
    ('gift', 'Gift purple'),
]


class Category(models.Model):
    name = models.CharField(max_length=120)
    slug = models.SlugField(max_length=120, unique=True)
    description = models.CharField(max_length=255, blank=True)
    tone = models.CharField(max_length=10, choices=TONES, default='green',
                            help_text='The tint of its tile in the app until photos arrive (D-78).')
    order = models.PositiveSmallIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['order', 'name']
        verbose_name_plural = 'categories'

    def __str__(self):
        return self.name


class Product(models.Model):
    category = models.ForeignKey(Category, on_delete=models.PROTECT, related_name='products')
    title = models.CharField(max_length=160)
    slug = models.SlugField(max_length=160, unique=True)
    description = models.TextField(blank=True)
    origin_note = models.CharField(
        max_length=160, blank=True,
        help_text='Shown under the description, e.g. “Aburi farm · harvested November 2026”.')
    tone = models.CharField(max_length=10, choices=TONES, default='green')
    is_fresh = models.BooleanField(
        default=False, help_text='Fresh produce: pickup only, so it arrives fresh (D-26).')
    is_published = models.BooleanField(default=False)
    restock_note = models.CharField(
        max_length=80, blank=True, help_text='Shown when sold out, e.g. “back in January”.')
    popularity = models.PositiveIntegerField(
        default=0, help_text='Higher shows first under “Popular”. Paid orders add to it.')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-popularity', 'title']

    def __str__(self):
        return self.title


class ProductImage(models.Model):
    """Square photos supplied by the farm team (D-78), stored on R2."""

    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='images')
    image = models.ImageField(upload_to='shop/products/')
    caption = models.CharField(max_length=200, blank=True)
    alt_text = models.CharField(max_length=200, blank=True)
    order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ['order', 'id']

    def __str__(self):
        return f'{self.product} #{self.order}'


class ProductVariant(models.Model):
    """A size or pack of a product (250 g / 500 g / 1 kg) with its own price
    and stock. `stock` is what can still be sold: it goes down when payment
    starts (the reservation) and back up if the hold runs out."""

    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='variants')
    label = models.CharField(max_length=60, help_text='e.g. “500 g”, “25 bags”, “Tray of 30”.')
    price = models.DecimalField(max_digits=10, decimal_places=2)
    stock = models.PositiveIntegerField(default=0)
    sku = models.CharField(max_length=40, blank=True)
    order = models.PositiveSmallIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['order', 'price', 'id']

    def __str__(self):
        return f'{self.product.title}, {self.label}'


class DeliveryZone(models.Model):
    """Where JCF delivers, by region, and what it costs (D-26, D-304). The
    fee is known as soon as the region is chosen."""

    name = models.CharField(max_length=80, help_text='e.g. “Accra and Tema”.')
    region = models.CharField(max_length=80, unique=True, help_text='e.g. “Greater Accra”.')
    fee = models.DecimalField(max_digits=8, decimal_places=2)
    min_days = models.PositiveSmallIntegerField(default=2, help_text='Working days, at the soonest.')
    max_days = models.PositiveSmallIntegerField(default=3, help_text='Working days, at the latest.')
    order = models.PositiveSmallIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['order', 'fee', 'name']

    def __str__(self):
        return f'{self.name} (GHS {self.fee})'


class PickupCentre(models.Model):
    """A centre whose shop desk hands out orders (D-74). Pickup is free."""

    centre = models.OneToOneField('centres.Centre', on_delete=models.CASCADE, related_name='shop_pickup')
    desk_hours = models.CharField(max_length=80, help_text='e.g. “Mon–Sat, 9 AM – 5 PM”.')
    ready_days = models.PositiveSmallIntegerField(
        default=1, help_text='Working days after payment until it is ready here.')
    order = models.PositiveSmallIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['order', 'centre__name']

    def __str__(self):
        return self.centre.name


class Order(models.Model):
    class Fulfilment(models.TextChoices):
        DELIVERY = 'delivery', 'Delivery'
        PICKUP = 'pickup', 'Centre pickup'

    class Status(models.TextChoices):
        PENDING_PAYMENT = 'pending_payment', 'Waiting for payment'
        PAID = 'paid', 'Paid'
        PACKED = 'packed', 'Packed'
        READY_FOR_PICKUP = 'ready_for_pickup', 'Ready for pickup'
        OUT_FOR_DELIVERY = 'out_for_delivery', 'Out for delivery'
        DELIVERED = 'delivered', 'Delivered'
        COLLECTED = 'collected', 'Collected'
        EXPIRED = 'expired', 'Payment window ran out'
        CANCELLED = 'cancelled', 'Cancelled'
        REFUND_DUE = 'refund_due', 'Refund due'
        REFUNDED = 'refunded', 'Refunded'

    reference = models.CharField(max_length=24, unique=True, help_text='JCF-SHOP-YYYY-NNNN')
    contact = models.ForeignKey('members.Contact', on_delete=models.SET_NULL, null=True, blank=True,
                                related_name='shop_orders')
    # Who it is for (guests too).
    name = models.CharField(max_length=120)
    email = models.EmailField()
    phone = models.CharField(max_length=20)
    # A guest's key to their own order; held only by the device that made it.
    access_token = models.CharField(max_length=64, unique=True)

    fulfilment = models.CharField(max_length=10, choices=Fulfilment.choices)
    pickup_centre = models.ForeignKey(PickupCentre, on_delete=models.PROTECT, null=True, blank=True,
                                      related_name='orders')
    delivery_zone = models.ForeignKey(DeliveryZone, on_delete=models.PROTECT, null=True, blank=True,
                                      related_name='orders')
    region = models.CharField(max_length=80, blank=True)
    area = models.CharField(max_length=120, blank=True)
    address_line = models.CharField(max_length=200, blank=True)
    landmark = models.CharField(max_length=200, blank=True)
    ghanapost_gps = models.CharField(max_length=20, blank=True)

    currency = models.CharField(max_length=3, default='GHS')
    subtotal = models.DecimalField(max_digits=10, decimal_places=2)
    delivery_fee = models.DecimalField(max_digits=8, decimal_places=2, default=0)
    total = models.DecimalField(max_digits=10, decimal_places=2)

    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING_PAYMENT)
    # The stock hold (D-75). `stock_reserved` is true while this order holds
    # stock it has not been paid for or has been paid for; it is released once.
    expires_at = models.DateTimeField(null=True, blank=True)
    stock_reserved = models.BooleanField(default=False)

    expected_from = models.DateField(null=True, blank=True)
    expected_to = models.DateField(null=True, blank=True)

    pickup_code = models.CharField(max_length=4, blank=True)
    held_until = models.DateField(null=True, blank=True)

    paid_at = models.DateTimeField(null=True, blank=True)
    paystack_reference = models.CharField(max_length=100, unique=True, null=True, blank=True,
                                          help_text='The attempt that paid.')
    amount_paid = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    channel = models.CharField(max_length=20, blank=True)
    last4 = models.CharField(max_length=4, blank=True)
    receipt_number = models.CharField(max_length=20, unique=True, null=True, blank=True,
                                      help_text='SR-YYYY-NNNNN, a sales receipt, never a donation receipt.')

    rider_name = models.CharField(max_length=80, blank=True)
    rider_phone = models.CharField(max_length=20, blank=True)

    refund_reason = models.CharField(max_length=40, blank=True)
    refund_note = models.CharField(max_length=255, blank=True)
    refunded_at = models.DateTimeField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [models.Index(fields=['status', 'expires_at'])]

    def __str__(self):
        return self.reference

    PAID_STATUSES = (
        Status.PAID, Status.PACKED, Status.READY_FOR_PICKUP, Status.OUT_FOR_DELIVERY,
        Status.DELIVERED, Status.COLLECTED,
    )

    @property
    def is_paid(self):
        return self.paid_at is not None

    @property
    def hold_active(self):
        return (self.status == self.Status.PENDING_PAYMENT and self.stock_reserved
                and self.expires_at is not None and self.expires_at > timezone.now())

    @property
    def items_count(self):
        return sum(item.quantity for item in self.items.all())


class OrderItem(models.Model):
    """A line as it was sold: the title, size and price are copied, so a
    later price or name change never rewrites a receipt."""

    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name='items')
    product = models.ForeignKey(Product, on_delete=models.SET_NULL, null=True, blank=True,
                                related_name='order_items')
    variant = models.ForeignKey(ProductVariant, on_delete=models.SET_NULL, null=True, blank=True,
                                related_name='order_items')
    title = models.CharField(max_length=160)
    variant_label = models.CharField(max_length=60, blank=True)
    unit_price = models.DecimalField(max_digits=10, decimal_places=2)
    quantity = models.PositiveIntegerField()
    line_total = models.DecimalField(max_digits=10, decimal_places=2)
    is_fresh = models.BooleanField(default=False)
    tone = models.CharField(max_length=10, default='green')

    class Meta:
        ordering = ['id']

    def __str__(self):
        return f'{self.quantity} × {self.title}'


class OrderPayment(models.Model):
    """One Paystack attempt. Each start makes a new, one-use reference
    (`<order reference>-<random>`); the webhook and the status check find
    the order from it."""

    class Status(models.TextChoices):
        STARTED = 'started', 'Started'
        SUCCESS = 'success', 'Paid'
        FAILED = 'failed', 'Failed'
        DUPLICATE = 'duplicate', 'Paid twice — refund due'

    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name='payments')
    reference = models.CharField(max_length=100, unique=True)
    channel_requested = models.CharField(max_length=20, blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.STARTED)
    failure_status = models.CharField(max_length=20, blank=True)
    failure_message = models.CharField(max_length=255, blank=True)
    amount = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    refunded_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return self.reference


class OrderEvent(models.Model):
    """The order's history: each status with when and who (staff user, or
    the system / Paystack)."""

    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name='events')
    status = models.CharField(max_length=20, choices=Order.Status.choices)
    note = models.CharField(max_length=255, blank=True)
    by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                           related_name='shop_order_events')
    by_label = models.CharField(max_length=40, blank=True, help_text='“Paystack”, “System”, “Customer”.')
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['created_at', 'id']

    def __str__(self):
        return f'{self.order} → {self.status}'


class ShopOrderCounter(models.Model):
    """The last order number used in a year (JCF-SHOP-YYYY-NNNN). Taken with
    an UPDATE inside a transaction, so two orders never share a number."""

    year = models.PositiveSmallIntegerField(unique=True)
    last = models.PositiveIntegerField(default=0)

    def __str__(self):
        return f'{self.year}: {self.last}'


class ShopReceiptCounter(models.Model):
    """Sales receipts, SR-YYYY-NNNNN: a sequence of their own, separate from
    donation (DR-) and registration (R-) receipts (D-27, D-306)."""

    year = models.PositiveSmallIntegerField(unique=True)
    last = models.PositiveIntegerField(default=0)

    def __str__(self):
        return f'{self.year}: {self.last}'
