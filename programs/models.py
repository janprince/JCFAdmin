"""
Generalized "Programs" domain.

A Program is any event/offering members or the public can register for (the
annual retreat is one members-only Program). Admins author a new Program each
year with a dynamic registration form (`form_schema`), optional accommodation
tiers, and cost line items — no hardcoded fees/dates in code.
"""
import math
from datetime import timedelta
from decimal import Decimal

from django.db import models
from django.utils import timezone
from django.utils.text import slugify

# D-15: an unpaid registration holds its seats and rooms for 24 hours.
HOLD_DURATION = timedelta(hours=24)


AGE_GROUPS = ('adult', 'teen', 'child')


def normalize_people(quantity=1, participants=None):
    """[{age_group, options: set of ids}] for pricing: one per participant
    (an unknown age group counts as adult), or [quantity] adults."""
    if participants:
        people = []
        for data in participants:
            data = data if isinstance(data, dict) else {}
            age_group = data.get('age_group')
            raw = data.get('options') or []
            options = set()
            for value in raw if isinstance(raw, (list, tuple)) else []:
                try:
                    options.add(int(value))
                except (TypeError, ValueError):
                    continue
            people.append({
                'age_group': age_group if age_group in AGE_GROUPS else 'adult',
                'options': options,
            })
        return people
    return [{'age_group': 'adult', 'options': set()} for _ in range(max(1, int(quantity or 1)))]


class Program(models.Model):
    class Audience(models.TextChoices):
        # Three tiers, matching who may open what:
        #   public   — everyone, signed in or not
        #   members  — signed-in members and students
        #   students — private; students only
        PUBLIC = 'public', 'Public (everyone)'
        MEMBERS = 'members', 'Members & students'
        STUDENTS = 'students', 'Private (students only)'

    class Type(models.TextChoices):
        # The app's type chips (design 7.1/7.2/7.4, D-215). "Online" is not
        # a type: it is `is_online`, so an online course is still a course.
        RETREAT = 'retreat', 'Retreat'
        COURSE = 'course', 'Course'
        WORKSHOP = 'workshop', 'Workshop'
        GATHERING = 'gathering', 'Gathering'

    title = models.CharField(max_length=255)
    slug = models.SlugField(max_length=255, unique=True, blank=True)
    year = models.PositiveIntegerField(help_text='Edition year, used in the registration reference.')
    description = models.TextField(blank=True)
    audience = models.CharField(max_length=10, choices=Audience.choices, default=Audience.PUBLIC)
    program_type = models.CharField(
        max_length=12, choices=Type.choices, default=Type.RETREAT,
        help_text='The type chip the app files it under.')
    summary = models.CharField(
        max_length=300, blank=True,
        help_text='One or two sentences for the programme page and search.')
    whats_included = models.JSONField(
        default=list, blank=True,
        help_text='What the price includes, one short line each (e.g. "Meals", "Materials").')
    is_featured = models.BooleanField(
        default=False, help_text='Lead the Programs tab with this programme (the newest featured one wins).')
    centre = models.ForeignKey(
        'centres.Centre', on_delete=models.SET_NULL, null=True, blank=True, related_name='programs',
        help_text='The hosting centre. Blank = foundation-wide.')
    is_online = models.BooleanField(default=False, help_text='Held online (with or without a venue).')
    online_link = models.URLField(
        blank=True, help_text='Joining link. Only sent to people with a confirmed registration.')

    starts_on = models.DateField(null=True, blank=True)
    ends_on = models.DateField(null=True, blank=True)
    # `venue` is the venue's name (the app shows it as `venue_name`, D-206).
    venue = models.CharField(max_length=255, blank=True)
    location = models.CharField(max_length=255, blank=True)
    venue_address = models.CharField(
        max_length=255, blank=True,
        help_text='Street address shown under the venue and used for directions.')
    latitude = models.DecimalField(
        max_digits=9, decimal_places=6, null=True, blank=True,
        help_text='For the Directions button (optional; the address is used without it).')
    longitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    image = models.ImageField(upload_to='programs/', blank=True)

    registration_opens_at = models.DateTimeField(null=True, blank=True)
    registration_closes_at = models.DateTimeField(null=True, blank=True)
    capacity = models.PositiveIntegerField(
        null=True, blank=True,
        help_text='Max people (confirmed plus unpaid holds). Blank = unlimited.')
    max_people_per_registration = models.PositiveSmallIntegerField(
        default=6, help_text='Most people one registration may include (D-198).')
    free_cancellation_until = models.DateTimeField(
        null=True, blank=True,
        help_text='Members may cancel a paid place in the app until this moment. '
                  'After it (or when blank) they are asked to contact their centre (D-12).')

    requires_payment = models.BooleanField(default=False)
    currency = models.CharField(max_length=3, default='GHS')

    # Dynamic registration form: a list of field definitions, e.g.
    # [{"name": "emergency_contact", "label": "Emergency contact", "type": "text", "required": true}]
    # Types: text, textarea, number, email, phone, yes_no, choice (with
    # "options": [...]). "per_person": true asks it of every participant;
    # "prefill" names a contact field (D-226). See programs/form_schema.py.
    form_schema = models.JSONField(default=list, blank=True)

    # What people agree to on the review step (7.16, D-225).
    guidelines_text = models.TextField(
        blank=True, help_text='The programme guidelines people agree to before paying.')
    cancellation_policy_text = models.TextField(
        blank=True,
        help_text='The cancellation policy people agree to. Blank = the standard wording '
                  '(free cancellation until the date above, then through the centre).')

    # Shown on the confirmation (7.22) and the registration (7.28).
    before_you_go = models.TextField(
        blank=True,
        help_text='What to bring and how to get there, shown once a place is confirmed '
                  '(e.g. "Bring a shawl and a water bottle. The shuttle leaves at 6:00 AM.").')

    is_published = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-year', 'title']

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = slugify(f'{self.title}-{self.year}')
        super().save(*args, **kwargs)

    def price_lines(self, quantity=1, tier=None, participants=None) -> list:
        """The priced lines of a registration — the one computation the
        quote (7.15) and the register endpoint share, so they never drift.

        [participants] is a list of {age_group, options: [cost line ids]}
        (D-204, D-220); without it, [quantity] adults with no options.
        Lines: [{kind, id, label, unit_amount, quantity, amount}] with
        amounts as strings; the room line adds `rooms` (D-200, D-222).

        - A required fee: flat once, or per person for every participant
          whose age group it applies to (D-13, D-221).
        - An optional add-on: per person for each participant who chose it,
          or flat once when anyone chose it.
        - The tier: price per person × people; rooms = ceil(people / beds).
        """
        people = normalize_people(quantity, participants)
        lines = []
        for item in self.cost_line_items.all():
            if not item.is_active:
                continue
            applies = [p for p in people if item.applies_to(p['age_group'])]
            if item.is_optional:
                applies = [p for p in applies if item.id in p['options']]
                if not applies:
                    continue
            per_person = item.unit == CostLineItem.Unit.PER_PERSON
            if per_person and not applies:
                continue
            count = len(applies) if per_person else 1
            lines.append({
                'kind': 'option' if item.is_optional else 'fee',
                'id': item.id, 'label': item.label, 'unit_amount': str(item.amount),
                'quantity': count, 'amount': str(item.amount * count),
            })
        if tier is not None:
            count = len(people)
            lines.append({
                'kind': 'room', 'id': tier.id, 'label': tier.name,
                'unit_amount': str(tier.price_per_person), 'quantity': count,
                'rooms': tier.rooms_needed(count),
                'amount': str(tier.price_per_person * count),
            })
        return lines

    def compute_amount(self, quantity=1, tier=None, participants=None) -> Decimal:
        """Server-side price: the sum of `price_lines`."""
        return sum(
            (Decimal(line['amount']) for line in self.price_lines(quantity, tier, participants)),
            Decimal('0'),
        )

    def from_price(self):
        """The lowest total for one adult (D-216): every active required fee,
        plus the cheapest tier with rooms left (the cheapest of all when
        every tier is sold out). Reads `.all()` so a prefetch is used."""
        total = sum((item.amount for item in self.cost_line_items.all()
                     if item.is_active and not item.is_optional and item.applies_to('adult')),
                    Decimal('0'))
        tiers = [t for t in self.accommodation_tiers.all() if t.is_active]
        open_tiers = [t for t in tiers if not t.is_sold_out] or tiers
        if open_tiers:
            total += min(t.price_per_person for t in open_tiers)
        return total

    def price_varies(self) -> bool:
        """More than one active tier: the app says "from"."""
        return len([t for t in self.accommodation_tiers.all() if t.is_active]) > 1

    def __str__(self):
        return f'{self.title} ({self.year})'


class AccommodationTier(models.Model):
    program = models.ForeignKey(Program, on_delete=models.CASCADE, related_name='accommodation_tiers')
    name = models.CharField(max_length=255)
    description = models.TextField(blank=True)
    photo = models.ImageField(upload_to='programs/tiers/', blank=True,
                              help_text='Shown on the room card (7.13).')
    price_per_person = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    total_rooms = models.PositiveIntegerField(default=0, help_text='0 = unlimited.')
    beds_per_room = models.PositiveSmallIntegerField(
        default=1, help_text='People sharing one room. A registration takes ceil(people / beds) rooms.')
    # Rooms counted against total_rooms: those of confirmed registrations,
    # and those held by unpaid registrations until they expire (D-15).
    rooms_confirmed = models.PositiveIntegerField(default=0)
    rooms_held = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)
    order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['order', 'id']

    def rooms_needed(self, people) -> int:
        """Rooms a group of [people] takes (D-200: the server reserves the
        count; staff assign actual rooms at check-in)."""
        return math.ceil(max(1, int(people or 1)) / max(1, self.beds_per_room))

    @property
    def rooms_available(self):
        return max(0, self.total_rooms - self.rooms_confirmed - self.rooms_held)

    @property
    def is_sold_out(self):
        return self.total_rooms > 0 and self.rooms_confirmed + self.rooms_held >= self.total_rooms

    def has_rooms_for(self, people) -> bool:
        """Enough rooms left for a group of [people] (0 total = unlimited)."""
        return self.total_rooms == 0 or self.rooms_available >= self.rooms_needed(people)

    def __str__(self):
        return f'{self.name} — {self.program.title}'


class CostLineItem(models.Model):
    class Unit(models.TextChoices):
        FLAT = 'flat', 'Flat (once per registration)'
        PER_PERSON = 'per_person', 'Per person'

    program = models.ForeignKey(Program, on_delete=models.CASCADE, related_name='cost_line_items')
    label = models.CharField(max_length=255)
    amount = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    unit = models.CharField(max_length=12, choices=Unit.choices, default=Unit.FLAT)
    # Optional add-ons (7.12, D-204, D-220): chosen per participant, e.g. the
    # shuttle. Required fees are charged to everyone they apply to.
    is_optional = models.BooleanField(
        default=False, help_text='An add-on each participant may choose (e.g. a shuttle).')
    description = models.CharField(
        max_length=255, blank=True, help_text='One line under the add-on, e.g. "Sat 6:00 AM from Accra".')
    # Age groups the line applies to (D-13, D-221). Empty = everyone.
    age_groups = models.JSONField(
        default=list, blank=True,
        help_text='Age groups charged (adult, teen, child). Empty = everyone.')
    is_active = models.BooleanField(default=True)
    order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['order', 'id']

    def applies_to(self, age_group) -> bool:
        return not self.age_groups or age_group in self.age_groups

    def __str__(self):
        return f'{self.label}: {self.amount} ({self.unit})'


class Registration(models.Model):
    class Status(models.TextChoices):
        PENDING = 'pending', 'Pending payment'
        CONFIRMED = 'confirmed', 'Confirmed'
        CANCELLED = 'cancelled', 'Cancelled'
        EXPIRED = 'expired', 'Expired (unpaid)'

    class PaymentIssue(models.TextChoices):
        NONE = '', 'None'
        PAID_AFTER_EXPIRY = 'paid_after_expiry', 'Paid after the hold expired; no place left'
        PAID_AFTER_CANCEL = 'paid_after_cancel', 'Paid after it was cancelled'
        REFUND_DUE = 'refund_due', 'Cancelled after paying; refund through the centre'

    program = models.ForeignKey(Program, on_delete=models.CASCADE, related_name='registrations')
    contact = models.ForeignKey('members.Contact', on_delete=models.CASCADE, related_name='registrations')
    reference = models.CharField(max_length=40, unique=True, blank=True)

    quantity = models.PositiveSmallIntegerField(default=1, help_text='Number of people in this registration.')
    accommodation_tier = models.ForeignKey(
        AccommodationTier, on_delete=models.SET_NULL, null=True, blank=True, related_name='registrations'
    )
    answers = models.JSONField(default=dict, blank=True, help_text='Responses to the program form_schema.')

    amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    currency = models.CharField(max_length=3, default='GHS')
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    paystack_reference = models.CharField(max_length=100, blank=True)
    qr = models.ImageField(upload_to='programs/qr/', blank=True)

    # Snapshot of the priced lines at registration (the receipt's lines).
    price_lines = models.JSONField(default=list, blank=True)
    # Rooms this registration counts on its tier: held while pending,
    # confirmed once confirmed, 0 once released (expired/cancelled).
    rooms_reserved = models.PositiveSmallIntegerField(default=0)
    expires_at = models.DateTimeField(
        null=True, blank=True, help_text='An unpaid registration is released at this moment (D-15).')

    # The payment, from the Paystack transaction (verify or webhook).
    paid_at = models.DateTimeField(null=True, blank=True)
    amount_paid = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    payment_channel = models.CharField(max_length=30, blank=True, help_text='card, mobile_money, bank, ...')
    payment_brand = models.CharField(max_length=40, blank=True, help_text='Card brand or mobile-money network.')
    card_last4 = models.CharField(
        max_length=4, blank=True, help_text='Last digits of the card or mobile-money number.')
    receipt_number = models.CharField(max_length=20, unique=True, null=True, blank=True)
    payment_issue = models.CharField(
        max_length=20, choices=PaymentIssue.choices, blank=True, default='',
        help_text='Set when a payment needs staff follow-up.')

    # The in-app checkout (7.17–7.21). The method the member chose for the
    # current Paystack reference, and why the last attempt failed (Paystack's
    # status and gateway_response); both are cleared when a new attempt starts.
    payment_method_requested = models.CharField(
        max_length=20, blank=True, help_text='mobile_money or card, as chosen in the app.')
    payment_failure_status = models.CharField(
        max_length=20, blank=True, help_text="Paystack's status for the last unsuccessful attempt.")
    payment_failure_reason = models.CharField(
        max_length=255, blank=True, help_text="Paystack's gateway response for the last unsuccessful attempt.")
    # The status endpoint asks Paystack at most once per interval (D-232).
    payment_checked_at = models.DateTimeField(null=True, blank=True)
    # The "your place is confirmed" notice went out (sent once, D-233).
    confirmation_notified_at = models.DateTimeField(null=True, blank=True)

    # When the booker agreed to the guidelines and cancellation policy (D-225).
    consented_at = models.DateTimeField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']

    @property
    def hold_active(self):
        """An unpaid registration still holding its seats and rooms."""
        return (self.status == self.Status.PENDING and self.expires_at is not None
                and self.expires_at > timezone.now())

    @property
    def is_paid(self):
        return self.paid_at is not None

    def assign_reference(self):
        """JCF-{year}-{5-digit id} — set after the first save."""
        if not self.reference and self.pk:
            self.reference = f'JCF-{self.program.year}-{self.pk:05d}'
            self.save(update_fields=['reference'])
        return self.reference

    def __str__(self):
        return self.reference or f'Registration #{self.pk}'


class Participant(models.Model):
    """One person in a registration. The booker is participant 1, filled
    from their contact record; each person has their own QR code (7.23):
    the code `JCF-2026-00142-2` is the QR payload. The booker holds every
    card (D-199)."""

    class AgeGroup(models.TextChoices):
        ADULT = 'adult', 'Adult'
        TEEN = 'teen', 'Teen (13–17)'
        CHILD = 'child', 'Child (under 13)'

    registration = models.ForeignKey(Registration, on_delete=models.CASCADE, related_name='participants')
    position = models.PositiveSmallIntegerField()
    full_name = models.CharField(max_length=255)
    age_group = models.CharField(max_length=10, choices=AgeGroup.choices, default=AgeGroup.ADULT)
    relationship = models.CharField(max_length=40, blank=True, help_text='To the booker: self, spouse, child, friend…')
    phone = models.CharField(max_length=40, blank=True)
    email = models.EmailField(blank=True)
    answers = models.JSONField(default=dict, blank=True)
    # Per-person add-ons such as the shuttle (D-204), as labels (the QR
    # cards show them) and as the cost line ids chosen (D-220).
    addons = models.JSONField(default=list, blank=True)
    option_ids = models.JSONField(default=list, blank=True)
    code = models.CharField(max_length=50, unique=True)
    checked_in_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['registration', 'position']
        constraints = [
            models.UniqueConstraint(fields=['registration', 'position'], name='unique_participant_position'),
        ]

    def __str__(self):
        return f'{self.code} {self.full_name}'


class ProgramSession(models.Model):
    """One item of the programme's schedule (7.7, D-227)."""

    program = models.ForeignKey(Program, on_delete=models.CASCADE, related_name='sessions')
    date = models.DateField()
    start_time = models.TimeField()
    end_time = models.TimeField(null=True, blank=True)
    title = models.CharField(max_length=255)
    leader = models.CharField(max_length=255, blank=True, help_text='Who leads it, e.g. "Dr. Baffour Jan".')
    location = models.CharField(max_length=255, blank=True, help_text='Where, e.g. "Main hall".')
    order = models.PositiveIntegerField(default=0, help_text='Breaks ties between sessions at the same time.')

    class Meta:
        ordering = ['date', 'start_time', 'order', 'id']

    def __str__(self):
        return f'{self.date} {self.start_time:%H:%M} {self.title}'


class TierWaitlist(models.Model):
    """A member waiting for a room of a sold-out tier (7.14, D-224). They
    are told once, in the inbox (and by push when possible), when rooms of
    the tier are released."""

    tier = models.ForeignKey(AccommodationTier, on_delete=models.CASCADE, related_name='waitlist')
    contact = models.ForeignKey('members.Contact', on_delete=models.CASCADE, related_name='tier_waitlists')
    people = models.PositiveSmallIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)
    notified_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['created_at', 'id']
        constraints = [
            models.UniqueConstraint(fields=['tier', 'contact'], name='unique_tier_waitlist_contact'),
        ]

    def __str__(self):
        return f'{self.contact} waiting for {self.tier}'


class ReceiptCounter(models.Model):
    """The last receipt number used in a year (D-201: R-YYYY-NNNNN, its own
    sequence, separate from donations). Taken with an UPDATE on this row
    inside the paying transaction, so two payments never share a number."""

    year = models.PositiveSmallIntegerField(unique=True)
    last = models.PositiveIntegerField(default=0)

    def __str__(self):
        return f'{self.year}: {self.last}'
