from django.db import models
from django.utils.text import slugify
from phonenumber_field.modelfields import PhoneNumberField


class CauseCategory(models.Model):
    name = models.CharField(max_length=100, unique=True)
    slug = models.SlugField(max_length=100, unique=True)

    class Meta:
        verbose_name_plural = 'cause categories'
        ordering = ['name']

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = slugify(self.name)
        super().save(*args, **kwargs)

    def __str__(self):
        return self.name


class Cause(models.Model):
    class CauseType(models.TextChoices):
        SPECIFIC = 'specific', 'Specific (has a funding goal)'
        ONGOING = 'ongoing', 'Ongoing (no fixed goal)'

    title = models.CharField(max_length=255)
    slug = models.SlugField(max_length=255, unique=True)
    description = models.TextField(help_text='Short summary for listing cards.')
    content = models.TextField(help_text='Full cause details (rich text).')
    image = models.ImageField(upload_to='causes/', blank=True)
    gallery = models.JSONField(default=list, blank=True, help_text='List of additional image paths.')
    type = models.CharField(max_length=10, choices=CauseType.choices, default=CauseType.SPECIFIC,
                            help_text='Specific causes show a progress bar; ongoing causes focus on impact.')
    goal_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0,
                                      help_text='Set to 0 for ongoing causes.')
    currency = models.CharField(max_length=3, default='GHS')
    impact_statement = models.CharField(max_length=255, blank=True,
                                        help_text='Short impact line for ongoing causes (e.g. "Reaching seekers across the world").')
    category = models.ForeignKey(CauseCategory, on_delete=models.SET_NULL, null=True, blank=True, related_name='causes')
    is_active = models.BooleanField(default=True)
    # Give home (18.1) and the amount step (18.4).
    is_featured = models.BooleanField(
        default=False, help_text='Shown large at the top of Give in the app. The newest featured cause wins.')
    suggested_amounts = models.JSONField(
        default=list, blank=True,
        help_text='Amounts offered in the app, e.g. [50, 100, 200, 500, 1000]. Empty = the standard amounts.')
    amount_impacts = models.JSONField(
        default=list, blank=True,
        help_text='What an amount does, e.g. [{"amount": 200, "text": "covers one night\'s bedding for a retreat guest"}].')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = slugify(self.title)
        super().save(*args, **kwargs)

    @property
    def raised_amount(self):
        total = self.donations.filter(status='completed').aggregate(total=models.Sum('amount'))['total']
        return total or 0

    @property
    def donors_count(self):
        return self.donations.filter(status='completed').values('donor_email').distinct().count()

    @property
    def givers_count(self):
        """People who gave (18.3): a linked member counts once however many
        gifts; an unlinked gift counts by its email, or alone without one."""
        done = self.donations.filter(status='completed')
        members = done.exclude(contact=None).values('contact').distinct().count()
        unlinked = done.filter(contact=None)
        by_email = unlinked.exclude(donor_email='').values('donor_email').distinct().count()
        return members + by_email + unlinked.filter(donor_email='').count()

    @property
    def latest_update(self):
        return self.updates.filter(is_published=True).order_by('-posted_at').first()

    @property
    def progress_percent(self):
        if self.goal_amount:
            return min(100, int(self.raised_amount / self.goal_amount * 100))
        return 0

    def __str__(self):
        return self.title


class Donation(models.Model):
    class Method(models.TextChoices):
        CASH = 'cash', 'Cash'
        BANK_TRANSFER = 'bank_transfer', 'Bank Transfer'
        MOBILE_MONEY = 'mobile_money', 'Mobile Money'
        ONLINE = 'online', 'Online (Paystack)'
        OTHER = 'other', 'Other'

    class Status(models.TextChoices):
        PENDING = 'pending', 'Pending'
        COMPLETED = 'completed', 'Completed'
        FAILED = 'failed', 'Failed'
        REFUNDED = 'refunded', 'Refunded'

    cause = models.ForeignKey(Cause, on_delete=models.SET_NULL, null=True, blank=True, related_name='donations',
                              help_text='Leave blank for general donations.')
    contact = models.ForeignKey(
        'members.Contact', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='donations',
        help_text='Linked member, if donated in-app while logged in.',
    )
    donor_name = models.CharField(max_length=255)
    donor_email = models.EmailField(blank=True)
    donor_phone = PhoneNumberField(blank=True)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    currency = models.CharField(max_length=3, default='GHS')
    method = models.CharField(max_length=20, choices=Method.choices)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.COMPLETED)
    reference = models.CharField(max_length=100, blank=True, help_text='Bank or mobile money reference.')
    paystack_reference = models.CharField(max_length=100, blank=True, help_text='Paystack transaction reference.')
    notes = models.TextField(blank=True)
    live_session = models.ForeignKey(
        'activities.LiveSession', on_delete=models.SET_NULL, null=True,
        blank=True, related_name='donations',
        help_text='The live stream the gift was given during, if any.')
    is_anonymous = models.BooleanField(default=False)
    donated_at = models.DateTimeField(help_text='When the donation was made.')
    created_at = models.DateTimeField(auto_now_add=True)
    # Section 18: receipts, how it was paid, monthly gifts, office gifts.
    receipt_number = models.CharField(
        max_length=20, blank=True,
        help_text='DR-YYYY-NNNNN, given once the gift is completed (D-294).')
    payment_channel = models.CharField(
        max_length=20, blank=True, help_text="Paystack's channel: card, mobile_money, bank…")
    card_last4 = models.CharField(max_length=4, blank=True)
    monthly_gift = models.ForeignKey(
        'causes.MonthlyGift', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='donations', help_text='The monthly partnership this gift came from, if any.')
    centre = models.ForeignKey(
        'centres.Centre', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='donations', help_text='Where a cash or bank gift was received.')

    class Meta:
        ordering = ['-donated_at']
        constraints = [
            # One Paystack payment is one donation. Cash and bank gifts have no
            # Paystack reference, so blanks are left out of the rule.
            models.UniqueConstraint(
                fields=['paystack_reference'],
                condition=~models.Q(paystack_reference=''),
                name='unique_donation_paystack_reference',
            ),
            models.UniqueConstraint(
                fields=['receipt_number'],
                condition=~models.Q(receipt_number=''),
                name='unique_donation_receipt_number',
            ),
        ]

    def __str__(self):
        name = 'Anonymous' if self.is_anonymous else self.donor_name
        return f'{name} — {self.currency} {self.amount}'


class CauseUpdate(models.Model):
    """A short progress note on a cause (18.3 "Latest update")."""

    cause = models.ForeignKey(Cause, on_delete=models.CASCADE, related_name='updates')
    body = models.CharField(max_length=500)
    posted_at = models.DateTimeField()
    is_published = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-posted_at']

    def __str__(self):
        return f'{self.cause}: {self.body[:40]}'


class GivingPlan(models.Model):
    """A named monthly amount offered in the app (18.12, D-67): server
    configured, so names, amounts and impact lines change without an app
    release."""

    name = models.CharField(max_length=60)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    currency = models.CharField(max_length=3, default='GHS')
    description = models.CharField(max_length=255, blank=True, help_text='What this amount does each month.')
    order = models.PositiveSmallIntegerField(default=0)
    is_highlighted = models.BooleanField(default=False, help_text='Pre-selected in the app.')
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['order', 'amount']

    def __str__(self):
        return f'{self.name} — {self.currency} {self.amount}/month'


class DonationReceiptCounter(models.Model):
    """The last donation receipt number used in a year (D-294: DR-YYYY-NNNNN,
    its own sequence, separate from registration receipts R-YYYY-NNNNN,
    D-201). Taken with an UPDATE on this row inside a transaction, so two
    gifts never share a number."""

    year = models.PositiveSmallIntegerField(unique=True)
    last = models.PositiveIntegerField(default=0)

    def __str__(self):
        return f'{self.year}: {self.last}'


class MonthlyGift(models.Model):
    """A monthly partnership (18.13–18.16) on a Paystack subscription.

    Card only (D-66): Paystack subscriptions cannot charge mobile money.
    The first gift is an ordinary card payment through the app's checkout;
    its reusable authorization then starts the subscription server-side.
    Each monthly charge is recorded as a Donation linked here, once per
    Paystack reference, with the cause stored on this record.
    """

    class Status(models.TextChoices):
        PENDING = 'pending', 'Waiting for the first gift'
        ACTIVE = 'active', 'Active'
        PAUSED = 'paused', 'Paused'
        CANCELLED = 'cancelled', 'Cancelled'

    contact = models.ForeignKey('members.Contact', on_delete=models.CASCADE, related_name='monthly_gifts')
    plan = models.ForeignKey(GivingPlan, on_delete=models.SET_NULL, null=True, blank=True, related_name='monthly_gifts')
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    currency = models.CharField(max_length=3, default='GHS')
    cause = models.ForeignKey(Cause, on_delete=models.SET_NULL, null=True, blank=True,
                              related_name='monthly_gifts', help_text='Blank = where it is needed most.')
    day_of_month = models.PositiveSmallIntegerField(help_text='1–28.')
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.PENDING)

    setup_reference = models.CharField(max_length=100, unique=True,
                                       help_text='Paystack reference of the first (card) gift.')
    paystack_customer_code = models.CharField(max_length=60, blank=True)
    paystack_authorization_code = models.CharField(max_length=60, blank=True)
    paystack_plan_code = models.CharField(max_length=60, blank=True)
    paystack_subscription_code = models.CharField(max_length=60, blank=True, db_index=True)
    paystack_email_token = models.CharField(max_length=60, blank=True)
    card_brand = models.CharField(max_length=30, blank=True)
    card_last4 = models.CharField(max_length=4, blank=True)

    next_charge_date = models.DateField(null=True, blank=True)
    paused_until = models.DateField(null=True, blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancel_reason = models.CharField(max_length=30, blank=True)
    last_failed_at = models.DateTimeField(null=True, blank=True)
    failed_count = models.PositiveSmallIntegerField(default=0)
    setup_error = models.CharField(max_length=255, blank=True,
                                   help_text='Why the subscription could not be started, for staff.')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.contact} — {self.currency} {self.amount}/month ({self.status})'


class PaystackPlan(models.Model):
    """The Paystack plan used for one monthly amount. Plans are shared by
    every partner giving that amount and never edited, so changing one
    partner's amount moves them to another plan instead (D-297)."""

    amount = models.DecimalField(max_digits=12, decimal_places=2, unique=True)
    plan_code = models.CharField(max_length=60)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f'GHS {self.amount}/month: {self.plan_code}'
