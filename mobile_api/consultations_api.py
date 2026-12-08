"""Consultations (design 11) for the signed-in member.

    GET  consultations/options/                   centres, rules, topics
    GET  consultations/availability/?mode=&centre=&month=YYYY-MM
                                                  free / full / closed days
    GET  consultations/slots/?mode=&centre=&date=YYYY-MM-DD[&consultation=<id>]
                                                  times on a day, taken or not
    GET  consultations/?when=upcoming|past        my consultations
    POST consultations/                           ask for a time
    GET  consultations/<id>/
    POST consultations/<id>/reschedule/           {starts_at}
    POST consultations/<id>/cancel/               {reason, note}
    POST consultations/<id>/accept/               take the office's new time
    POST consultations/<id>/join/                 the video link, in its window

Only the member's own consultations are ever read or changed; anyone
else's answers 404. The consultant's notes never leave the dashboard.
"""
import re
from datetime import date, datetime, time

from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime
from rest_framework.response import Response
from rest_framework.views import APIView

from centres.models import Centre
from consultations import services
from consultations.models import (SLOT_MINUTES, Consultation,
                                  ConsultationEvent, ConsultationHours)

from .authentication import IsSignedIn, MobileTokenAuthentication

NOTE_MAX_LENGTH = 1000
MODES = {'remote': Consultation.Mode.REMOTE, 'onsite': Consultation.Mode.ONSITE}


def _iso(dt):
    return dt.isoformat() if dt else None


def mask_phone(phone):
    """'+233 24 ••• 5678': enough to recognise, not enough to read off."""
    digits = re.sub(r'\D', '', str(phone or ''))
    if len(digits) < 7:
        return ''
    return f'+{digits[:3]} {digits[3:5]} ••• {digits[-4:]}'


def _centre_json(centre):
    if centre is None:
        return None
    return {
        'id': centre.id,
        'name': centre.name,
        'area': centre.location,
        'address': centre.address,
        'phone': str(centre.contact_phone or ''),
        'latitude': float(centre.latitude) if centre.latitude is not None else None,
        'longitude': float(centre.longitude) if centre.longitude is not None else None,
    }


def consultation_json(c, now=None):
    now = now or timezone.now()
    opens, closes = services.join_window(c)
    refusal = services.join_refusal(c, now)
    proposal = None
    if c.status == Consultation.Status.PROPOSED and c.proposed_start:
        proposal = {'starts_at': _iso(c.proposed_start), 'note': c.proposal_note,
                    'answer_by': _iso(c.answer_by)}
    return {
        'id': c.id,
        'mode': 'remote' if c.is_remote else 'onsite',
        'status': c.status,
        'date': c.scheduled_date.isoformat(),
        # The time the member holds now (confirmed, else asked for).
        'starts_at': _iso(c.current_start),
        'confirmed': c.starts_at is not None and c.status in (
            Consultation.Status.CONFIRMED, Consultation.Status.PROPOSED,
            Consultation.Status.COMPLETED),
        'pending_start': _iso(c.pending_start),
        'proposal': proposal,
        'duration_minutes': c.duration_minutes,
        'centre': _centre_json(c.centre),
        'location_note': c.location_note if c.starts_at else '',
        'topic': c.topic,
        'note': c.note,
        'first_time': c.first_time,
        'contact_phone': mask_phone(c.contact_phone or c.contact.phone),
        'upcoming': c.is_upcoming(now),
        'can_change': services.can_change(c, now),
        'change_deadline': _iso(services.change_deadline(c)),
        'cancelled_by': c.cancelled_by,
        'cancel_reason': c.cancel_reason,
        'office_phone': services.office_phone(c),
        'join': {
            'opens_at': _iso(opens),
            'closes_at': _iso(closes),
            'allowed': refusal == '',
            'reason': refusal,
        } if c.is_remote else None,
        'follow_up_of': c.follow_up_of_id,
        'history': [
            {'kind': e.kind, 'actor': e.actor, 'at': _iso(e.created_at),
             'starts_at': _iso(e.starts_at)}
            for e in c.events.all()
        ],
        'created_at': _iso(c.created_at),
    }


def _error(err):
    return Response({'code': err.code, 'detail': err.message}, status=err.status)


def _pool(request):
    """(mode, centre) from the query, or a Response saying what is wrong."""
    mode = MODES.get(request.query_params.get('mode', ''))
    if mode is None:
        return None, None, Response({'detail': 'mode must be remote or onsite.'}, status=400)
    centre = None
    if mode == Consultation.Mode.ONSITE:
        centre = Centre.objects.filter(
            pk=request.query_params.get('centre') or 0, is_active=True).first()
        if centre is None:
            return None, None, Response({'detail': 'Unknown centre.'}, status=400)
    return mode, centre, None


def _own(request, pk):
    contact = request.member
    services.release_stale(Consultation.objects.filter(contact=contact, pk=pk))
    return (Consultation.objects.filter(contact=contact, pk=pk)
            .select_related('centre', 'contact').prefetch_related('events').first())


class _Base(APIView):
    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsSignedIn]


class ConsultationOptionsView(_Base):
    """What the booking flow needs before the first step (11.1–11.3)."""

    def get(self, request):
        contact = request.member
        centre_ids = (ConsultationHours.objects.filter(is_active=True, centre__isnull=False,
                                                       centre__is_active=True)
                      .values_list('centre_id', flat=True).distinct())
        centres = []
        for centre in Centre.objects.filter(pk__in=list(centre_ids)).order_by('name'):
            row = _centre_json(centre)
            row['weekdays'] = services.pool_weekdays(centre)
            centres.append(row)
        remote_days = services.pool_weekdays(None)
        preferred = contact.centre_id if any(c['id'] == contact.centre_id for c in centres) else None
        return Response({
            'slot_minutes': SLOT_MINUTES,
            'change_cutoff_hours': int(services.CHANGE_CUTOFF.total_seconds() // 3600),
            'confirm_days': services.confirm_days(),
            'booking_horizon_days': services.BOOKING_HORIZON_DAYS,
            'time_zone': timezone.get_current_timezone_name(),
            'remote': {'available': bool(remote_days), 'weekdays': remote_days},
            'centres': centres,
            'preferred_centre_id': preferred,
            'topics': list(Consultation.Topic.values),
            'contact_phone': mask_phone(contact.phone),
            'office_phone': services.office_phone(),
        })


class ConsultationAvailabilityView(_Base):
    """Days of a month: free, full or closed (11.4)."""

    def get(self, request):
        _, centre, problem = _pool(request)
        if problem:
            return problem
        raw = request.query_params.get('month', '')
        try:
            year, month = (int(p) for p in raw.split('-'))
            date(year, month, 1)
        except (ValueError, TypeError):
            today = timezone.localdate()
            year, month = today.year, today.month
        exclude = request.query_params.get('consultation')
        days = services.month_days(centre, year, month,
                                   exclude_id=int(exclude) if str(exclude).isdigit() else None)
        return Response({
            'month': f'{year:04d}-{month:02d}',
            'weekdays': services.pool_weekdays(centre),
            'days': [{'date': d.isoformat(), 'state': state} for d, state in days],
        })


class ConsultationSlotsView(_Base):
    """The times on one day, taken ones included (11.5, 11.13)."""

    def get(self, request):
        _, centre, problem = _pool(request)
        if problem:
            return problem
        day = parse_date(request.query_params.get('date', '') or '')
        if day is None:
            return Response({'detail': 'date is required.'}, status=400)
        exclude = request.query_params.get('consultation')
        exclude_id = None
        if str(exclude).isdigit():
            # Only the caller's own booking can be left out of "taken".
            if Consultation.objects.filter(pk=int(exclude), contact=request.member).exists():
                exclude_id = int(exclude)
        slots = services.day_slots(centre, day, exclude_id=exclude_id)
        return Response({
            'date': day.isoformat(),
            'slot_minutes': SLOT_MINUTES,
            'slots': [{'starts_at': _iso(s), 'taken': taken} for s, taken in slots],
        })


class ConsultationListView(_Base):
    def get(self, request):
        contact = request.member
        mine = Consultation.objects.filter(contact=contact)
        services.release_stale(mine)
        rows = list(mine.select_related('centre', 'contact').prefetch_related('events'))
        now = timezone.now()
        past = request.query_params.get('when') == 'past'

        def key(c):
            return c.current_start or c.proposed_start or timezone.make_aware(
                datetime.combine(c.scheduled_date, time.min))

        if past:
            shown = sorted((c for c in rows if not c.is_upcoming(now)), key=key, reverse=True)
        else:
            shown = sorted((c for c in rows if c.is_upcoming(now)), key=key)
        return Response({'results': [consultation_json(c, now) for c in shown[:50]]})

    def post(self, request):
        data = request.data
        mode = MODES.get(str(data.get('mode', '')))
        if mode is None:
            return Response({'code': 'bad_mode', 'detail': 'mode must be remote or onsite.'}, status=400)
        start = parse_datetime(str(data.get('starts_at', '')))
        if start is None:
            return Response({'code': 'bad_time', 'detail': 'starts_at is required.'}, status=400)
        topic = str(data.get('topic', '') or '')
        if topic and topic not in Consultation.Topic.values:
            return Response({'code': 'bad_topic', 'detail': 'Unknown topic.'}, status=400)
        note = str(data.get('note', '') or '').strip()
        if len(note) > NOTE_MAX_LENGTH:
            return Response({'code': 'note_too_long', 'detail': 'Your note is too long.'}, status=400)
        centre = None
        if data.get('centre_id'):
            centre = Centre.objects.filter(pk=data.get('centre_id'), is_active=True).first()
        first_time = data.get('first_time')
        follow_up = None
        if data.get('follow_up_of'):
            follow_up = Consultation.objects.filter(
                pk=data.get('follow_up_of'), contact=request.member).first()
        phone = re.sub(r'[^\d+ ]', '', str(data.get('contact_phone', '') or ''))[:32]
        try:
            consultation = services.book(
                request.member, mode=mode, start=start, centre=centre, topic=topic,
                note=note, first_time=first_time if isinstance(first_time, bool) else None,
                contact_phone=phone.strip(), follow_up_of=follow_up)
        except services.ConsultationError as err:
            return _error(err)
        consultation = _own(request, consultation.pk)
        return Response(consultation_json(consultation), status=201)


class ConsultationDetailView(_Base):
    def get(self, request, pk):
        consultation = _own(request, pk)
        if consultation is None:
            return Response({'detail': 'Not found.'}, status=404)
        return Response(consultation_json(consultation))


class ConsultationRescheduleView(_Base):
    def post(self, request, pk):
        consultation = _own(request, pk)
        if consultation is None:
            return Response({'detail': 'Not found.'}, status=404)
        start = parse_datetime(str(request.data.get('starts_at', '')))
        if start is None:
            return Response({'code': 'bad_time', 'detail': 'starts_at is required.'}, status=400)
        try:
            services.reschedule(consultation, start)
        except services.ConsultationError as err:
            return _error(err)
        return Response(consultation_json(_own(request, pk)))


class ConsultationCancelView(_Base):
    def post(self, request, pk):
        consultation = _own(request, pk)
        if consultation is None:
            return Response({'detail': 'Not found.'}, status=404)
        try:
            services.cancel_by_member(
                consultation, reason=str(request.data.get('reason', '') or ''),
                note=str(request.data.get('note', '') or ''))
        except services.ConsultationError as err:
            return _error(err)
        return Response(consultation_json(_own(request, pk)))


class ConsultationAcceptView(_Base):
    def post(self, request, pk):
        consultation = _own(request, pk)
        if consultation is None:
            return Response({'detail': 'Not found.'}, status=404)
        try:
            services.accept_proposal(consultation)
        except services.ConsultationError as err:
            return _error(err)
        return Response(consultation_json(_own(request, pk)))


class ConsultationJoinView(_Base):
    """The video link — only from 15 minutes before to the end (D-261)."""

    def post(self, request, pk):
        consultation = _own(request, pk)
        if consultation is None:
            return Response({'detail': 'Not found.'}, status=404)
        reason = services.join_refusal(consultation)
        if reason:
            return Response({'reason': reason, 'office_phone': services.office_phone(consultation)},
                            status=403)
        return Response({'url': consultation.meeting_url,
                         'office_phone': services.office_phone(consultation)})


# Exposed for tests and the dashboard.
EVENT_KINDS = ConsultationEvent.Kind.values
