"""Centre finder (design 14, D-44–D-48, D-272–D-275).

GET  centres/              the finder: every active centre, with its
                           distance when `lat`/`lng` are given (sorted
                           nearest first), else sorted by country, city and
                           name. Filters: q, country, kind, meets
                           (weekdays|saturday|sunday), wheelchair=1,
                           children=1. Also returns the `countries` and
                           `cities` the search and filter sheet offer.
GET  centres/<pk>/         one centre's page: address, service times, next
                           sitting, leader, contact, office hours, links.
POST/DELETE centres/<pk>/follow/   follow / unfollow (signed in).

Service times are the centre's weekly repeating events (D-273): staff keep
them in the events calendar, so there is one source for "Sundays 8:00".
"""
import math
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.db.models import Q
from django.utils import timezone
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from activities import recurrence
from activities.models import Activity
from centres.models import Centre, CentreFollow
from programs.models import Program

from . import tiers
from .activities_api import _visible_audiences
from .authentication import IsSignedIn, MobileTokenAuthentication

KINDS = ('centre', 'home_circle', 'retreat_house')
MEETS = {
    'weekdays': {1, 2, 3, 4, 5},
    'saturday': {6},
    'sunday': {7},
}
UPCOMING_WINDOW_DAYS = 120


def haversine_km(lat1, lng1, lat2, lng2):
    """Great-circle distance in kilometres."""
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def _float(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _origin(params):
    lat, lng = _float(params.get('lat')), _float(params.get('lng'))
    if lat is None or lng is None or not (-90 <= lat <= 90) or not (-180 <= lng <= 180):
        return None
    return lat, lng


def _contact(request):
    token = getattr(request, 'auth', None)
    return token.contact if token is not None else None


def _zone(centre):
    try:
        return ZoneInfo(centre.timezone_name or 'Africa/Accra')
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo('UTC')


def _is_home_circle(centre):
    return centre.kind == 'home_circle'


def _coords(centre):
    # D-45: a home circle is someone's home: no pin, no street address.
    if _is_home_circle(centre) or centre.latitude is None or centre.longitude is None:
        return None, None
    return float(centre.latitude), float(centre.longitude)


def weekly_times(centres, contact, now):
    """centre id -> its weekly gatherings, ordered by weekday and time."""
    rows = (Activity.objects
            .filter(is_active=True, repeats_weekly=True, centre__in=centres,
                    audience__in=_visible_audiences(contact))
            .filter(Q(repeat_until__isnull=True)
                    | Q(repeat_until__gte=timezone.localdate()))
            .order_by('starts_at', 'id'))
    by_centre = {}
    for activity in rows:
        nxt = next(recurrence.occurrences(
            activity, now - timedelta(minutes=activity.duration_minutes),
            now + timedelta(days=400)), None)
        if nxt is None:
            continue
        centre = activity.centre
        local = nxt.starts_at.astimezone(_zone(centre))
        by_centre.setdefault(activity.centre_id, []).append({
            'activity_id': activity.id,
            'title': activity.title,
            'weekday': local.isoweekday(),
            'time': local.strftime('%H:%M'),
            'duration_minutes': activity.duration_minutes,
            'audience': activity.audience,
            'next_starts_at': nxt.starts_at.isoformat(),
            'next_ends_at': nxt.ends_at.isoformat(),
            'on_now': nxt.starts_at <= now < nxt.ends_at,
        })
    for times in by_centre.values():
        times.sort(key=lambda t: (t['weekday'], t['time'], t['activity_id']))
    return by_centre


def office_json(centre, now):
    """Office hours, and whether the office is open at [now] (14.9)."""
    days = centre.office_weekdays()
    opens, closes = centre.office_opens, centre.office_closes
    if not days or opens is None or closes is None:
        return None
    zone = _zone(centre)
    local = now.astimezone(zone)
    open_now = (local.isoweekday() in days
                and opens <= local.time() < closes)
    next_open = None
    if not open_now:
        for offset in range(0, 8):
            day = (local + timedelta(days=offset)).date()
            if day.isoweekday() not in days:
                continue
            candidate = datetime.combine(day, opens, tzinfo=zone)
            if candidate > local:
                next_open = candidate.isoformat()
                break
    return {
        'days': days,
        'opens': opens.strftime('%H:%M'),
        'closes': closes.strftime('%H:%M'),
        'timezone': centre.timezone_name,
        'open_now': open_now,
        'next_open': next_open,
    }


def _image(field):
    try:
        return field.url if field else ''
    except ValueError:
        return ''


def centre_summary_json(centre, *, times, contact, distance=None, following=()):
    lat, lng = _coords(centre)
    return {
        'id': centre.id,
        'name': centre.name,
        'kind': centre.kind,
        'city': centre.location,
        'area': centre.area,
        'country': centre.country,
        'image_url': _image(centre.image),
        'latitude': lat,
        'longitude': lng,
        'distance_km': round(distance, 1) if distance is not None else None,
        'wheelchair_access': centre.wheelchair_access,
        'childrens_programme': centre.childrens_programme,
        'is_my_centre': bool(contact is not None
                             and getattr(contact, 'centre_id', None) == centre.id),
        'is_following': centre.id in following,
        'service_times': times,
    }


def _following(contact):
    if not tiers.is_signed_in(contact):
        return set()
    return set(CentreFollow.objects.filter(contact=contact)
               .values_list('centre_id', flat=True))


class CentreListView(APIView):
    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [AllowAny]

    def get(self, request):
        contact = _contact(request)
        params = request.query_params
        now = timezone.now()
        centres = list(Centre.objects.filter(is_active=True))
        all_times = weekly_times(centres, contact, now)

        countries = sorted({c.country for c in centres if c.country})
        cities = {}
        for c in centres:
            key = (c.location, c.country)
            if c.location:
                cities[key] = cities.get(key, 0) + 1

        q = (params.get('q') or '').strip().lower()
        country = params.get('country') or ''
        kind = params.get('kind') or ''
        meets = MEETS.get(params.get('meets') or '')
        origin = _origin(params)

        def keep(c):
            if q and not any(q in (v or '').lower() for v in
                             (c.name, c.location, c.area, c.country)):
                return False
            if country and c.country != country:
                return False
            if kind in KINDS and c.kind != kind:
                return False
            if meets and not meets & {t['weekday'] for t in all_times.get(c.id, [])}:
                return False
            if params.get('wheelchair') == '1' and not c.wheelchair_access:
                return False
            if params.get('children') == '1' and not c.childrens_programme:
                return False
            return True

        rows = []
        for c in centres:
            if not keep(c):
                continue
            lat, lng = _coords(c)
            distance = (haversine_km(origin[0], origin[1], lat, lng)
                        if origin and lat is not None else None)
            rows.append((c, distance))
        if origin:
            rows.sort(key=lambda r: (r[1] is None, r[1] or 0, r[0].name))
        else:
            rows.sort(key=lambda r: (r[0].country, r[0].location, r[0].name))

        following = _following(contact)
        return Response({
            'sorted_by': 'distance' if origin else 'place',
            'results': [
                centre_summary_json(c, times=all_times.get(c.id, []),
                                    contact=contact, distance=d,
                                    following=following)
                for c, d in rows],
            'countries': countries,
            'cities': [{'city': city, 'country': ctry, 'count': n}
                       for (city, ctry), n in sorted(cities.items())],
        })


class CentreDetailView(APIView):
    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [AllowAny]

    def get(self, request, pk):
        contact = _contact(request)
        centre = Centre.objects.filter(pk=pk, is_active=True).first()
        if centre is None:
            return Response({'detail': 'Centre not found.'}, status=404)
        now = timezone.now()
        times = weekly_times([centre], contact, now).get(centre.id, [])
        origin = _origin(request.query_params)
        lat, lng = _coords(centre)
        distance = (haversine_km(origin[0], origin[1], lat, lng)
                    if origin and lat is not None else None)
        data = centre_summary_json(
            centre, times=times, contact=contact, distance=distance,
            following=_following(contact))

        upper = now + timedelta(days=UPCOMING_WINDOW_DAYS)
        one_off = Activity.objects.filter(
            is_active=True, centre=centre, repeats_weekly=False,
            audience__in=_visible_audiences(contact),
            starts_at__gte=now, starts_at__lt=upper).count()
        programmes = Program.objects.filter(
            is_published=True, centre=centre, starts_on__isnull=False,
            starts_on__gte=timezone.localdate(),
            starts_on__lt=timezone.localdate() + timedelta(days=UPCOMING_WINDOW_DAYS),
            audience__in=_visible_audiences(contact)).count()
        upcoming = sorted(times, key=lambda t: t['next_starts_at'])
        signed_in = tiers.is_signed_in(contact)
        data.update({
            'address': '' if _is_home_circle(centre) else centre.address,
            'description': centre.description,
            'directions_note': '' if _is_home_circle(centre) else centre.directions_note,
            'first_visit_note': centre.first_visit_note,
            'leader': {
                'name': centre.leader_name,
                'title': centre.leader_title,
                'avatar_url': _image(centre.leader_avatar),
            },
            'phone': str(centre.contact_phone or ''),
            'email': centre.contact_email or '',
            # D-48: community group links are for signed-in members only.
            'whatsapp_link': centre.whatsapp_link if signed_in else '',
            'telegram_link': centre.telegram_link if signed_in else '',
            'has_group_links': bool(centre.whatsapp_link or centre.telegram_link),
            'office': office_json(centre, now),
            'next_sitting': upcoming[0] if upcoming else None,
            'upcoming_events_count': one_off + programmes,
            'server_time': now.isoformat(),
        })
        return Response(data)


class CentreFollowView(APIView):
    """POST follows, DELETE unfollows. Idempotent."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsSignedIn]

    def _centre(self, pk):
        return Centre.objects.filter(pk=pk, is_active=True).first()

    def post(self, request, pk):
        centre = self._centre(pk)
        if centre is None:
            return Response({'detail': 'Centre not found.'}, status=404)
        CentreFollow.objects.get_or_create(contact=request.member, centre=centre)
        return Response({'is_following': True})

    def delete(self, request, pk):
        centre = self._centre(pk)
        if centre is None:
            return Response({'detail': 'Centre not found.'}, status=404)
        CentreFollow.objects.filter(contact=request.member, centre=centre).delete()
        return Response({'is_following': False})
