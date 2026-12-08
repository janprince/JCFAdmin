"""Volunteering (design 16) for signed-in members and students (D-55).

    GET  volunteer/                               home: this year's hours, next shift, needs help soon
    GET  volunteer/opportunities/?category=       roles listed in the app
    GET  volunteer/opportunities/<id>/            detail with upcoming shifts and my sign-ups
    POST volunteer/opportunities/<id>/signup/     {shift_ids: [..], needs_transport}
    GET  volunteer/shifts/?when=upcoming|past     my sign-ups
    GET  volunteer/shifts/<id>/                   one of my sign-ups
    POST volunteer/shifts/<id>/cancel/            "I can't come"
    GET  volunteer/hours/?year=2026               my hours entries for a year, and the years I have
    POST volunteer/hours/                         {title, date, hours, note, opportunity_id}

Only the caller's own sign-ups and hours exist for them; anything else 404s.
"""
from datetime import timedelta

from django.utils import timezone
from rest_framework.response import Response
from rest_framework.views import APIView

from website.models import ServiceHours, VolunteerOpportunity, VolunteerSignup
from website import volunteering
from website.volunteering import VolunteerError

from .authentication import IsAccountHolder, MobileTokenAuthentication

SOON_DAYS = 30


def _iso(dt):
    return dt.isoformat() if dt else None


def _image(field):
    try:
        return field.url if field else ''
    except ValueError:
        return ''


def _listed():
    return (VolunteerOpportunity.objects.filter(is_active=True, show_in_app=True)
            .select_related('centre'))


def _open_shifts(opportunity, now):
    return opportunity.shifts.filter(is_cancelled=False, starts_at__gt=now)


def opportunity_json(o, now):
    shifts = list(_open_shifts(o, now))
    open_places = [s for s in shifts if not s.is_full]
    needed = sum(s.places_left for s in open_places if s.places_left is not None)
    return {
        'id': o.id,
        'title': o.title,
        'description': o.description,
        'category': o.category,
        'location': o.location,
        'commitment': o.commitment,
        'image': _image(o.image),
        'centre': {'id': o.centre_id, 'name': o.centre.name} if o.centre_id else None,
        'needs_approval': o.needs_approval,
        'min_age': o.min_age,
        'bring': list(o.bring or []),
        'coordinator_name': o.coordinator_name,
        'coordinator_role': o.coordinator_role,
        'open_shifts': len(open_places),
        'places_needed': needed,
        'next_shift_at': _iso(shifts[0].starts_at) if shifts else None,
        'offers_transport': any(s.transport_note for s in shifts),
    }


def shift_json(s, mine=None):
    return {
        'id': s.id,
        'starts_at': _iso(s.starts_at),
        'ends_at': _iso(s.ends_at),
        'capacity': s.capacity,
        'places_left': s.places_left,
        'is_full': s.is_full,
        'note': s.note,
        'meeting_point': s.meeting_point,
        'transport_note': s.transport_note,
        'my_signup': {'id': mine.id, 'status': mine.status} if mine else None,
    }


def signup_json(su, now):
    s = su.shift
    o = s.opportunity
    hours = getattr(su, 'service_hours', None)
    return {
        'id': su.id,
        'status': 'cancelled' if s.is_cancelled and su.status in VolunteerSignup.HOLDING else su.status,
        'needs_transport': su.needs_transport,
        'created_at': _iso(su.created_at),
        'shift': shift_json(s),
        'opportunity': {
            'id': o.id,
            'title': o.title,
            'category': o.category,
            'location': o.location,
            'needs_approval': o.needs_approval,
            'bring': list(o.bring or []),
            'coordinator_name': o.coordinator_name,
            'coordinator_role': o.coordinator_role,
            'coordinator_phone': o.coordinator_phone if su.status == VolunteerSignup.Status.CONFIRMED else '',
        },
        'upcoming': s.ends_at > now,
        'can_cancel': su.status in VolunteerSignup.HOLDING and s.starts_at > now and not s.is_cancelled,
        'hours': str(hours.hours) if hours else None,
    }


def hours_json(h):
    area = ''
    if h.opportunity_id:
        o = h.opportunity
        area = o.centre.name if o.centre_id else (o.location or o.title)
    return {
        'id': h.id,
        'title': h.title,
        'date': h.date.isoformat(),
        'hours': str(h.hours),
        'source': h.source,
        'status': h.status,
        'note': h.note,
        'area': area or h.title,
    }


def _error(err):
    return Response({'code': err.code, 'detail': err.message}, status=err.status)


def _not_found():
    return Response({'code': 'not_found', 'detail': 'Not found.'}, status=404)


class _Base(APIView):
    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsAccountHolder]

    def my_signups(self, request):
        return (VolunteerSignup.objects.filter(contact=request.member)
                .select_related('shift__opportunity__centre', 'service_hours'))


class VolunteerHomeView(_Base):
    def get(self, request):
        now = timezone.now()
        year = timezone.localdate().year
        confirmed = ServiceHours.objects.filter(
            contact=request.member, status=ServiceHours.Status.CONFIRMED, date__year=year)
        total = sum((h.hours for h in confirmed), 0)
        upcoming = (self.my_signups(request)
                    .filter(status__in=VolunteerSignup.HOLDING, shift__is_cancelled=False,
                            shift__starts_at__gt=now)
                    .order_by('shift__starts_at').first())
        soon = []
        horizon = now + timedelta(days=SOON_DAYS)
        for o in _listed().filter(shifts__starts_at__gt=now, shifts__starts_at__lte=horizon,
                                  shifts__is_cancelled=False).distinct()[:20]:
            row = opportunity_json(o, now)
            if row['open_shifts']:
                soon.append(row)
        soon.sort(key=lambda r: r['next_shift_at'] or '')
        return Response({
            'year': year,
            'year_hours': str(total),
            'next_shift': signup_json(upcoming, now) if upcoming else None,
            'soon': soon[:3],
        })


class OpportunityListView(_Base):
    def get(self, request):
        now = timezone.now()
        rows = _listed()
        category = request.query_params.get('category')
        if category in VolunteerOpportunity.Category.values:
            rows = rows.filter(category=category)
        return Response({'results': [opportunity_json(o, now) for o in rows]})


class OpportunityDetailView(_Base):
    def get(self, request, pk):
        o = _listed().filter(pk=pk).first()
        if o is None:
            return _not_found()
        now = timezone.now()
        mine = {su.shift_id: su for su in VolunteerSignup.objects.filter(
            contact=request.member, shift__opportunity=o, status__in=VolunteerSignup.HOLDING)}
        data = opportunity_json(o, now)
        data['shifts'] = [shift_json(s, mine.get(s.id)) for s in _open_shifts(o, now)[:30]]
        return Response(data)


class SignUpView(_Base):
    def post(self, request, pk):
        o = _listed().filter(pk=pk).first()
        if o is None:
            return _not_found()
        now = timezone.now()
        try:
            created = volunteering.sign_up(
                request.member, o, request.data.get('shift_ids') or [],
                needs_transport=bool(request.data.get('needs_transport')), now=now)
        except VolunteerError as err:
            return _error(err)
        return Response({'results': [signup_json(su, now) for su in created]}, status=201)


class MyShiftsView(_Base):
    def get(self, request):
        now = timezone.now()
        rows = self.my_signups(request).exclude(status=VolunteerSignup.Status.CANCELLED,
                                                shift__starts_at__lt=now)
        when = request.query_params.get('when')
        if when == 'past':
            rows = rows.filter(shift__ends_at__lte=now).order_by('-shift__starts_at')
        elif when == 'upcoming':
            rows = rows.filter(shift__ends_at__gt=now).exclude(
                status=VolunteerSignup.Status.CANCELLED).order_by('shift__starts_at')
        return Response({'results': [signup_json(su, now) for su in rows[:100]]})


class ShiftDetailView(_Base):
    def get(self, request, pk):
        su = self.my_signups(request).filter(pk=pk).first()
        if su is None:
            return _not_found()
        return Response(signup_json(su, timezone.now()))


class CancelShiftView(_Base):
    def post(self, request, pk):
        su = self.my_signups(request).filter(pk=pk).first()
        if su is None:
            return _not_found()
        try:
            volunteering.cancel(su)
        except VolunteerError as err:
            return _error(err)
        return Response(signup_json(su, timezone.now()))


class HoursView(_Base):
    def get(self, request):
        mine = ServiceHours.objects.filter(contact=request.member).select_related(
            'opportunity__centre')
        years = sorted({d.year for d in mine.dates('date', 'year')}, reverse=True)
        try:
            year = int(request.query_params.get('year') or timezone.localdate().year)
        except ValueError:
            year = timezone.localdate().year
        rows = mine.filter(date__year=year).exclude(status=ServiceHours.Status.DECLINED)
        return Response({
            'year': year,
            'years': years or [year],
            'results': [hours_json(h) for h in rows],
        })

    def post(self, request):
        opportunity = None
        raw = request.data.get('opportunity_id')
        if raw:
            opportunity = _listed().filter(pk=raw).first()
        try:
            entry = volunteering.log_hours(
                request.member, title=request.data.get('title'),
                day=request.data.get('date'), hours=request.data.get('hours'),
                note=request.data.get('note', ''), opportunity=opportunity)
        except VolunteerError as err:
            return _error(err)
        return Response(hours_json(entry), status=201)

