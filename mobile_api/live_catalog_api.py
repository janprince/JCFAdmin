"""Live streaming & replays (design 9): the Live hub, upcoming streams,
the replay library, replay progress and giving during a stream.

The player itself (`events/<id>/live/`), chat, reactions and viewer
sessions stay in `live_api.py`. Every list here is built from the same
`LiveSession.status()` the player uses, so a card can never claim a state
the player would not show.

Giving during a stream (S-03) reuses the donation rules in
`causes.services`: the gift's cause, member, stream and anonymous choice
travel in the Paystack transaction's metadata, so the app's status check
and the Paystack webhook record it the same way, once per reference.
"""
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.core.cache import cache
from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.validators import validate_email
from django.db.models import Count, Sum
from django.utils import timezone
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from activities.live_models import LiveReplayProgress, LiveSession
from causes import services as gifts
from causes.models import Donation
from causes.paystack import CHANNELS, initialize_transaction, verify_transaction

from .authentication import IsSignedIn, MobileTokenAuthentication
from .programs_api import payment_return_url

HUB_UPCOMING = 5
HUB_REPLAYS = 6
UPCOMING_DAYS = 60
UPCOMING_LIMIT = 50
REPLAY_PAGE = 20

# Suggested gifts on the give sheet (design 9.8), in GHS.
SUGGESTED_AMOUNTS = (20, 50, 100)
MIN_GIFT = Decimal('1')
MAX_GIFT = Decimal('100000')

# Paystack is asked about one gift at most this often (as for
# registrations, D-232); between checks the status answers "pending".
STATUS_CHECK_SECONDS = 8
# Paystack statuses that end an attempt without payment (see
# programs_api.FINAL_FAILURES for why `abandoned` is not one).
FINAL_FAILURES = ('failed', 'reversed')


def _contact(request):
    token = getattr(request, 'auth', None)
    return token.contact if token is not None else None


def _sessions():
    return (LiveSession.objects
            .filter(activity__is_active=True)
            .select_related('activity', 'facilitator__contact', 'cause'))


def _facilitator_name(session):
    worker = session.facilitator
    return session.facilitator_name or (
        worker.contact.full_name if worker else '')


def _category(session):
    return session.category or session.activity.get_kind_display()


def _progress_by_session(contact, sessions):
    if contact is None or not sessions:
        return {}
    rows = LiveReplayProgress.objects.filter(
        contact=contact, session__in=sessions)
    return {row.session_id: row for row in rows}


def card_json(session, contact, now, progress=None):
    """A stream as a list row or hub card (designs 9.1, 9.5, 9.10)."""
    activity = session.activity
    status = session.status(now)
    allowed = session.allows(contact)
    replay = None
    if status == 'replay_available':
        replay = {
            'duration_seconds': session.replay_duration_seconds,
            'chapters_count': len(session.chapters()),
            'progress_seconds': progress.position_seconds if progress else 0,
            'completed': bool(progress and progress.completed),
        }
    return {
        'id': activity.id,
        'title': activity.title,
        'status': status,
        'starts_at': activity.starts_at.isoformat(),
        'ends_at': session.ends_at.isoformat(),
        'duration_minutes': activity.duration_minutes,
        'poster_url': session.poster.url if session.poster else '',
        'category': _category(session),
        'facilitator_name': _facilitator_name(session),
        'access': {
            'allowed': allowed,
            'required_tier': session.access_tier,
            'sign_in_required': not allowed and contact is None,
        },
        'viewer_count': (session.live_viewer_count(now)
                         if status == 'live' and session.viewer_count_visible
                         else None),
        'replay': replay,
    }


def _live_now(contact, now):
    rows = _sessions().filter(
        cancelled=False, activity__starts_at__lte=now,
        activity__starts_at__gte=now - timedelta(days=1),
    ).order_by('activity__starts_at')
    return [card_json(s, contact, now) for s in rows if s.status(now) == 'live']


def _upcoming_qs(now):
    return _sessions().filter(
        cancelled=False, activity__starts_at__gt=now,
        activity__starts_at__lte=now + timedelta(days=UPCOMING_DAYS),
    ).order_by('activity__starts_at', 'id')


def _replays_qs(now):
    return _sessions().filter(
        replay_status=LiveSession.ReplayStatus.AVAILABLE,
        replay_published=True, activity__starts_at__lt=now,
    ).exclude(replay_url='').order_by('-activity__starts_at', '-id')


def _replay_rows(contact, now, sessions):
    """Only replays the player would play now (available_until respected)."""
    sessions = [s for s in sessions if s.status(now) == 'replay_available']
    progress = _progress_by_session(contact, sessions)
    return [card_json(s, contact, now, progress.get(s.id)) for s in sessions]


def _categories(sessions):
    seen = []
    for session in sessions:
        name = _category(session)
        if name and name not in seen:
            seen.append(name)
    return seen


class LiveHubView(APIView):
    """GET live/ — the Live hub (9.1): what is on now, what is next,
    recent replays."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [AllowAny]

    def get(self, request):
        now = timezone.now()
        contact = _contact(request)
        upcoming = list(_upcoming_qs(now)[:HUB_UPCOMING])
        replays = list(_replays_qs(now)[:HUB_REPLAYS * 2])
        return Response({
            'live_now': _live_now(contact, now),
            'upcoming': [card_json(s, contact, now) for s in upcoming],
            'replays': _replay_rows(contact, now, replays)[:HUB_REPLAYS],
        })


class LiveUpcomingView(APIView):
    """GET live/upcoming/?category= — upcoming streams (9.5), the next
    60 days; the app groups them by day."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [AllowAny]

    def get(self, request):
        now = timezone.now()
        contact = _contact(request)
        sessions = list(_upcoming_qs(now)[:UPCOMING_LIMIT * 2])
        categories = _categories(sessions)
        wanted = str(request.query_params.get('category') or '').strip()
        if wanted:
            sessions = [s for s in sessions if _category(s) == wanted]
        return Response({
            'results': [card_json(s, contact, now)
                        for s in sessions[:UPCOMING_LIMIT]],
            'categories': categories,
        })


class LiveReplayLibraryView(APIView):
    """GET live/replays/?category=&page= — the replay library (9.10).

    Replays the reader cannot open are listed with their access tier, as
    the Learn library lists locked teachings; the player explains the
    gate (9.13)."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [AllowAny]

    def get(self, request):
        now = timezone.now()
        contact = _contact(request)
        sessions = [s for s in _replays_qs(now)
                    if s.status(now) == 'replay_available']
        categories = _categories(sessions)
        wanted = str(request.query_params.get('category') or '').strip()
        if wanted:
            sessions = [s for s in sessions if _category(s) == wanted]
        try:
            page = max(1, int(request.query_params.get('page') or 1))
        except (TypeError, ValueError):
            page = 1
        start = (page - 1) * REPLAY_PAGE
        chunk = sessions[start:start + REPLAY_PAGE]
        return Response({
            'results': _replay_rows(contact, now, chunk),
            'categories': categories,
            'next_page': page + 1 if start + REPLAY_PAGE < len(sessions) else None,
        })


class LiveReplayProgressView(APIView):
    """POST events/<id>/replay-progress/ {position_seconds, completed?} —
    where a member stopped in a replay (9.12). The app also keeps it on
    the device, so a guest resumes too."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsSignedIn]

    def post(self, request, event_id):
        session = _sessions().filter(activity_id=event_id).first()
        if session is None:
            return Response({'detail': 'Event not found.'}, status=404)
        if not session.allows(request.auth.contact):
            return Response({'detail': 'Access required.'}, status=403)
        try:
            position = max(0, int(request.data.get('position_seconds') or 0))
        except (TypeError, ValueError):
            return Response({'position_seconds': 'Send whole seconds.'},
                            status=400)
        if session.replay_duration_seconds:
            position = min(position, session.replay_duration_seconds)
        completed = gifts._truthy(request.data.get('completed', False))
        row, _created = LiveReplayProgress.objects.update_or_create(
            session=session, contact=request.auth.contact,
            defaults={'position_seconds': position, 'completed': completed})
        return Response({'position_seconds': row.position_seconds,
                         'completed': row.completed})


# --- Giving during a stream (9.8) -----------------------------------------

def giving_json(session):
    """The give sheet's data, part of the player's payload."""
    if not session.giving_enabled:
        return {'enabled': False}
    cause = session.cause if session.cause and session.cause.is_active else None
    totals = Donation.objects.filter(
        live_session=session, status=Donation.Status.COMPLETED,
    ).aggregate(total=Sum('amount'), count=Count('id'))
    return {
        'enabled': True,
        'currency': 'GHS',
        'suggested_amounts': list(SUGGESTED_AMOUNTS),
        'cause': {
            'id': cause.id,
            'title': cause.title,
            'slug': cause.slug,
            'type': cause.type,
            'goal_amount': str(cause.goal_amount),
            'raised_amount': str(cause.raised_amount),
            'progress_percent': cause.progress_percent,
        } if cause else None,
        'session_gift_count': totals['count'] or 0,
        'session_total': str(totals['total'] or 0),
    }


class LiveGiveView(APIView):
    """POST events/<id>/give/ {amount, channel?, email?, is_anonymous?} ->
    Paystack authorization_url, reference and callback_url.

    The stream's cause (or general giving), the stream, the member and the
    anonymous choice go into the transaction's metadata; the gift is then
    recorded by `causes.services.record_paystack_donation` from the status
    check below or the webhook, whichever comes first."""

    authentication_classes = [MobileTokenAuthentication]  # optional
    permission_classes = [AllowAny]

    def post(self, request, event_id):
        session = _sessions().filter(activity_id=event_id).first()
        if session is None:
            return Response({'detail': 'Event not found.'}, status=404)
        if not session.giving_enabled or session.cancelled:
            return Response({'code': 'giving_off',
                             'detail': 'Giving is closed for this stream.'},
                            status=409)
        contact = _contact(request)

        try:
            amount = Decimal(str(request.data.get('amount', '0')))
        except (InvalidOperation, TypeError):
            amount = Decimal('0')
        if amount < MIN_GIFT or amount > MAX_GIFT:
            return Response({'amount': 'Enter an amount from GHS 1 to GHS 100,000.'},
                            status=400)
        amount = amount.quantize(Decimal('0.01'))

        email = str(request.data.get('email') or '').strip()
        if contact is not None and contact.email:
            email = contact.email
        try:
            validate_email(email)
        except DjangoValidationError:
            return Response({'email': 'Enter an email for the receipt.'},
                            status=400)

        channel = str(request.data.get('channel') or '').strip()
        if channel and channel not in CHANNELS:
            return Response({'channel': f'Choose one of: {", ".join(CHANNELS)}.'},
                            status=400)

        anonymous = gifts._truthy(request.data.get('is_anonymous', False))
        metadata = {
            'kind': 'donation',
            'live_event_id': session.activity_id,
            'is_anonymous': anonymous,
            'custom_fields': [
                {'display_name': 'Live stream', 'variable_name': 'live_event_id',
                 'value': session.activity_id},
            ],
        }
        cause = session.cause if session.cause and session.cause.is_active else None
        if cause is not None:
            metadata['cause_id'] = cause.id
            metadata['custom_fields'].append(
                {'display_name': 'Cause', 'variable_name': 'cause_id',
                 'value': cause.id})
        if contact is not None:
            metadata['contact_id'] = contact.id

        callback_url = payment_return_url(request)
        data = initialize_transaction(
            email, int(amount * 100), metadata=metadata,
            callback_url=callback_url, channels=[channel] if channel else None)
        if data is None:
            return Response({'detail': 'Could not start payment.'}, status=502)
        return Response({
            'authorization_url': data['authorization_url'],
            'reference': data['reference'],
            'callback_url': callback_url,
            'channel': channel,
            'amount': str(amount),
            'currency': 'GHS',
        })


def _masked(value):
    value = value or ''
    return value if len(value) <= 8 else f'{value[:4]}•••{value[-3:]}'


def gift_status_json(reference, *, state, amount='0', currency='GHS',
                     channel='', failure=None, last4=''):
    """The shape the app's shared checkout polls (as
    `programs_api.payment_status_json`)."""
    failure = failure or {}
    failed = state == 'failed'
    return {
        'reference': reference,
        'state': state,
        'reason': failure.get('status', '') if failed else '',
        'failure_message': failure.get('gateway_response', '') if failed else '',
        # Only a declined card is known to have taken nothing (D-231).
        'no_money_taken': failed and failure.get('status') == 'failed'
        and (failure.get('channel') or channel) == 'card',
        'channel': failure.get('channel') or channel,
        'amount': str(amount),
        'currency': currency,
        'expires_at': None,
        'hold_active': False,
        'receipt_number': '',
        'paystack_reference': _masked(reference),
        'payment': {'channel': channel, 'last4': last4}
        if state == 'confirmed' else None,
    }


def _confirmed(donation, reference):
    return gift_status_json(
        reference, state='confirmed', amount=donation.amount,
        currency=donation.currency, channel='')


class LiveGiftStatusView(APIView):
    """GET events/<id>/give/<reference>/status/ — polled by the checkout
    while a gift is confirmed (7.19 reused). Asks Paystack at most every
    few seconds and records a successful gift exactly as the webhook does.
    The app never decides "paid" itself."""

    authentication_classes = [MobileTokenAuthentication]  # optional
    permission_classes = [AllowAny]

    def get(self, request, event_id, reference):
        reference = str(reference).strip()[:100]
        session = _sessions().filter(activity_id=event_id).first()
        if session is None or not reference:
            return Response({'detail': 'Not found.'}, status=404)

        existing = Donation.objects.filter(paystack_reference=reference).first()
        if existing is not None:
            if existing.live_session_id not in (None, session.id):
                return Response({'detail': 'Not found.'}, status=404)
            return Response(_confirmed(existing, reference))

        if gifts.reference_not_a_gift(reference):
            return Response({'detail': 'Not found.'}, status=404)

        failure_key = f'live-gift-failure:{reference}'
        # One Paystack call per interval, however many polls arrive.
        if not cache.add(f'live-gift-check:{reference}', 1, STATUS_CHECK_SECONDS):
            failure = cache.get(failure_key)
            state = 'failed' if failure else 'pending'
            return Response(gift_status_json(reference, state=state,
                                             failure=failure))

        failure = {}
        tx = verify_transaction(reference, failure=failure)
        if tx is None:
            if failure.get('status') in FINAL_FAILURES:
                cache.set(failure_key, failure, 60 * 60)
                return Response(gift_status_json(
                    reference, state='failed', failure=failure))
            return Response(gift_status_json(reference, state='pending'))

        given_during = gifts.metadata_value(tx, 'live_event_id')
        if str(given_during or '') != str(session.activity_id) or \
                gifts.is_not_a_gift(tx, reference):
            return Response({'detail': 'Not found.'}, status=404)

        donation, _created = gifts.record_paystack_donation(
            tx, reference,
            fallback_contact=_contact(request),
        )
        authorization = tx.get('authorization') or {}
        return Response(gift_status_json(
            reference, state='confirmed', amount=donation.amount,
            currency=donation.currency, channel=str(tx.get('channel') or ''),
            last4=str(authorization.get('last4') or '')))
