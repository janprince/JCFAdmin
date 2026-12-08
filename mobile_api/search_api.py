"""Global search (designs 30/31): one query across teachings, practices,
programmes, events (activities), centres and announcements, plus the
Popular Searches list aggregated from logged queries."""
from datetime import timedelta

from django.db.models import Count, Q
from django.utils import timezone
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from activities.models import Activity
from centres.models import Centre
from practices.models import Practice
from programs.models import Program

from . import tiers
from .authentication import MobileTokenAuthentication
from .content import _can_premium, teaching_match, visible_teachings
from .engagement_api import visible_announcements
from .models import SearchQuery

PER_DOMAIN = 10
# A category opened from "Browse by category" lists more of one domain.
CATEGORY_LIMIT = 30
POPULAR_WINDOW_DAYS = 60


def _audiences_for(contact):
    return tiers.attendable_audiences(contact)


def _teaching_results(q, can_premium, limit=PER_DOMAIN, contact=None):
    """Titles, topic names, speakers and descriptions. Private teachings
    appear only to a reader with a path to them (tiers.has_path_to_private)
    — locked for a member, absent for a guest (design 5.3)."""
    rows = (visible_teachings(contact)
            .filter(teaching_match(q) | Q(description__icontains=q))
            .distinct()[:limit])
    return [{
        'kind': t.kind,
        'title': t.topic,
        'subtitle': t.author,
        'description': t.description,
        'slug': t.slug,
        'id': t.id,
        'thumbnail_url': t.thumbnail.url if t.thumbnail else '',
        'duration_seconds': t.duration_seconds,
        'date': t.created_at.date().isoformat(),
        'audience': 'students' if t.is_premium else 'public',
        'locked': t.is_premium and not can_premium,
        'views': t.view_count,
    } for t in rows]


def _practice_results(q, audiences, limit=PER_DOMAIN):
    rows = Practice.objects.filter(
        Q(title__icontains=q) | Q(description__icontains=q),
        is_active=True, audience__in=audiences,
    )[:limit]
    return [{
        'kind': 'practice',
        'title': p.title,
        'subtitle': '',
        'description': p.description,
        'slug': p.slug,
        'id': p.id,
        'thumbnail_url': p.image.url if p.image else '',
        'minutes': p.minutes,
        'date': None,
        'audience': p.audience,
        'is_free': p.is_free,
    } for p in rows]


def _program_results(q, audiences, limit=PER_DOMAIN):
    """Upcoming (or undated) programmes by title, summary, description,
    venue, place or centre — the same match as the Programs search (7.3)."""
    today = timezone.localdate()
    rows = (Program.objects.filter(
        Q(title__icontains=q) | Q(summary__icontains=q) | Q(description__icontains=q)
        | Q(venue__icontains=q) | Q(location__icontains=q) | Q(centre__name__icontains=q),
        is_published=True, audience__in=audiences,
    ).filter(
        Q(ends_on__gte=today) | Q(ends_on__isnull=True, starts_on__gte=today)
        | Q(ends_on__isnull=True, starts_on__isnull=True)
    ).select_related('centre').order_by('starts_on', 'title')[:limit])
    return [{
        'kind': 'programme',
        'title': p.title,
        # The place; the app says "Online" from `is_online`.
        'subtitle': p.centre.location if p.centre else (p.location or p.venue),
        'description': p.summary or p.description,
        'slug': p.slug,
        'id': p.id,
        'thumbnail_url': p.image.url if p.image else '',
        'date': p.starts_on.isoformat() if p.starts_on else None,
        'audience': p.audience,
        'program_type': p.program_type,
        'is_online': p.is_online,
    } for p in rows]


def _event_results(q, audiences, limit=PER_DOMAIN):
    now = timezone.now()
    rows = Activity.objects.filter(
        Q(title__icontains=q) | Q(description__icontains=q),
        is_active=True, audience__in=audiences, starts_at__gte=now,
    )[:limit]
    return [{
        'kind': 'event',
        'title': a.title,
        'subtitle': a.venue,
        'description': a.description,
        'slug': None,
        'id': a.id,
        'thumbnail_url': '',
        # The full start datetime, so the app can show the time as well as
        # the day and open the activity by its id.
        'date': a.starts_at.isoformat(),
        'audience': a.audience,
    } for a in rows]


def _centre_results(q, limit=PER_DOMAIN):
    rows = Centre.objects.filter(
        Q(name__icontains=q) | Q(location__icontains=q) |
        Q(description__icontains=q),
        is_active=True,
    )[:limit]
    return [{
        'kind': 'centre',
        'title': c.name,
        'subtitle': f'{c.location}, {c.country}',
        'description': c.description,
        'slug': c.slug,
        'id': c.id,
        'thumbnail_url': c.image.url if c.image else '',
        'date': None,
        'audience': 'public',
    } for c in rows]


def _announcement_results(q, contact, limit=PER_DOMAIN):
    rows = visible_announcements(contact).filter(
        Q(title__icontains=q) | Q(body__icontains=q),
    )[:limit]
    return [{
        'kind': 'announcement',
        'title': a.title,
        'subtitle': '',
        'description': a.summary_text,
        'slug': None,
        'id': a.id,
        'thumbnail_url': a.image.url if a.image else '',
        'date': a.created_at.date().isoformat(),
        'audience': a.audience,
    } for a in rows]


KINDS = ('teachings', 'practices', 'programmes', 'events', 'centres',
         'announcements')


class GlobalSearchView(APIView):
    """GET /search/?q=... — audience-filtered results across every domain."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [AllowAny]

    def get(self, request):
        """`q` (two characters or more) searches every domain. `kind`
        narrows to one domain — teachings, practices, programmes, events,
        centres or announcements — and with no `q` lists that domain, for
        "Browse by category" (design 4.12)."""
        q = (request.query_params.get('q') or '').strip()
        kind = (request.query_params.get('kind') or '').strip()
        if kind not in KINDS:
            kind = ''
        if len(q) < 2 and not kind:
            return Response({'query': q, 'total': 0, 'results': []})
        if len(q) < 2:
            q = ''

        token = getattr(request, 'auth', None)
        contact = token.contact if token is not None else None
        audiences = _audiences_for(contact)
        can_premium = _can_premium(request)

        domains = {
            'teachings': lambda n: _teaching_results(
                q, can_premium, n, contact),
            'practices': lambda n: _practice_results(q, audiences, n),
            'programmes': lambda n: _program_results(q, audiences, n),
            'events': lambda n: _event_results(q, audiences, n),
            'centres': lambda n: _centre_results(q, n),
            'announcements': lambda n: _announcement_results(q, contact, n),
        }
        if kind:
            results = domains[kind](CATEGORY_LIMIT if not q else PER_DOMAIN)
        else:
            results = [row for name in KINDS
                       for row in domains[name](PER_DOMAIN)]

        if q:
            SearchQuery.objects.create(term=q.lower()[:120], contact=contact)
        return Response({'query': q, 'total': len(results),
                         'results': results})


class PopularSearchesView(APIView):
    """GET /search/popular/ — the five most-run terms of the last 60 days."""

    authentication_classes = []
    permission_classes = [AllowAny]

    def get(self, request):
        since = timezone.now() - timedelta(days=POPULAR_WINDOW_DAYS)
        rows = (
            SearchQuery.objects.filter(created_at__gte=since)
            .values('term')
            .annotate(hits=Count('id'))
            .order_by('-hits', 'term')[:5]
        )
        return Response({'results': [r['term'] for r in rows]})
