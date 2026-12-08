"""Mobile Upcoming Activities (designs 37–41).

A keyset-paginated browse over scheduled activities, with a week selector, a
calendar density view, primary and advanced filters, search, reminders,
saves and registration.

Two rules this module is built around:

* **Status is derived here, never in the app.** `registration.state`,
  `access.allowed`, `is_live_now` and the rest are strings the client
  renders; it does not recompute them from dates it may have skewed clocks
  for. `server_time` rides along so the app can show an honest countdown.
* **Destinations are identifiers, not routes.** An item says
  `{"type": "live", "event_id": 12}`; the app maps that to its own router.

Visibility follows the two tiers. A guest sees public activities only; a
signed-in student sees those and the gated ones, open. `access.allowed`
still carries a locked state, for a direct link or a contact whose
approval has lapsed, but nothing gated is advertised to a guest. See
`tiers.py` for the rules and why.
"""
import base64
from datetime import datetime, time, timedelta

from django.db.models import Q
from django.utils import timezone
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from activities import recurrence
from activities.models import (Activity, ActivityRegistration,
                               ActivityReminder, ActivitySave)
from centres.models import Centre
from programs.models import Program

from . import tiers
from .authentication import IsSignedIn, MobileTokenAuthentication

# How far ahead the unfiltered feed looks, and how soon before start a live
# session is flagged "starting soon".
FEED_WINDOW_DAYS = 120
STARTING_SOON_MINUTES = 60
# An activity stays in the feed for its whole run and lingers this long
# after it ends, so someone arriving late still finds it.
GRACE_AFTER_END = timedelta(minutes=30)

DEFAULT_LIMIT = 20
MAX_LIMIT = 50

PRIMARY_FILTERS = ('all', 'live', 'online', 'in_person')
CATEGORIES = tuple(Activity.Category.values)


# --------------------------------------------------------------------------
# visibility
# --------------------------------------------------------------------------

def _audiences_for(contact):
    """Audiences a caller may *attend*. Used by the home screens, which
    advertise nothing the reader cannot walk into."""
    return tiers.attendable_audiences(contact)


def _visible_audiences(contact):
    """Audiences a caller may *see*, locked ones included."""
    return tiers.visible_audiences(contact)


def _may_attend(activity, contact):
    return tiers.may_open(activity.audience, contact)


def _access_json(activity, contact):
    allowed = _may_attend(activity, contact)
    if allowed:
        reason = ''
    elif contact is None:
        reason = 'sign_in'
    else:
        # Signed in but not approved — an inactive contact. Not something
        # the reader can fix by signing in again, so it says so.
        reason = 'students_only'
    return {
        'allowed': allowed,
        'required_audience': activity.audience,
        'sign_in_required': not allowed and contact is None,
        'reason': reason,
    }


# --------------------------------------------------------------------------
# compact home-card shape
#
# The member and student home screens show a single "Live & upcoming" card
# and read a deliberately smaller payload than the browse list. Keeping it
# here means both screens agree on what "live soon" means.
# --------------------------------------------------------------------------

def _activity_json(activity, now, reminded_ids):
    delta = activity.starts_at - now
    live_soon = (
        activity.kind == Activity.Kind.LIVE
        and delta <= timedelta(minutes=STARTING_SOON_MINUTES)
    )
    return {
        'kind': activity.kind,
        'activity_id': activity.id,
        'program_slug': None,
        'title': activity.title,
        'description': activity.description,
        'starts_at': activity.starts_at.isoformat(),
        'all_day': activity.all_day,
        'duration_minutes': activity.duration_minutes,
        'venue': activity.venue,
        'audience': activity.audience,
        'live_soon': live_soon,
        'reminder_set': activity.id in reminded_ids,
    }


def _program_json(program, reminded_slugs):
    return {
        'kind': 'programme',
        'activity_id': None,
        'program_slug': program.slug,
        'title': program.title,
        'description': program.description,
        # Programmes carry a date, not a time — midnight local, all_day.
        'starts_at': program.starts_on.isoformat(),
        'all_day': True,
        'duration_minutes': None,
        'venue': program.venue or program.location,
        'audience': program.audience,
        'live_soon': False,
        'reminder_set': program.slug in reminded_slugs,
    }


# --------------------------------------------------------------------------
# cursor
# --------------------------------------------------------------------------

def encode_cursor(activity):
    raw = f'{activity.starts_at.isoformat()}|{activity.id}'
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip('=')


def decode_cursor(value):
    """-> (starts_at, id), or None when the cursor is unusable.

    A bad cursor is not an error: the client gets page one rather than a
    dead end it cannot recover from without clearing its state.
    """
    if not value:
        return None
    try:
        padded = value + '=' * (-len(value) % 4)
        raw = base64.urlsafe_b64decode(padded.encode()).decode()
        stamp, _, ident = raw.rpartition('|')
        return datetime.fromisoformat(stamp), int(ident)
    except (ValueError, TypeError, UnicodeDecodeError):
        return None


# --------------------------------------------------------------------------
# serialisation
# --------------------------------------------------------------------------

def _facilitator_json(activity):
    worker = activity.facilitator
    name = activity.facilitator_name or (
        worker.contact.full_name if worker else '')
    if not name:
        return None
    portrait = ''
    session = getattr(activity, 'live_session', None)
    if session is not None and session.facilitator_portrait:
        portrait = session.facilitator_portrait.url
    return {
        'display_name': name,
        'role': worker.role if worker else '',
        # Only an approved portrait is sent; without one the app draws
        # initials rather than attaching a stock face to a real person.
        'avatar_url': portrait,
        'verified': worker is not None,
    }


def _location_line(activity):
    if activity.activity_format == Activity.Format.ONLINE:
        return activity.online_platform or 'Online'
    parts = [p for p in (activity.venue, activity.city) if p]
    line = ', '.join(parts)
    if activity.activity_format == Activity.Format.HYBRID:
        platform = activity.online_platform or 'Online'
        return f'{line} + {platform}' if line else platform
    return line


def _fee_json(activity):
    if activity.is_free:
        return {'free': True, 'amount': None, 'currency': '', 'display': ''}
    amount = activity.fee_amount
    currency = activity.fee_currency or 'GHS'
    # Whole amounts read better without the trailing zeros on a card.
    text = (f'{amount:.0f}' if amount == amount.to_integral_value()
            else f'{amount:.2f}')
    return {
        'free': False,
        'amount': str(amount),
        'currency': currency,
        'display': f'{currency} {text}',
    }


def _registration_json(activity, now, my_status):
    return {
        'required': activity.registration_required,
        'state': activity.registration_state(now),
        'capacity': activity.capacity,
        'seats_left': activity.seats_left(),
        'opens_at': (activity.registration_opens_at.isoformat()
                     if activity.registration_opens_at else None),
        'closes_at': (activity.registration_closes_at.isoformat()
                      if activity.registration_closes_at else None),
        'waitlist_enabled': activity.waitlist_enabled,
        'external_url': activity.external_registration_url,
        'my_status': my_status,
    }


def _destination(activity):
    """A stable identifier the app maps to a route of its own choosing."""
    if activity.kind == Activity.Kind.LIVE and hasattr(
            activity, 'live_session'):
        return {'type': 'live', 'event_id': activity.id}
    return {'type': 'activity', 'event_id': activity.id}


def _centre_json(centre):
    """The hosting centre — name and address for the venue row, the
    coordinates for Directions, the leader for the leader row (8.3)."""
    if centre is None:
        return None
    return {
        'id': centre.id,
        'name': centre.name,
        'location': centre.location,
        'address': centre.address,
        'country': centre.country,
        'latitude': (float(centre.latitude)
                     if centre.latitude is not None else None),
        'longitude': (float(centre.longitude)
                      if centre.longitude is not None else None),
        'leader_name': centre.leader_name,
        'leader_title': centre.leader_title,
    }


def _recurrence_json(activity):
    """Structured, so the app writes "Every Sunday · 8:00" in the reader's
    language; `text` is the English fallback."""
    if not activity.is_recurring:
        return None
    local = timezone.localtime(activity.starts_at)
    return {
        'frequency': 'weekly' if activity.repeats_weekly else 'yearly',
        'weekday': local.isoweekday(),
        'time': None if activity.all_day else f'{local:%H:%M}',
        'until': (activity.repeat_until.isoformat()
                  if activity.repeat_until else None),
        'text': activity.recurrence_text(),
    }


def _online_join_json(activity, contact, my_status):
    """Whether this caller gets the joining link (8.3, hybrid info).

    The link goes only to someone who may attend and — when registration
    is required — holds a place, so it cannot be passed round from a
    public listing.
    """
    if not activity.is_online:
        return {'available': False, 'url': '', 'platform': '',
                'reason': 'not_online'}
    platform = activity.online_platform
    if not _may_attend(activity, contact):
        return {'available': False, 'url': '', 'platform': platform,
                'reason': 'sign_in' if contact is None else 'not_allowed'}
    if (activity.registration_required
            and my_status != ActivityRegistration.Status.REGISTERED):
        return {'available': False, 'url': '', 'platform': platform,
                'reason': 'register'}
    if not activity.online_url:
        return {'available': False, 'url': '', 'platform': platform,
                'reason': 'no_link'}
    return {'available': True, 'url': activity.online_url,
            'platform': platform, 'reason': ''}


def _occurrence_key(entry_id, starts_at):
    return f'{entry_id}:{timezone.localtime(starts_at).date().isoformat()}'


def activity_json(activity, now, *, contact=None, reminded_ids=(),
                  saved_ids=(), registrations=None, starts_at=None,
                  ends_at=None):
    """One activity — or one occurrence of a repeating one, when
    `starts_at`/`ends_at` name it."""
    registrations = registrations or {}
    starts_at = starts_at or activity.starts_at
    ends_at = ends_at or activity.ends_at or (
        starts_at + timedelta(minutes=activity.duration_minutes))
    category = activity.category or activity.derived_category()
    my_status = registrations.get(activity.id)
    return {
        'id': activity.id,
        'occurrence_key': _occurrence_key(activity.id, starts_at),
        'kind': activity.kind,
        'activity_type': activity.activity_type,
        'activity_type_label': activity.get_activity_type_display(),
        'category': category,
        'category_label': dict(Activity.Category.choices).get(category, ''),
        'title': activity.title,
        'summary': activity.description,
        'starts_at': starts_at.isoformat(),
        'ends_at': ends_at.isoformat(),
        'all_day': activity.all_day,
        'duration_minutes': activity.duration_minutes,
        'format': activity.activity_format,
        'format_label': activity.get_activity_format_display(),
        'venue': activity.venue,
        'city': activity.city,
        'country': activity.country,
        'online_platform': activity.online_platform,
        'location_line': _location_line(activity),
        'centre': _centre_json(activity.centre),
        'program': ({'slug': activity.program.slug,
                     'title': activity.program.title}
                    if activity.program_id else None),
        'recurrence': _recurrence_json(activity),
        'online_join': _online_join_json(activity, contact, my_status),
        'facilitator': _facilitator_json(activity),
        'language': activity.language,
        'image_url': activity.image.url if activity.image else '',
        'image_key': activity.image_key,
        'audience': activity.audience,
        'access': _access_json(activity, contact),
        'registration': _registration_json(activity, now, my_status),
        'fee': _fee_json(activity),
        # The server flag stays for older apps; the app now keeps event
        # reminders on the device (D-202, D-238).
        'reminder_set': activity.id in reminded_ids,
        'saved': activity.id in saved_ids,
        'cancelled': activity.cancelled,
        'rescheduled_note': activity.rescheduled_note,
        'is_live_now': (
            activity.kind == Activity.Kind.LIVE
            and not activity.cancelled
            and starts_at <= now < ends_at),
        'starting_soon': (
            not activity.cancelled
            and now < starts_at <= now + timedelta(
                minutes=STARTING_SOON_MINUTES)),
        'destination': _destination(activity),
    }


def programme_entry_json(entry, now, *, contact=None,
                         reminded_program_ids=()):
    """A programme's dates in the shape of an activity row (D-236).

    Registration, price and the joining link belong to the programme's own
    page, which the destination opens.
    """
    program = entry.program
    allowed = tiers.may_open(program.audience, contact)
    if program.is_online and (program.venue or program.location):
        fmt = Activity.Format.HYBRID
    elif program.is_online:
        fmt = Activity.Format.ONLINE
    else:
        fmt = Activity.Format.IN_PERSON
    location = ', '.join(p for p in (program.venue, program.location) if p)
    if fmt == Activity.Format.ONLINE:
        location = 'Online'
    days = max((entry.ends_at - entry.starts_at).days, 1)
    return {
        'id': entry.id,
        'occurrence_key': _occurrence_key(entry.id, entry.starts_at),
        'kind': 'programme',
        'activity_type': program.program_type,
        'activity_type_label': program.get_program_type_display(),
        'category': Activity.Category.PROGRAMME,
        'category_label': Activity.Category.PROGRAMME.label,
        'title': program.title,
        'summary': program.summary or program.description,
        'starts_at': entry.starts_at.isoformat(),
        'ends_at': entry.ends_at.isoformat(),
        'all_day': True,
        'duration_minutes': days * 24 * 60,
        'format': fmt,
        'format_label': dict(Activity.Format.choices)[fmt],
        'venue': program.venue,
        'city': program.location,
        'country': '',
        'online_platform': '',
        'location_line': location,
        'centre': _centre_json(program.centre),
        'program': {'slug': program.slug, 'title': program.title},
        'recurrence': None,
        'online_join': {'available': False, 'url': '', 'platform': '',
                        'reason': 'programme'},
        'facilitator': None,
        'language': '',
        'image_url': program.image.url if program.image else '',
        'image_key': 'retreat',
        'audience': program.audience,
        'access': {
            'allowed': allowed,
            'required_audience': program.audience,
            'sign_in_required': not allowed and contact is None,
            'reason': ('' if allowed else
                       'sign_in' if contact is None else 'students_only'),
        },
        'registration': {
            'required': False, 'state': 'not_required', 'capacity': None,
            'seats_left': None, 'opens_at': None, 'closes_at': None,
            'waitlist_enabled': False, 'external_url': '', 'my_status': None,
        },
        'fee': {'free': False, 'amount': None, 'currency': '',
                'display': ''},
        'reminder_set': program.id in reminded_program_ids,
        'saved': False,
        'cancelled': False,
        'rescheduled_note': '',
        'is_live_now': False,
        'starting_soon': False,
        'destination': {'type': 'programme', 'event_id': entry.id,
                        'program_slug': program.slug},
    }


def entry_json(entry, now, **kwargs):
    reminded_program_ids = kwargs.pop('reminded_program_ids', ())
    if isinstance(entry, recurrence.ProgrammeEntry):
        return programme_entry_json(
            entry, now, contact=kwargs.get('contact'),
            reminded_program_ids=reminded_program_ids)
    return activity_json(entry.activity, now, starts_at=entry.starts_at,
                         ends_at=entry.ends_at, **kwargs)


# --------------------------------------------------------------------------
# query building
# --------------------------------------------------------------------------

def _parse_date(value):
    try:
        return datetime.fromisoformat(value).date()
    except (TypeError, ValueError):
        return None


def _day_bounds(day):
    """Local midnight-to-midnight for a date, as aware datetimes.

    Grouping happens in the *viewer's* timezone, so an activity at 23:30
    does not slide into the next day the way a naive UTC cut would.
    """
    tz = timezone.get_current_timezone()
    start = timezone.make_aware(datetime.combine(day, time.min), tz)
    return start, start + timedelta(days=1)


def _base_queryset(contact, now):
    return (Activity.objects
            .filter(is_active=True,
                    audience__in=_visible_audiences(contact))
            .select_related('facilitator__contact', 'live_session',
                            'centre', 'program')
            .order_by('starts_at', 'id'))


def _apply_filters(qs, params, contact):
    primary = params.get('filter', 'all')
    if primary not in PRIMARY_FILTERS:
        primary = 'all'
    if primary == 'live':
        qs = qs.filter(kind=Activity.Kind.LIVE)
    elif primary == 'online':
        # Hybrid is genuinely both, so it answers to either chip.
        qs = qs.filter(activity_format__in=[
            Activity.Format.ONLINE, Activity.Format.HYBRID])
    elif primary == 'in_person':
        qs = qs.filter(activity_format__in=[
            Activity.Format.IN_PERSON, Activity.Format.HYBRID])

    types = [t for t in params.get('types', '').split(',') if t]
    if types:
        qs = qs.filter(activity_type__in=types)

    languages = [t for t in params.get('languages', '').split(',') if t]
    if languages:
        qs = qs.filter(language__in=languages)

    fee = params.get('fee')
    if fee == 'free':
        qs = qs.filter(Q(fee_amount__isnull=True) | Q(fee_amount__lte=0))
    elif fee == 'paid':
        qs = qs.filter(fee_amount__gt=0)

    if params.get('access') == 'open_to_me':
        if contact is None:
            qs = qs.filter(audience=Activity.Audience.PUBLIC)
        else:
            # Narrow to exactly what this caller may open, so the filter
            # never promises something they would be refused.
            qs = qs.filter(audience__in=tiers.attendable_audiences(contact))

    query = (params.get('q') or '').strip()
    if query:
        qs = qs.filter(
            Q(title__icontains=query)
            | Q(description__icontains=query)
            | Q(venue__icontains=query)
            | Q(city__icontains=query)
            | Q(facilitator_name__icontains=query)
            | Q(facilitator__contact__full_name__icontains=query))
    return qs, primary


# --------------------------------------------------------------------------
# events scope (design 8): category, centre, special days, programmes
# --------------------------------------------------------------------------

def _flag(params, name, default):
    raw = params.get(name)
    if raw is None or raw == '':
        return default
    return str(raw).lower() in ('1', 'true', 'yes', 'on')


class EventScope:
    """What the events filters ask for, read once from the query.

    * `category` — comma-separated categories (centre, online, programme,
      special_day); none means all.
    * `centre` — a centre id, or `mine` for the signed-in contact's centre.
      "My centre" with no centre (or signed out) matches nothing, and the
      response says `my_centre: null` so the app can explain why.
    * `include_special_days` — default true; false leaves them out unless
      `category` asks for them by name.
    """

    def __init__(self, params, contact):
        raw = [c for c in (params.get('category') or '').split(',') if c]
        self.categories = {c for c in raw if c in CATEGORIES} or None
        self.include_special_days = _flag(
            params, 'include_special_days', True)
        self.centre_requested = bool(params.get('centre'))
        self.centre_id = None
        self.my_centre = None
        centre = params.get('centre')
        if centre == 'mine':
            self.my_centre = getattr(contact, 'centre', None)
            self.centre_id = self.my_centre.id if self.my_centre else None
        elif centre:
            try:
                self.centre_id = int(centre)
            except (TypeError, ValueError):
                self.centre_id = None

    @property
    def matches_nothing(self):
        return self.centre_requested and self.centre_id is None

    def wants(self, category):
        if self.categories is not None:
            return category in self.categories
        if category == Activity.Category.SPECIAL_DAY:
            return self.include_special_days
        return True

    def apply(self, qs):
        if self.matches_nothing:
            return qs.none()
        wanted = [c for c in CATEGORIES if self.wants(c)]
        qs = qs.filter(category__in=wanted)
        if self.centre_id is not None:
            qs = qs.filter(centre_id=self.centre_id)
        return qs


def _programmes(contact, params, scope, primary):
    """Published programmes that belong in this listing (D-236)."""
    if scope.matches_nothing or not scope.wants(Activity.Category.PROGRAMME):
        return Program.objects.none()
    # Activity-only filters say nothing about a programme, so asking for
    # one leaves programmes out rather than letting them slip through.
    if (primary == 'live' or params.get('types') or params.get('languages')
            or params.get('fee')):
        return Program.objects.none()
    audiences = (tiers.attendable_audiences(contact)
                 if params.get('access') == 'open_to_me'
                 else _visible_audiences(contact))
    qs = (Program.objects
          .filter(is_published=True, starts_on__isnull=False,
                  audience__in=audiences)
          .select_related('centre'))
    if primary == 'online':
        qs = qs.filter(is_online=True)
    elif primary == 'in_person':
        qs = qs.filter(Q(is_online=False) | ~Q(venue='') | ~Q(location=''))
    if scope.centre_id is not None:
        qs = qs.filter(centre_id=scope.centre_id)
    query = (params.get('q') or '').strip()
    if query:
        qs = qs.filter(Q(title__icontains=query)
                       | Q(summary__icontains=query)
                       | Q(venue__icontains=query)
                       | Q(location__icontains=query))
    return qs


def build_entries(qs, programmes, lower, upper):
    """Every occurrence and programme entry overlapping [lower, upper),
    soonest first, ties by id — the order the cursor pages over.

    One-off activities are narrowed in the database; repeating ones are
    fetched as series and expanded here (activities/recurrence.py).
    """
    one_off = qs.filter(repeats_weekly=False, repeats_yearly=False,
                        ends_at__gt=lower, starts_at__lt=upper)
    series = qs.filter(Q(repeats_weekly=True) | Q(repeats_yearly=True),
                       starts_at__lt=upper).filter(
        Q(repeat_until__isnull=True)
        | Q(repeat_until__gte=timezone.localtime(lower).date()))
    entries = []
    for activity in one_off:
        entries.extend(recurrence.occurrences(activity, lower, upper))
    for activity in series:
        entries.extend(recurrence.occurrences(activity, lower, upper))
    lower_day = timezone.localtime(lower).date()
    for program in programmes.filter(
            Q(ends_on__gte=lower_day)
            | Q(ends_on__isnull=True, starts_on__gte=lower_day)):
        entry = recurrence.programme_entry(program, lower, upper)
        if entry is not None:
            entries.append(entry)
    entries.sort(key=lambda e: e.sort_key)
    return entries


class UpcomingActivitiesView(APIView):
    """GET /activities/upcoming/ — the browsable schedule, soonest first.

    Query: `from`/`to` (local dates), `filter` (all|live|online|in_person),
    `category`, `centre` (id | mine), `include_special_days`, `types`,
    `languages`, `fee` (free|paid), `access` (open_to_me), `q`, `cursor`,
    `limit`.

    Repeating activities come back once per occurrence in the range (each
    with its own `starts_at` and `occurrence_key`), and published
    programmes as programme-category entries (D-236).
    """

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [AllowAny]

    def get(self, request):
        token = getattr(request, 'auth', None)
        contact = token.contact if token is not None else None
        now = timezone.now()
        params = request.query_params

        scope = EventScope(params, contact)
        qs = _base_queryset(contact, now)
        qs, primary = _apply_filters(qs, params, contact)
        qs = scope.apply(qs)

        from_date = _parse_date(params.get('from'))
        to_date = _parse_date(params.get('to'))
        # The floor is on the *end* of an occurrence, not its start: a
        # three-hour sitting that began two hours ago is still happening.
        lower = now - GRACE_AFTER_END
        if from_date:
            day_start, _ = _day_bounds(from_date)
            # A day that is already over reads as empty rather than as a
            # list of things that have finished: this screen is *upcoming*.
            lower = max(lower, day_start)
        if to_date:
            _, upper = _day_bounds(to_date)
        else:
            upper = now + timedelta(days=FEED_WINDOW_DAYS)

        entries = build_entries(
            qs, _programmes(contact, params, scope, primary), lower, upper)
        if from_date:
            # Something that began before the chosen day is not on it.
            day_start, _ = _day_bounds(from_date)
            entries = [e for e in entries if e.starts_at >= day_start]

        # Filter facets are counted before pagination, over the same window.
        facets = self._facets(entries)

        cursor = decode_cursor(params.get('cursor'))
        # The banner belongs to the unfiltered, unpaged first view only: a
        # featured card floating above a filtered list is a lie about what
        # the filter matched.
        featured = (None if cursor is not None
                    else self._featured(contact, now))
        if featured is not None:
            # It is on screen already, in the banner.
            entries = [e for e in entries if e.id != featured.id]

        if cursor is not None:
            entries = [e for e in entries if e.sort_key > cursor]

        try:
            limit = min(int(params.get('limit', DEFAULT_LIMIT)), MAX_LIMIT)
        except (TypeError, ValueError):
            limit = DEFAULT_LIMIT
        limit = max(limit, 1)

        page = entries[:limit + 1]
        has_more = len(page) > limit
        page = page[:limit]

        activities = [e.activity for e in page
                      if isinstance(e, recurrence.Occurrence)]
        personal_rows = activities + ([featured] if featured else [])
        reminded, saved, registrations = self._personal(
            contact, personal_rows)
        reminded_programs = _reminded_programmes(contact, page)
        results = [
            entry_json(e, now, contact=contact, reminded_ids=reminded,
                       saved_ids=saved, registrations=registrations,
                       reminded_program_ids=reminded_programs)
            for e in page
        ]

        payload = {
            'server_time': now.isoformat(),
            'timezone': str(timezone.get_current_timezone()),
            'applied_filter': primary,
            'results': results,
            'next_cursor': encode_cursor(page[-1]) if has_more and page
                           else None,
            'available_filters': facets,
            'featured_activity': None,
        }
        if params.get('centre') == 'mine':
            payload['my_centre'] = _centre_json(scope.my_centre)
        if featured is not None:
            banner = activity_json(
                featured, now, contact=contact, reminded_ids=reminded,
                saved_ids=saved, registrations=registrations)
            banner['featured_blurb'] = featured.featured_blurb
            payload['featured_activity'] = banner
        return Response(payload)

    def _facets(self, entries):
        types, languages, formats = {}, {}, {}
        for entry in entries:
            if not isinstance(entry, recurrence.Occurrence):
                continue
            activity = entry.activity
            types[activity.activity_type] = types.get(
                activity.activity_type, 0) + 1
            if activity.language:
                languages[activity.language] = languages.get(
                    activity.language, 0) + 1
            fmt = activity.activity_format
            formats[fmt] = formats.get(fmt, 0) + 1
        labels = dict(Activity.ActivityType.choices)
        format_labels = dict(Activity.Format.choices)
        return {
            'types': [
                {'value': value, 'label': labels.get(value, value),
                 'count': count}
                for value, count in sorted(
                    types.items(), key=lambda kv: -kv[1])],
            'languages': [
                {'value': value, 'label': value, 'count': count}
                for value, count in sorted(
                    languages.items(), key=lambda kv: -kv[1])],
            'formats': [
                {'value': value, 'label': format_labels.get(value, value),
                 'count': count}
                for value, count in sorted(
                    formats.items(), key=lambda kv: -kv[1])],
        }

    def _personal(self, contact, activities):
        return _personal(contact, activities)

    def _featured(self, contact, now):
        """The server picks the banner: the soonest flagged one-off activity
        the caller may actually attend. Nothing locked is ever featured."""
        candidates = (_base_queryset(contact, now)
                      .filter(is_featured=True, cancelled=False,
                              repeats_weekly=False, repeats_yearly=False,
                              ends_at__gte=now - GRACE_AFTER_END))
        for activity in candidates[:5]:
            if _may_attend(activity, contact):
                return activity
        return None


def _reminded_programmes(contact, entries):
    """Ids of the programmes among these entries the caller set a
    reminder on, so a programme row shows its bell like an activity's."""
    ids = {e.program.id for e in entries
           if isinstance(e, recurrence.ProgrammeEntry)}
    if contact is None or not ids:
        return set()
    return set(ActivityReminder.objects.filter(
        contact=contact, program_id__in=ids)
        .values_list('program_id', flat=True))


def _personal(contact, activities):
    if contact is None or not activities:
        return set(), set(), {}
    ids = {a.id for a in activities}
    reminded = set(ActivityReminder.objects.filter(
        contact=contact, activity_id__in=ids)
        .values_list('activity_id', flat=True))
    saved = set(ActivitySave.objects.filter(
        contact=contact, activity_id__in=ids)
        .values_list('activity_id', flat=True))
    registrations = dict(ActivityRegistration.objects.filter(
        contact=contact, activity_id__in=ids)
        .values_list('activity_id', 'status'))
    return reminded, saved, registrations


class ActivityCalendarView(APIView):
    """GET /activities/calendar/?month=YYYY-MM — one row per day that has
    something on it, with counts by category for the coloured dots and
    legend (design 8.1): centre, online, programme, special_day.

    Takes the same filters as the list. Repeating activities count on
    every day they happen; a multi-day programme on each of its days.
    """

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [AllowAny]

    def get(self, request):
        token = getattr(request, 'auth', None)
        contact = token.contact if token is not None else None
        now = timezone.now()
        params = request.query_params

        raw = params.get('month') or ''
        try:
            year, month = (int(part) for part in raw.split('-', 1))
            first = datetime(year, month, 1).date()
        except (TypeError, ValueError):
            first = timezone.localdate().replace(day=1)
        lower, upper = recurrence.month_bounds(first)

        scope = EventScope(params, contact)
        qs, primary = _apply_filters(
            _base_queryset(contact, now), params, contact)
        qs = scope.apply(qs)
        entries = build_entries(
            qs, _programmes(contact, params, scope, primary), lower, upper)

        days = {}
        for entry in entries:
            if isinstance(entry, recurrence.ProgrammeEntry):
                category = Activity.Category.PROGRAMME
                all_day, live = True, False
            else:
                activity = entry.activity
                category = activity.category or activity.derived_category()
                all_day = activity.all_day
                live = (activity.kind == Activity.Kind.LIVE
                        and not activity.cancelled)
            for day in recurrence.days_covered(
                    entry.starts_at, entry.ends_at, all_day):
                if day.year != first.year or day.month != first.month:
                    continue
                key = day.isoformat()
                row = days.setdefault(key, {
                    'date': key, 'count': 0, 'has_live': False,
                    'categories': {c: 0 for c in CATEGORIES}})
                row['count'] += 1
                row['categories'][category] += 1
                if live:
                    row['has_live'] = True

        return Response({
            'month': f'{first.year:04d}-{first.month:02d}',
            'server_time': now.isoformat(),
            'timezone': str(timezone.get_current_timezone()),
            'categories': list(CATEGORIES),
            'days': [days[key] for key in sorted(days)],
        })


class ActivityDetailView(APIView):
    """GET /activities/<pk>/ — one activity, same shape as a list row, with
    the centre (address, coordinates, leader), the joining link when the
    caller may have it, and the recurrence (design 8.3).

    A repeating activity is dated at its next occurrence, or at the one on
    `?on=YYYY-MM-DD` when the app opened a particular day.
    """

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [AllowAny]

    def get(self, request, pk):
        token = getattr(request, 'auth', None)
        contact = token.contact if token is not None else None
        now = timezone.now()
        activity = _base_queryset(contact, now).filter(pk=pk).first()
        if activity is None:
            return Response({'detail': 'Activity not found.'}, status=404)
        reminded, saved, registrations = _personal(contact, [activity])
        starts_at = ends_at = None
        if activity.is_recurring:
            on = _parse_date(request.query_params.get('on'))
            lower = (_day_bounds(on)[0] if on
                     else now - GRACE_AFTER_END)
            upper = lower + timedelta(days=400)
            occurrence = next(
                recurrence.occurrences(activity, lower, upper), None)
            if occurrence is not None:
                starts_at, ends_at = occurrence.starts_at, occurrence.ends_at
        payload = activity_json(
            activity, now, contact=contact, reminded_ids=reminded,
            saved_ids=saved, registrations=registrations,
            starts_at=starts_at, ends_at=ends_at)
        payload['server_time'] = now.isoformat()
        return Response(payload)


class CentreEventsView(APIView):
    """GET /centres/<pk>/events/ — a centre's own page of events (8.6).

    `weekly` lists the centre's repeating gatherings once each ("Every
    Sunday · 8:00", with the next date); `upcoming` lists the one-off
    events and programme dates of the next 120 days, soonest first.
    `is_my_centre` says whether it is the signed-in contact's centre.
    """

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [AllowAny]

    UPCOMING_LIMIT = 30

    def get(self, request, pk):
        token = getattr(request, 'auth', None)
        contact = token.contact if token is not None else None
        now = timezone.now()
        centre = Centre.objects.filter(pk=pk, is_active=True).first()
        if centre is None:
            return Response({'detail': 'Centre not found.'}, status=404)

        qs = _base_queryset(contact, now).filter(centre=centre)
        lower = now - GRACE_AFTER_END
        upper = now + timedelta(days=FEED_WINDOW_DAYS)

        weekly = []
        series = qs.filter(repeats_weekly=True).filter(
            Q(repeat_until__isnull=True)
            | Q(repeat_until__gte=timezone.localdate()))
        for activity in series:
            nxt = next(recurrence.occurrences(
                activity, lower, now + timedelta(days=400)), None)
            if nxt is None:
                continue
            weekly.append((nxt, activity))
        weekly.sort(key=lambda pair: (
            timezone.localtime(pair[1].starts_at).isoweekday(),
            timezone.localtime(pair[1].starts_at).time(), pair[1].id))

        one_off = qs.filter(repeats_weekly=False)
        programmes = (Program.objects
                      .filter(is_published=True, starts_on__isnull=False,
                              centre=centre,
                              audience__in=_visible_audiences(contact))
                      .select_related('centre'))
        upcoming = build_entries(one_off, programmes, lower, upper)
        upcoming = upcoming[:self.UPCOMING_LIMIT]

        rows = [occ.activity for occ, _ in weekly] + [
            e.activity for e in upcoming
            if isinstance(e, recurrence.Occurrence)]
        reminded, saved, registrations = _personal(contact, rows)
        kwargs = dict(contact=contact, reminded_ids=reminded,
                      saved_ids=saved, registrations=registrations,
                      reminded_program_ids=_reminded_programmes(
                          contact, upcoming))
        return Response({
            'server_time': now.isoformat(),
            'centre': _centre_json(centre),
            'is_my_centre': bool(
                contact is not None
                and getattr(contact, 'centre_id', None) == centre.id),
            'weekly': [entry_json(occ, now, **kwargs) for occ, _ in weekly],
            'upcoming': [entry_json(e, now, **kwargs) for e in upcoming],
        })


class ReminderToggleView(APIView):
    """POST /activities/reminder/ {activity_id | program_slug} — toggle a
    "remind me". Stored server-side; push delivery lands with FCM."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsSignedIn]

    def post(self, request):
        contact = request.member
        activity_id = request.data.get('activity_id')
        program_slug = request.data.get('program_slug')

        if activity_id:
            activity = Activity.objects.filter(
                pk=activity_id, is_active=True).first()
            if activity is None:
                return Response({'detail': 'Activity not found.'}, status=404)
            existing = ActivityReminder.objects.filter(
                contact=contact, activity=activity)
            if existing.exists():
                existing.delete()
                return Response({'reminder_set': False})
            ActivityReminder.objects.create(contact=contact, activity=activity)
            return Response({'reminder_set': True}, status=201)

        if program_slug:
            program = Program.objects.filter(
                slug=program_slug, is_published=True).first()
            if program is None:
                return Response({'detail': 'Programme not found.'}, status=404)
            existing = ActivityReminder.objects.filter(
                contact=contact, program=program)
            if existing.exists():
                existing.delete()
                return Response({'reminder_set': False})
            ActivityReminder.objects.create(contact=contact, program=program)
            return Response({'reminder_set': True}, status=201)

        return Response(
            {'detail': 'activity_id or program_slug is required.'}, status=400)


class ActivitySaveToggleView(APIView):
    """POST /activities/save/ {activity_id} — toggle a bookmark.

    Saving is deliberately not registering: it holds no seat and tells
    staff nothing.
    """

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsSignedIn]

    def post(self, request):
        contact = request.member
        activity = Activity.objects.filter(
            pk=request.data.get('activity_id'), is_active=True).first()
        if activity is None:
            return Response({'detail': 'Activity not found.'}, status=404)
        existing = ActivitySave.objects.filter(
            contact=contact, activity=activity)
        if existing.exists():
            existing.delete()
            return Response({'saved': False})
        ActivitySave.objects.create(contact=contact, activity=activity)
        return Response({'saved': True}, status=201)


class ActivityRegistrationView(APIView):
    """POST /activities/register/ {activity_id, cancel?} — take or give up
    a place. The server decides between a seat and the waitlist."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsSignedIn]

    def post(self, request):
        contact = request.member
        now = timezone.now()
        activity = Activity.objects.filter(
            pk=request.data.get('activity_id'), is_active=True).first()
        if activity is None:
            return Response({'detail': 'Activity not found.'}, status=404)

        if request.data.get('cancel'):
            ActivityRegistration.objects.filter(
                contact=contact, activity=activity).update(
                    status=ActivityRegistration.Status.CANCELLED)
            return Response({
                'my_status': None,
                'registration': _registration_json(activity, now, None),
            })

        if not _may_attend(activity, contact):
            return Response(
                {'detail': 'This activity is not open to you.'}, status=403)

        state = activity.registration_state(now)
        if state in ('cancelled', 'closed', 'opens_later', 'full'):
            return Response(
                {'detail': 'Registration is not open.', 'state': state},
                status=409)
        if state == 'external':
            return Response(
                {'detail': 'Registration happens off-app.',
                 'external_url': activity.external_registration_url},
                status=409)

        status_value = (ActivityRegistration.Status.WAITLISTED
                        if state == 'waitlist'
                        else ActivityRegistration.Status.REGISTERED)
        registration, created = ActivityRegistration.objects.get_or_create(
            contact=contact, activity=activity,
            defaults={'status': status_value})
        if not created and registration.status != status_value:
            registration.status = status_value
            registration.save(update_fields=['status', 'updated_at'])
        return Response({
            'my_status': registration.status,
            'registration': _registration_json(
                activity, now, registration.status),
        }, status=201 if created else 200)
