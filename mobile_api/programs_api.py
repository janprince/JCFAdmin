"""
Mobile programs API: list/detail (audience-gated), register (dynamic pricing,
seats and rooms held for 24 hours), verify payment, and my registrations
(designs 7.23–7.28), and the in-app checkout (7.17–7.22): initialize with
a `channel`, a polled `status/`, and the public `payments/return/` page the
checkout's web view closes on.

Seats, rooms, holds, expiry and cancelling live in programs/services.py.
Refusals carry a `code` the app reads: `full`, `rooms_sold_out`,
`too_many_people`, `expired`, `cancelled`, `confirmed` (paying again),
`contact_centre`, and from the
registration wizard (7.7–7.16) `closed`, `not_open`, `consent_required`,
`invalid` (with `fields` / `participants` errors) and `invalid_options`.
"""
from collections import OrderedDict
from datetime import timedelta
import logging

from django.db.models import Count, F, Q, Sum
from django.db.models.functions import Coalesce
from django.http import HttpResponse
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from rest_framework import generics, serializers, status
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from django.conf import settings
from causes.paystack import CHANNELS, initialize_transaction, verify_transaction
from causes.models import Donation
from causes.services import confirm_registration_payment, metadata_value
from programs import form_schema, receipts
from programs import services as registrations
from programs.models import (
    AGE_GROUPS, AccommodationTier, CostLineItem, Program, Registration, TierWaitlist,
)
from programs.services import ConfirmationRefused, confirm_registration
from . import tiers
from .authentication import IsSignedIn, MobileTokenAuthentication

logger = logging.getLogger(__name__)

REFUSALS = {
    'full': gettext_lazy('This programme is full.'),
    'rooms_sold_out': gettext_lazy('The selected accommodation is sold out.'),
    'too_many_people': gettext_lazy('Too many people for one registration.'),
    'cancelled': gettext_lazy('This registration was cancelled.'),
    'confirmed': gettext_lazy('This registration is already confirmed.'),
    'closed': gettext_lazy('Registration has closed.'),
    'not_open': gettext_lazy('Registration is not open yet.'),
    'consent_required': gettext_lazy('Please agree to the guidelines and the cancellation policy.'),
    'invalid': gettext_lazy('Some answers need another look.'),
    'invalid_options': gettext_lazy('An option you chose is no longer offered.'),
}


def refusal(code, http_status=status.HTTP_409_CONFLICT, detail=None):
    return Response({'code': code, 'detail': detail or REFUSALS.get(code, code)}, status=http_status)


def is_eligible(contact, program) -> bool:
    return tiers.may_open(program.audience, contact)


def allowed_audiences(contact):
    return set(tiers.attendable_audiences(contact))


def _iso(value):
    return value.isoformat() if value else None


# --- Serializers ---

class AccommodationTierSerializer(serializers.ModelSerializer):
    """A room type (7.13, 7.14). `on_waitlist` is the caller's (context
    `waitlisted_tier_ids`)."""

    photo_url = serializers.SerializerMethodField()
    on_waitlist = serializers.SerializerMethodField()

    class Meta:
        model = AccommodationTier
        fields = ['id', 'name', 'description', 'price_per_person', 'beds_per_room',
                  'rooms_available', 'is_sold_out', 'total_rooms', 'photo_url', 'on_waitlist']

    def get_photo_url(self, obj):
        return obj.photo.url if obj.photo else ''

    def get_on_waitlist(self, obj):
        return obj.id in self.context.get('waitlisted_tier_ids', ())


class CostLineItemSerializer(serializers.ModelSerializer):
    class Meta:
        model = CostLineItem
        fields = ['id', 'label', 'amount', 'unit', 'is_optional', 'description', 'age_groups']


def program_state(program, *, registered=False, now=None, today=None, seats=None):
    """The badge on a card and the bottom bar of the detail (7.1–7.6):
    `registered` (the caller has a live registration), `closed` (the window
    has shut or the programme has ended), `opening_soon`, `full` or `open`."""
    now = now or timezone.now()
    today = today or timezone.localdate()
    if registered:
        return 'registered'
    end = program.ends_on or program.starts_on
    if (program.registration_closes_at and now > program.registration_closes_at) or (end and end < today):
        return 'closed'
    if program.registration_opens_at and now < program.registration_opens_at:
        return 'opening_soon'
    if seats is None:
        seats = registrations.seats_left(program, now=now)
    if seats == 0:
        return 'full'
    return 'open'


def live_registration_q(now=None):
    """Registrations that count as "registered": confirmed, or unpaid and
    still inside the 24-hour hold."""
    now = now or timezone.now()
    return (Q(status=Registration.Status.CONFIRMED)
            | Q(status=Registration.Status.PENDING, expires_at__gt=now))


def seats_taken_expression(now):
    """Seats taken, as a queryset annotation (the list's one-query version
    of services.seats_taken)."""
    return Coalesce(Sum('registrations__quantity', filter=(
        Q(registrations__status=Registration.Status.CONFIRMED)
        | Q(registrations__status=Registration.Status.PENDING, registrations__expires_at__gt=now)
    )), 0)


class ProgramListSerializer(serializers.ModelSerializer):
    """A card in the lists (7.1, 7.3, 7.5). The caller's state comes from the
    context: `registered_ids` (programme ids with a live registration of
    theirs) and `contact`."""

    image_url = serializers.SerializerMethodField()
    venue_name = serializers.CharField(source='venue', read_only=True)
    type = serializers.CharField(source='program_type', read_only=True)
    centre = serializers.SerializerMethodField()
    from_price = serializers.SerializerMethodField()
    price_varies = serializers.SerializerMethodField()
    state = serializers.SerializerMethodField()
    places_left = serializers.SerializerMethodField()
    eligible = serializers.SerializerMethodField()

    class Meta:
        model = Program
        fields = [
            'id', 'slug', 'title', 'year', 'audience', 'starts_on', 'ends_on',
            'venue', 'venue_name', 'venue_address', 'location', 'image_url',
            'requires_payment', 'currency',
            'type', 'summary', 'centre', 'is_online', 'is_featured',
            'from_price', 'price_varies', 'state', 'places_left', 'capacity',
            'registration_opens_at', 'registration_closes_at', 'eligible',
        ]

    def get_image_url(self, obj):
        return obj.image.url if obj.image else ''

    def get_centre(self, obj):
        c = obj.centre
        return {'id': c.id, 'slug': c.slug, 'name': c.name, 'city': c.location} if c else None

    def get_from_price(self, obj):
        return str(obj.from_price())

    def get_price_varies(self, obj):
        return obj.price_varies()

    def _seats(self, obj):
        if not obj.capacity:
            return None
        taken = getattr(obj, 'seats_taken_now', None)
        if taken is None:
            return registrations.seats_left(obj)
        return max(0, obj.capacity - taken)

    def get_places_left(self, obj):
        return self._seats(obj)

    def get_state(self, obj):
        registered = obj.id in self.context.get('registered_ids', ())
        return program_state(obj, registered=registered, seats=self._seats(obj))

    def get_eligible(self, obj):
        return is_eligible(self.context.get('contact'), obj)


class ProgramDetailSerializer(ProgramListSerializer):
    accommodation_tiers = serializers.SerializerMethodField()
    cost_line_items = serializers.SerializerMethodField()
    registration_open = serializers.SerializerMethodField()
    seats_left = serializers.SerializerMethodField()
    is_full = serializers.SerializerMethodField()
    session_count = serializers.SerializerMethodField()

    class Meta(ProgramListSerializer.Meta):
        fields = ProgramListSerializer.Meta.fields + [
            'description', 'form_schema', 'seats_left', 'is_full',
            'max_people_per_registration', 'free_cancellation_until',
            'latitude', 'longitude', 'whats_included',
            'registration_open', 'accommodation_tiers', 'cost_line_items',
            'guidelines_text', 'cancellation_policy_text', 'session_count',
            'before_you_go',
        ]

    def get_accommodation_tiers(self, obj):
        qs = obj.accommodation_tiers.filter(is_active=True)
        return AccommodationTierSerializer(qs, many=True, context=self.context).data

    def get_session_count(self, obj):
        return obj.sessions.count()

    def get_cost_line_items(self, obj):
        qs = obj.cost_line_items.filter(is_active=True)
        return CostLineItemSerializer(qs, many=True).data

    def get_registration_open(self, obj):
        now = timezone.now()
        if obj.registration_opens_at and now < obj.registration_opens_at:
            return False
        if obj.registration_closes_at and now > obj.registration_closes_at:
            return False
        return True

    def get_seats_left(self, obj):
        return registrations.seats_left(obj)

    def get_is_full(self, obj):
        return registrations.seats_left(obj) == 0


class RegistrationSerializer(serializers.ModelSerializer):
    """The registration as older app versions read it (plus a few fields)."""

    program_title = serializers.CharField(source='program.title', read_only=True)
    program_slug = serializers.CharField(source='program.slug', read_only=True)
    qr_url = serializers.SerializerMethodField()

    class Meta:
        model = Registration
        fields = [
            'id', 'reference', 'program', 'program_slug', 'program_title',
            'quantity', 'accommodation_tier', 'answers', 'amount', 'currency',
            'status', 'qr_url', 'created_at', 'confirmed_at', 'expires_at',
            'receipt_number',
        ]

    def get_qr_url(self, obj):
        return obj.qr.url if obj.qr else ''


def _program_json(program):
    return {
        'id': program.id,
        'slug': program.slug,
        'title': program.title,
        'starts_on': _iso(program.starts_on),
        'ends_on': _iso(program.ends_on),
        'venue_name': program.venue,
        'venue_address': program.venue_address,
        'location': program.location,
        'latitude': str(program.latitude) if program.latitude is not None else None,
        'longitude': str(program.longitude) if program.longitude is not None else None,
        'image_url': program.image.url if program.image else '',
        'free_cancellation_until': _iso(program.free_cancellation_until),
        'before_you_go': program.before_you_go,
    }


def registration_summary_json(registration):
    """One row of My registrations (7.25–7.27)."""
    tier = registration.accommodation_tier
    return {
        'id': registration.id,
        'reference': registration.reference,
        'status': registration.status,
        'program': _program_json(registration.program),
        'quantity': registration.quantity,
        'amount': str(registration.amount),
        'currency': registration.currency,
        'tier_name': tier.name if tier else '',
        'expires_at': _iso(registration.expires_at),
        'created_at': _iso(registration.created_at),
        'confirmed_at': _iso(registration.confirmed_at),
        'receipt_number': registration.receipt_number or '',
        # Someone in it was checked in at the gate ("Attended" on 7.27).
        'attended': registration.participants.filter(checked_in_at__isnull=False).exists(),
    }


def registration_detail_json(registration):
    """Registration detail (7.28), the QR cards (7.23) and the receipt (7.24)."""
    data = registration_summary_json(registration)
    tier = registration.accommodation_tier
    data.update({
        'participants': [
            {
                'position': p.position,
                'full_name': p.full_name,
                'age_group': p.age_group,
                'relationship': p.relationship,
                'code': p.code,
                'addons': p.addons or [],
                'checked_in_at': _iso(p.checked_in_at),
            }
            for p in registration.participants.all()
        ],
        'rooms': {
            'tier_name': tier.name,
            'beds_per_room': tier.beds_per_room,
            'count': registration.rooms_reserved or tier.rooms_needed(registration.quantity),
        } if tier else None,
        'price_lines': receipts.receipt_lines(registration),
        'payment': {
            'paid_at': _iso(registration.paid_at),
            'amount_paid': str(registration.amount_paid) if registration.amount_paid is not None else None,
            'channel': registration.payment_channel,
            'brand': registration.payment_brand,
            'last4': registration.card_last4,
            'method': receipts.payment_method(registration),
        } if registration.is_paid else None,
        'receipt': {
            'number': registration.receipt_number,
            'pdf_path': f'registrations/{registration.reference}/receipt.pdf',
        } if registration.receipt_number else None,
        'cancel_rule': registrations.cancel_rule(registration),
        'qr_url': registration.qr.url if registration.qr else '',
    })
    return data


# --- Views ---

def _truthy(value):
    return str(value or '').strip().lower() in ('1', 'true', 'yes', 'on')


def _date(value):
    try:
        return parse_date(str(value or '').strip()) if value else None
    except ValueError:
        return None


def _csv(value):
    return [v.strip() for v in str(value or '').split(',') if v.strip()]


def visible_program_audiences(contact):
    """What the lists show (D-217): what the caller may attend, and for a
    signed-in member the students-only programmes too, marked not eligible
    (they have a path to them, as with private teachings). A guest is not
    told gated programmes exist."""
    audiences = set(tiers.attendable_audiences(contact))
    if tiers.has_path_to_private(contact):
        audiences.add(tiers.STUDENTS)
    return audiences


def filter_programs(qs, params, contact, today=None):
    """The filters of `programs/` and `programs/facets/` (7.2–7.5).

    type        retreat,course,workshop,gathering (comma-separated)
    centre      centre ids or slugs (comma-separated)
    city        centre cities or programme locations (comma-separated)
    online      true: online only; false: in person only
    include_online  with centre/city: online programmes as well (7.2)
    from, to    YYYY-MM-DD; programmes running at any time in the range
    cost        free | paid
    eligible_only   only programmes the caller may register for and whose
                registration has not closed
    featured    true: featured only
    q           title, summary, description, venue, location, centre
    include_past    true: also programmes that have ended (default: not)
    """
    today = today or timezone.localdate()
    now = timezone.now()

    types = [t for t in _csv(params.get('type')) if t in Program.Type.values]
    if types:
        qs = qs.filter(program_type__in=types)

    place = Q()
    centres = _csv(params.get('centre'))
    if centres:
        ids = [int(c) for c in centres if c.isdigit()]
        slugs = [c for c in centres if not c.isdigit()]
        place |= Q(centre_id__in=ids) | Q(centre__slug__in=slugs)
    for city in _csv(params.get('city')):
        place |= Q(centre__location__iexact=city) | Q(location__iexact=city)
    if place:
        if _truthy(params.get('include_online')):
            place |= Q(is_online=True)
        qs = qs.filter(place)

    online = str(params.get('online') or '').strip().lower()
    if online in ('1', 'true', 'yes'):
        qs = qs.filter(is_online=True)
    elif online in ('0', 'false', 'no'):
        qs = qs.filter(is_online=False)

    date_from = _date(params.get('from'))
    date_to = _date(params.get('to'))
    if date_from:
        qs = qs.filter(Q(ends_on__gte=date_from) | Q(ends_on__isnull=True, starts_on__gte=date_from))
    if date_to:
        qs = qs.filter(starts_on__lte=date_to)

    cost = str(params.get('cost') or '').strip().lower()
    if cost == 'free':
        qs = qs.filter(requires_payment=False)
    elif cost == 'paid':
        qs = qs.filter(requires_payment=True)

    if _truthy(params.get('eligible_only')):
        qs = qs.filter(audience__in=tiers.attendable_audiences(contact)).exclude(
            registration_closes_at__lt=now)

    if _truthy(params.get('featured')):
        qs = qs.filter(is_featured=True)

    q = str(params.get('q') or '').strip()
    if q:
        qs = qs.filter(
            Q(title__icontains=q) | Q(summary__icontains=q) | Q(description__icontains=q)
            | Q(venue__icontains=q) | Q(location__icontains=q) | Q(centre__name__icontains=q)
            | Q(centre__location__icontains=q))

    if not _truthy(params.get('include_past')):
        qs = qs.filter(
            Q(ends_on__gte=today) | Q(ends_on__isnull=True, starts_on__gte=today)
            | Q(ends_on__isnull=True, starts_on__isnull=True))
    return qs


def _registered_ids(contact):
    if contact is None:
        return set()
    return set(Registration.objects.filter(contact=contact).filter(live_registration_q())
               .values_list('program_id', flat=True))


def _base_programs(contact):
    return (Program.objects.filter(is_published=True, audience__in=visible_program_audiences(contact))
            .select_related('centre'))


class ProgramListView(generics.ListAPIView):
    """GET programs/ — soonest first (no dates last), with the filters of
    `filter_programs`. Featured first with `featured=true`."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [AllowAny]
    serializer_class = ProgramListSerializer

    def _contact(self):
        return self.request.auth.contact if self.request.auth else None

    def get_queryset(self):
        contact = self._contact()
        qs = filter_programs(_base_programs(contact), self.request.query_params, contact)
        return (qs.annotate(seats_taken_now=seats_taken_expression(timezone.now()))
                .prefetch_related('cost_line_items', 'accommodation_tiers')
                .order_by(F('starts_on').asc(nulls_last=True), 'title'))

    def get_serializer_context(self):
        context = super().get_serializer_context()
        contact = self._contact()
        context['contact'] = contact
        context['registered_ids'] = _registered_ids(contact)
        return context


class ProgramFacetsView(APIView):
    """GET programs/facets/ — what the finder and the filter sheet offer
    (7.2, 7.4): types and centre cities with how many upcoming programmes
    the caller can see in each, and how many are online."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [AllowAny]

    def get(self, request):
        contact = request.auth.contact if request.auth else None
        qs = filter_programs(_base_programs(contact), {}, contact)
        type_counts = {row['program_type']: row['n'] for row in
                       qs.values('program_type').annotate(n=Count('id'))}
        types = [{'value': value, 'label': label, 'count': type_counts.get(value, 0)}
                 for value, label in Program.Type.choices]
        cities = {}
        for row in qs.exclude(centre__isnull=True).values('centre__location').annotate(n=Count('id')):
            city = (row['centre__location'] or '').strip()
            if city:
                cities[city] = cities.get(city, 0) + row['n']
        return Response({
            'types': types,
            'cities': [{'value': c, 'label': c, 'count': n} for c, n in sorted(cities.items())],
            'online_count': qs.filter(is_online=True).count(),
            'total': qs.count(),
        })


class ProgramDetailView(generics.RetrieveAPIView):
    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [AllowAny]
    serializer_class = ProgramDetailSerializer
    lookup_field = 'slug'
    queryset = Program.objects.filter(is_published=True).select_related('centre')

    def retrieve(self, request, *args, **kwargs):
        program = self.get_object()
        contact = request.auth.contact if request.auth else None
        eligible = is_eligible(contact, program)
        # A guest is not shown gated programmes; a signed-in member sees a
        # students-only programme with `eligible: false` (D-217).
        if not eligible and not (program.audience in visible_program_audiences(contact)):
            raise PermissionDenied(_('This program is for registered members or students.'))
        # Rooms left must not count holds that have run out.
        registrations.expire_due_registrations(program=program)
        mine = None
        if contact is not None:
            mine = (Registration.objects.filter(program=program, contact=contact)
                    .filter(live_registration_q())
                    .order_by('-created_at').first())
        context = self.get_serializer_context()
        context['contact'] = contact
        context['registered_ids'] = {program.id} if mine else set()
        context['waitlisted_tier_ids'] = set(
            TierWaitlist.objects.filter(contact=contact, tier__program=program)
            .values_list('tier_id', flat=True)) if contact is not None else set()
        data = self.get_serializer(program, context=context).data
        if contact is not None:
            data['my_registration_reference'] = mine.reference if mine else None
            # Step 1 starts from the reader's record (7.8, D-226).
            data['prefill'] = {
                'full_name': contact.full_name,
                'phone': str(contact.phone or ''),
                'email': contact.email or '',
                'answers': form_schema.prefill(program.form_schema, contact),
            }
        # The joining link only once a place is confirmed.
        confirmed = mine is not None and mine.status == Registration.Status.CONFIRMED
        data['online_link'] = program.online_link if (program.is_online and confirmed) else ''
        return Response(data)


def _registrable_program(request, slug):
    """The published programme, if the caller may see it (as the detail)."""
    program = generics.get_object_or_404(Program, slug=slug, is_published=True)
    contact = request.auth.contact if request.auth else None
    if not is_eligible(contact, program) and program.audience not in visible_program_audiences(contact):
        raise PermissionDenied(_('This program is for registered members or students.'))
    return program, contact


def _tier_from(program, data):
    tier_id = data.get('accommodation_tier_id') or data.get('tier_id')
    if not tier_id:
        return None
    tier = AccommodationTier.objects.filter(id=tier_id, program=program, is_active=True).first()
    if tier is None:
        raise ValidationError('Invalid accommodation tier.')
    return tier


def _participants_from(data):
    raw = data.get('participants')
    if not isinstance(raw, list):
        return None
    return [p for p in raw if isinstance(p, dict)] or None


def quote_json(program, quote):
    """The live cost summary (7.15): every line the server charges."""
    return {
        'currency': program.currency,
        'people': quote['people'],
        'rooms': quote['rooms'],
        'lines': quote['lines'],
        'total': str(quote['total']),
    }


class QuoteView(APIView):
    """POST programs/<slug>/quote/ {participants: [{age_group, options}],
    tier_id} -> {currency, people, rooms, lines, total}. The same
    computation as register (services.price_quote): what it shows is what
    is charged."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [AllowAny]

    def post(self, request, slug):
        program, _contact = _registrable_program(request, slug)
        participants = _participants_from(request.data)
        try:
            quantity = int(request.data.get('quantity', 1) or 1)
        except (TypeError, ValueError):
            raise ValidationError('quantity must be a number.')
        people = len(participants) if participants else max(1, quantity)
        if people > (program.max_people_per_registration or 1):
            return refusal('too_many_people', status.HTTP_400_BAD_REQUEST, detail=_(
                'At most %(n)s people per registration.') % {'n': program.max_people_per_registration})
        tier = _tier_from(program, request.data)
        try:
            registrations.validate_options(program, participants)
        except registrations.InvalidOptions:
            return refusal('invalid_options', status.HTTP_400_BAD_REQUEST)
        return Response(quote_json(program, registrations.price_quote(program, people, tier, participants)))


class ScheduleView(APIView):
    """GET programs/<slug>/schedule/ -> {days: [{date, sessions: [...]}]}
    (7.7), grouped by day in time order."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [AllowAny]

    def get(self, request, slug):
        program, _contact = _registrable_program(request, slug)
        return Response({'days': schedule_days(program.sessions.all())})


def schedule_days(sessions):
    days = OrderedDict()
    for session in sessions:
        days.setdefault(session.date, []).append({
            'id': session.id,
            'start_time': session.start_time.strftime('%H:%M'),
            'end_time': session.end_time.strftime('%H:%M') if session.end_time else None,
            'title': session.title,
            'leader': session.leader,
            'location': session.location,
        })
    return [{'date': day.isoformat(), 'sessions': rows} for day, rows in days.items()]


class TierWaitlistView(APIView):
    """POST programs/<slug>/tiers/<id>/waitlist/ {people} joins the waitlist
    of a room type; DELETE leaves it (7.14, D-224)."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsSignedIn]

    def _tier(self, request, slug, tier_id):
        program, contact = _registrable_program(request, slug)
        tier = generics.get_object_or_404(AccommodationTier, pk=tier_id, program=program, is_active=True)
        return tier, contact

    def post(self, request, slug, tier_id):
        tier, contact = self._tier(request, slug, tier_id)
        try:
            people = int(request.data.get('people', 1) or 1)
        except (TypeError, ValueError):
            raise ValidationError('people must be a number.')
        registrations.join_waitlist(tier, contact, people)
        return Response({'tier_id': tier.id, 'on_waitlist': True}, status=status.HTTP_201_CREATED)

    def delete(self, request, slug, tier_id):
        tier, contact = self._tier(request, slug, tier_id)
        registrations.leave_waitlist(tier, contact)
        return Response({'tier_id': tier.id, 'on_waitlist': False})


def _consented(data):
    consent = data.get('consent')
    if not isinstance(consent, dict):
        return False
    return consent.get('guidelines') is True and consent.get('cancellation_policy') is True


def _validate_wizard(program, answers, participants):
    """-> (answers, participants, errors). Programme questions are checked
    on [answers]; per-person questions on each participant's answers
    (D-226); names and age groups on each participant."""
    schema = program.form_schema
    cleaned, field_errors = form_schema.validate_answers(schema, answers, per_person=False)
    person_errors = {}
    out = []
    for index, person in enumerate(participants or []):
        errors = {}
        own, answer_errors = form_schema.validate_answers(schema, person.get('answers'), per_person=True)
        errors.update(answer_errors)
        name = str(person.get('full_name') or '').strip()
        if index > 0 and not name:
            errors['full_name'] = 'required'
        if person.get('age_group') not in (None, '', *AGE_GROUPS):
            errors['age_group'] = 'invalid'
        email = str(person.get('email') or '').strip()
        if email and form_schema.clean_value({'type': 'email'}, email)[1]:
            errors['email'] = 'invalid'
        if errors:
            person_errors[str(index)] = errors
        out.append({**person, 'answers': own})
    if field_errors or person_errors:
        return cleaned, out, {'fields': field_errors, 'participants': person_errors}
    return cleaned, out, None


class RegisterView(APIView):
    """POST programs/<slug>/register/ — the wizard's payload (7.8–7.16):

    {answers, participants: [{full_name, age_group, relationship, phone,
    email, answers, options: [ids]}], accommodation_tier_id (or tier_id),
    consent: {guidelines: true, cancellation_policy: true}}

    Answers are checked against `form_schema` (types, required, choices);
    the price is `services.price_quote`, the same as the quote endpoint."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsSignedIn]

    def post(self, request, slug):
        program = generics.get_object_or_404(Program, slug=slug, is_published=True)
        contact = request.auth.contact

        if not is_eligible(contact, program):
            raise PermissionDenied('You are not eligible to register for this program.')

        # Registration window
        now = timezone.now()
        if program.registration_opens_at and now < program.registration_opens_at:
            return refusal('not_open', status.HTTP_400_BAD_REQUEST)
        end = program.ends_on or program.starts_on
        if ((program.registration_closes_at and now > program.registration_closes_at)
                or (end and end < timezone.localdate())):
            return refusal('closed', status.HTTP_400_BAD_REQUEST)

        if not _consented(request.data):
            return refusal('consent_required', status.HTTP_400_BAD_REQUEST)

        participants = _participants_from(request.data)
        try:
            quantity = int(request.data.get('quantity', 1) or 1)
        except (TypeError, ValueError):
            raise ValidationError('quantity must be a number.')
        if participants:
            quantity = len(participants)
        if quantity < 1:
            raise ValidationError('quantity must be at least 1.')

        tier = _tier_from(program, request.data)

        answers, participants, errors = _validate_wizard(program, request.data.get('answers'), participants)
        if errors:
            return Response({'code': 'invalid', 'detail': REFUSALS['invalid'], **errors},
                            status=status.HTTP_400_BAD_REQUEST)
        try:
            registration = registrations.create_registration(
                program, contact, quantity=quantity, tier=tier, answers=answers,
                participants=participants, consented=True,
            )
        except registrations.TooManyPeople:
            return refusal('too_many_people', status.HTTP_400_BAD_REQUEST, detail=_(
                'At most %(n)s people per registration.') % {'n': program.max_people_per_registration})
        except registrations.InvalidOptions:
            return refusal('invalid_options', status.HTTP_400_BAD_REQUEST)
        except ConfirmationRefused as refused:
            return refusal(refused.code)

        # Free program (or zero amount) -> confirm immediately.
        if not program.requires_payment or registration.amount == 0:
            try:
                confirm_registration(registration)
            except ConfirmationRefused as refused:  # pragma: no cover - the hold makes this unlikely
                return refusal(refused.code)
            return Response(
                {'requires_payment': False,
                 'registration': RegistrationSerializer(registration).data,
                 'detail': registration_detail_json(registration)},
                status=status.HTTP_201_CREATED,
            )

        return Response(
            {
                'requires_payment': True,
                'amount': str(registration.amount),
                'currency': program.currency,
                'reference': registration.reference,
                'expires_at': _iso(registration.expires_at),
                'paystack_public_key': settings.PAYSTACK_PUBLIC_KEY,
                'price_lines': registration.price_lines,
                'registration': RegistrationSerializer(registration).data,
            },
            status=status.HTTP_201_CREATED,
        )


def _mine(request, reference):
    return generics.get_object_or_404(
        Registration.objects.select_related('program', 'accommodation_tier'),
        reference=reference, contact=request.auth.contact,
    )


def payment_return_url(request):
    """Where Paystack sends the checkout when it is done. The app's web view
    closes as soon as it reaches this address (7.18)."""
    configured = getattr(settings, 'PAYMENT_RETURN_URL', '')
    return configured or request.build_absolute_uri(reverse('mobile_api:payment_return'))


class InitializeRegistrationPaymentView(APIView):
    """POST registrations/<reference>/initialize/ {channel?} -> Paystack
    authorization_url, reference and callback_url.

    `channel` ('mobile_money' or 'card', 7.17) opens the hosted page on that
    method only; without it (older apps) every method is offered. Each call
    starts a new Paystack reference for this registration and forgets the
    last attempt's failure."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsSignedIn]

    def post(self, request, reference):
        registrations.expire_due_registrations(contact=request.auth.contact)
        registration = _mine(request, reference)
        if registration.status == Registration.Status.CONFIRMED:
            return refusal('confirmed', status.HTTP_400_BAD_REQUEST)
        if registration.status == Registration.Status.EXPIRED:
            return refusal('expired', detail=_('This registration was not paid in time and its places were released.'))
        if registration.status == Registration.Status.CANCELLED:
            return refusal('cancelled')
        email = registration.contact.email or ''
        if not email:
            raise ValidationError('Your membership record has no email for the receipt.')
        channel = str(request.data.get('channel') or '').strip()
        if channel and channel not in CHANNELS:
            raise ValidationError({'channel': f'Choose one of: {", ".join(CHANNELS)}.'})

        callback_url = payment_return_url(request)
        data = initialize_transaction(
            email,
            int(registration.amount * 100),
            metadata={'registration_reference': registration.reference},
            callback_url=callback_url,
            channels=[channel] if channel else None,
        )
        if data is None:
            return Response({'detail': 'Could not start payment.'},
                            status=status.HTTP_502_BAD_GATEWAY)
        registration.paystack_reference = data['reference']
        registration.payment_method_requested = channel
        registration.payment_failure_status = ''
        registration.payment_failure_reason = ''
        registration.payment_checked_at = None
        registration.save(update_fields=[
            'paystack_reference', 'payment_method_requested', 'payment_failure_status',
            'payment_failure_reason', 'payment_checked_at'])
        return Response({
            'authorization_url': data['authorization_url'],
            'reference': data['reference'],
            'callback_url': callback_url,
            'channel': channel,
            'expires_at': _iso(registration.expires_at),
        })


class VerifyRegistrationView(APIView):
    """POST registrations/<reference>/verify/ {paystack_reference} -> confirm."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsSignedIn]

    def post(self, request, reference):
        registration = _mine(request, reference)
        if registration.status == Registration.Status.CONFIRMED:
            return Response({'status': 'already_confirmed',
                             'registration': RegistrationSerializer(registration).data})

        paystack_reference = (
            str(request.data.get('paystack_reference', '')).strip()
            or registration.paystack_reference
        )
        if not paystack_reference:
            raise ValidationError('paystack_reference is required.')

        # A Paystack payment pays for one thing: not a gift, not another registration.
        if (Donation.objects.filter(paystack_reference=paystack_reference).exists()
                or Registration.objects.filter(paystack_reference=paystack_reference)
                .exclude(pk=registration.pk).exists()):
            return Response({'detail': 'This payment has already been used.'},
                            status=status.HTTP_400_BAD_REQUEST)

        failure = {}
        tx = verify_transaction(paystack_reference, failure=failure)
        if tx is None:
            if failure:
                record_payment_failure(registration, paystack_reference, failure)
                registration.refresh_from_db()
            return Response({'detail': 'Payment verification failed.',
                             'payment_status': payment_status_json(registration)},
                            status=status.HTTP_400_BAD_REQUEST)
        paid_for = metadata_value(tx, 'registration_reference')
        if paid_for and paid_for != registration.reference:
            return Response({'detail': 'This payment is for a different registration.'},
                            status=status.HTTP_400_BAD_REQUEST)
        if (tx['amount'] / 100) < float(registration.amount):
            return Response({'detail': 'Payment amount is less than the registration fee.'},
                            status=status.HTTP_400_BAD_REQUEST)

        try:
            confirm_registration(registration, paystack_reference=paystack_reference, tx=tx)
        except ConfirmationRefused as refused:
            # The payment is recorded with its receipt and flagged for staff;
            # the centre arranges the refund (D-12, D-207).
            return Response({
                'code': refused.code,
                'payment_recorded': True,
                'detail': _('Your payment was received, but the places were no longer free. '
                            'Your centre will contact you about a refund.'),
                'registration': RegistrationSerializer(registration).data,
            }, status=status.HTTP_409_CONFLICT)

        return Response({'status': 'confirmed',
                         'registration': RegistrationSerializer(registration).data})


# --- In-app checkout status (7.19–7.21) ---

# Paystack statuses that end an attempt without payment. `abandoned` is
# also what an attempt still open on the hosted page reports, so it is not
# one: the app shows "not completed" from its own close instead (D-231).
FINAL_FAILURES = ('failed', 'reversed')

# The status endpoint asks Paystack at most this often per registration
# (D-232); between checks it answers from the database.
STATUS_CHECK_INTERVAL = timedelta(seconds=8)


def record_payment_failure(registration, paystack_reference, failure):
    """Keep Paystack's status and gateway response for the attempt — only if
    [paystack_reference] is still the registration's current attempt and it
    has not been paid meanwhile."""
    fields = {
        'payment_failure_status': (failure.get('status') or '')[:20],
        'payment_failure_reason': (failure.get('gateway_response') or '')[:255],
    }
    if failure.get('channel') in CHANNELS:
        fields['payment_method_requested'] = failure['channel']
    Registration.objects.filter(
        pk=registration.pk, paystack_reference=paystack_reference, paid_at__isnull=True,
    ).update(**fields)


def check_payment_with_paystack(registration, now=None):
    """Ask Paystack about the registration's current attempt, at most once
    per STATUS_CHECK_INTERVAL (claimed with a conditional UPDATE so parallel
    polls make one call). A successful payment is confirmed exactly as the
    webhook confirms it (causes.services.confirm_registration_payment): the
    payment is always recorded, an underpayment is left pending, and a
    registration whose places are gone is flagged, never overbooked (D-207).
    Returns True when Paystack was asked."""
    now = now or timezone.now()
    reference = registration.paystack_reference
    if not reference or registration.is_paid:
        return False
    claimed = Registration.objects.filter(pk=registration.pk).filter(
        Q(payment_checked_at__isnull=True) | Q(payment_checked_at__lte=now - STATUS_CHECK_INTERVAL)
    ).update(payment_checked_at=now)
    if not claimed:
        return False
    # A Paystack payment pays for one thing (never a gift as well).
    if Donation.objects.filter(paystack_reference=reference).exists():
        return True
    failure = {}
    tx = verify_transaction(reference, failure=failure)
    if tx is None:
        if failure:
            record_payment_failure(registration, reference, failure)
        return True
    paid_for = metadata_value(tx, 'registration_reference')
    if paid_for and paid_for != registration.reference:
        logger.error('Status check: Paystack ref=%s is for %s, not %s',
                     reference, paid_for, registration.reference)
        return True
    confirm_registration_payment(tx, reference)
    return True


def _masked(value):
    """T581•••204 for a Paystack reference; short values unchanged."""
    value = value or ''
    return value if len(value) <= 8 else f'{value[:4]}•••{value[-3:]}'


def payment_status_json(registration):
    """What the processing screen (7.19) polls for.

    `state`: pending, confirmed, failed, expired, cancelled, or
    paid_not_confirmed (the money arrived but the places had gone, D-207).
    `no_money_taken` is true only when Paystack declined a card: a declined
    or timed-out mobile-money request can still have left the wallet (it is
    reversed), so the app then says nothing either way (D-231)."""
    S = Registration.Status
    issue = registration.payment_issue
    failure_status = registration.payment_failure_status
    if registration.status == S.CONFIRMED:
        state, reason = 'confirmed', ''
    elif registration.is_paid and issue in (Registration.PaymentIssue.PAID_AFTER_EXPIRY,
                                            Registration.PaymentIssue.PAID_AFTER_CANCEL):
        state, reason = 'paid_not_confirmed', 'paid_but_full'
    elif registration.status == S.EXPIRED:
        state, reason = 'expired', 'expired'
    elif registration.status == S.CANCELLED:
        state, reason = 'cancelled', 'cancelled'
    elif failure_status in FINAL_FAILURES:
        state, reason = 'failed', failure_status
    else:
        state, reason = 'pending', ''
    method = registration.payment_method_requested
    return {
        'reference': registration.reference,
        'state': state,
        'status': registration.status,
        'reason': reason,
        'failure_message': registration.payment_failure_reason if state == 'failed' else '',
        'no_money_taken': state == 'failed' and failure_status == 'failed' and method == 'card',
        'channel': registration.payment_channel or method,
        'amount': str(registration.amount),
        'currency': registration.currency,
        'expires_at': _iso(registration.expires_at),
        'hold_active': registration.hold_active,
        'receipt_number': registration.receipt_number or '',
        'paystack_reference': _masked(registration.paystack_reference),
        'payment': {
            'paid_at': _iso(registration.paid_at),
            'amount_paid': str(registration.amount_paid) if registration.amount_paid is not None else None,
            'channel': registration.payment_channel,
            'brand': registration.payment_brand,
            'last4': registration.card_last4,
        } if registration.is_paid else None,
    }


class RegistrationPaymentStatusView(APIView):
    """GET registrations/<reference>/status/ — polled by the app while it
    confirms a payment (7.19). If the registration is still unpaid and has a
    Paystack attempt, the server asks Paystack (rate-limited) and confirms
    it as the webhook would. The app never decides "paid" itself."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsSignedIn]

    def get(self, request, reference):
        registrations.expire_due_registrations(contact=request.auth.contact)
        registration = _mine(request, reference)
        if registration.status in (Registration.Status.PENDING, Registration.Status.EXPIRED):
            if check_payment_with_paystack(registration):
                registration.refresh_from_db()
        return Response(payment_status_json(registration))


_RETURN_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Jan Cosmic Foundation</title>
<style>body{font-family:system-ui,sans-serif;margin:0;min-height:100vh;display:flex;
align-items:center;justify-content:center;background:#F5F8FF;color:#0B1B4D;text-align:center}
main{padding:24px;max-width:360px}h1{font-size:20px}p{color:#4D5B80}</style></head>
<body><main><h1>Payment finished</h1>
<p>You can return to the Jan Cosmic Foundation app. We'll confirm your payment there.</p>
</main></body></html>"""


def payment_return(request):
    """GET payments/return/ — public. Paystack's callback_url: the in-app
    checkout closes when it reaches this address; a browser that lands here
    is told to go back to the app. It confirms nothing (only verify, the
    status check and the webhook do)."""
    response = HttpResponse(_RETURN_PAGE, content_type='text/html; charset=utf-8')
    response['Cache-Control'] = 'no-store'
    return response


def _end_date(program):
    return program.ends_on or program.starts_on


class MyRegistrationsView(APIView):
    """GET registrations/mine/?when=upcoming|past (7.25–7.27).

    Upcoming: unpaid or confirmed, for a programme not yet over (or with no
    dates); unpaid first, then by start date. Past: everything else, newest
    first. Without `when`, every registration in the older shape."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsSignedIn]

    def get(self, request):
        contact = request.auth.contact
        registrations.expire_due_registrations(contact=contact)
        qs = (Registration.objects.filter(contact=contact)
              .select_related('program', 'accommodation_tier'))
        when = request.query_params.get('when')
        if when not in ('upcoming', 'past'):
            page = [RegistrationSerializer(r).data for r in qs]
            return Response({'count': len(page), 'next': None, 'previous': None, 'results': page})

        today = timezone.localdate()
        upcoming, past = [], []
        for r in qs:
            end = _end_date(r.program)
            active = r.status in (Registration.Status.PENDING, Registration.Status.CONFIRMED)
            (upcoming if active and (end is None or end >= today) else past).append(r)
        far = today.replace(year=today.year + 100)
        upcoming.sort(key=lambda r: (r.status != Registration.Status.PENDING,
                                     r.program.starts_on or far, r.created_at))
        rows = upcoming if when == 'upcoming' else past
        return Response({
            'count': len(rows),
            'next': None,
            'previous': None,
            'counts': {'upcoming': len(upcoming), 'past': len(past)},
            'results': [registration_summary_json(r) for r in rows],
        })


class RegistrationDetailView(APIView):
    """GET registrations/<reference>/ (7.28)."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsSignedIn]

    def get(self, request, reference):
        registrations.expire_due_registrations(contact=request.auth.contact)
        return Response(registration_detail_json(_mine(request, reference)))


class CancelRegistrationView(APIView):
    """POST registrations/<reference>/cancel/ — the owner, while the rule
    allows (unpaid, free, or paid before `free_cancellation_until`). After
    that: 403 `contact_centre`; refunds are never made in the app (D-12)."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsSignedIn]

    def post(self, request, reference):
        registrations.expire_due_registrations(contact=request.auth.contact)
        registration = _mine(request, reference)
        if registration.status == Registration.Status.CANCELLED:
            return Response(registration_detail_json(registration))
        rule = registrations.cancel_rule(registration)
        if rule == 'contact_centre':
            return refusal('contact_centre', status.HTTP_403_FORBIDDEN, detail=_(
                'Free cancellation has ended. Contact your centre to change or cancel.'))
        if rule != 'allowed':
            return refusal('closed', status.HTTP_400_BAD_REQUEST, detail=_('This registration cannot be cancelled.'))
        try:
            registrations.cancel_registration(registration)
        except PermissionError:
            return refusal('contact_centre', status.HTTP_403_FORBIDDEN)
        registration.refresh_from_db()
        return Response(registration_detail_json(registration))


class RegistrationReceiptPdfView(APIView):
    """GET registrations/<reference>/receipt.pdf (7.24)."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsSignedIn]

    def get(self, request, reference):
        registration = _mine(request, reference)
        if not registration.receipt_number:
            return Response({'detail': 'No receipt for this registration.'}, status=404)
        try:
            content = receipts.render_pdf(registration)
        except Exception:
            logger.exception('Receipt PDF failed for %s', registration.reference)
            return Response({'detail': 'The PDF could not be made. Try again later.'}, status=503)
        response = HttpResponse(content, content_type='application/pdf')
        response['Content-Disposition'] = f'attachment; filename="Receipt-{registration.receipt_number}.pdf"'
        return response
