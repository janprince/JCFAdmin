"""Music & chants and playlists (designs 5.15–5.18).

Tracks and JCF's curated playlists are listed to whoever may open them
(tiers.py: a guest sees public tracks only). A member's own playlists
are private to them (D-125) and, like everything a member keeps,
signed-in only (D-124). A playlist may hold tracks and teachings; a
students-only teaching shows locked to a reader who cannot open it, and
one the reader may not even see is left out.
"""
from django.conf import settings
from django.db import transaction
from django.db.models import Count, Max, Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from music.models import Playlist, PlaylistItem, Track, TrackPlay
from teachings.models import Teaching

from . import tiers
from .authentication import IsStudent, MobileTokenAuthentication
from .content import TeachingListSerializer, _contact, visible_teachings
from .downloads_api import track_download_json
from .models import SavedItem

# A member's playlist holds at most this many items; a guard, not a
# product rule.
MAX_PLAYLIST_ITEMS = 500
TITLE_MAX = 120
RECENT_LIMIT = 6


def _signed_in(contact):
    return tiers.is_signed_in(contact)


def visible_tracks(contact):
    """Published tracks this caller may open."""
    return Track.objects.filter(
        is_published=True,
        audience__in=tiers.attendable_audiences(contact))


def _saved_ids(contact, kind):
    if not _signed_in(contact):
        return set()
    return set(SavedItem.objects.filter(
        contact=contact, kind=kind).values_list('object_id', flat=True))


def share_url(track):
    base = settings.PUBLIC_SITE_URL.rstrip('/')
    return f'{base}/music/{track.slug}'


def track_json(track, saved_ids=frozenset(), detail=False, contact=None):
    """[contact] is the reader, for `download` (D-123, D-124): without
    one, nothing is offered offline."""
    data = {
        'id': track.id,
        'slug': track.slug,
        'title': track.title,
        'kind': track.kind,
        'credit': track.credit,
        'duration_seconds': track.duration_seconds,
        'file_size_bytes': track.file_size_bytes,
        'cover_url': track.cover_url,
        'audio_url': track.resolved_audio_url,
        'language': track.language,
        'audience': track.audience,
        'saved': track.id in saved_ids,
        'download': track_download_json(track, contact),
    }
    if detail:
        data.update({
            'words': track.words,
            'meaning': track.meaning,
            'share_url': share_url(track),
        })
    return data


# --------------------------------------------------------------------------
# playlists: what a caller may open, and the shapes
# --------------------------------------------------------------------------

def openable_playlists(contact):
    """JCF's published playlists, plus the caller's own."""
    query = Q(owner__isnull=True, is_published=True)
    if _signed_in(contact):
        query |= Q(owner=contact)
    return Playlist.objects.filter(query)


def _teaching_entry(teaching, context):
    data = TeachingListSerializer(teaching, context=context).data
    playable = (not data['is_locked']
                and teaching.media_kind == Teaching.MediaKind.AUDIO
                and bool(teaching.media_file))
    data['media_url'] = teaching.media_url if playable else ''
    return data


def visible_entries(playlist, contact, context):
    """The playlist's items this caller may see, in order, each with its
    payload. A track the caller may not open, or a teaching they may not
    see, is left out rather than shown broken."""
    items = list(playlist.items.select_related('track', 'teaching')
                 .prefetch_related('teaching__topics')
                 .order_by('order', 'id'))
    track_ok = set(visible_tracks(contact).filter(
        id__in=[i.track_id for i in items if i.track_id])
        .values_list('id', flat=True))
    teaching_ok = set(visible_teachings(contact).filter(
        id__in=[i.teaching_id for i in items if i.teaching_id])
        .values_list('id', flat=True))
    saved_tracks = context.get('saved_tracks', frozenset())
    entries = []
    for item in items:
        if item.track_id:
            if item.track_id not in track_ok:
                continue
            entries.append((item, {
                'id': item.id, 'kind': 'track', 'order': item.order,
                'track': track_json(item.track, saved_tracks,
                                    contact=contact),
            }))
        elif item.teaching_id in teaching_ok:
            entries.append((item, {
                'id': item.id, 'kind': 'teaching', 'order': item.order,
                'teaching': _teaching_entry(item.teaching, context),
            }))
    return entries


def _totals(entries):
    duration = 0
    size = 0
    size_complete = True
    tracks = teachings = chants = 0
    cover = ''
    for item, _ in entries:
        if item.track_id:
            tracks += 1
            if item.track.kind == Track.Kind.CHANT:
                chants += 1
            duration += item.track.duration_seconds or 0
            if item.track.file_size_bytes:
                size += item.track.file_size_bytes
            else:
                size_complete = False
            cover = cover or item.track.cover_url
        else:
            teachings += 1
            duration += item.teaching.duration_seconds or 0
            # Teachings have no recorded size yet (downloads, phase 5).
            size_complete = False
            if not cover and item.teaching.thumbnail:
                cover = item.teaching.thumbnail.url
    return {
        'item_count': len(entries),
        'track_count': tracks,
        'teaching_count': teachings,
        'chant_count': chants,
        'total_duration_seconds': duration,
        # Null when nothing has a known size: the app hides the size
        # rather than saying "0 MB".
        'total_size_bytes': size or None,
        'size_complete': size_complete,
        'first_cover_url': cover,
    }


def playlist_json(playlist, contact, context, *, items=False,
                  saved_ids=frozenset()):
    entries = visible_entries(playlist, contact, context)
    totals = _totals(entries)
    data = {
        'id': playlist.id,
        'slug': playlist.slug,
        'title': playlist.title,
        'description': playlist.description,
        'cover_url': playlist.cover_url or totals.pop('first_cover_url'),
        'is_curated': playlist.is_curated,
        'is_mine': (playlist.owner_id is not None
                    and contact is not None
                    and playlist.owner_id == contact.id),
        'is_featured': playlist.is_featured,
        'saved': playlist.id in saved_ids,
        'updated_at': playlist.updated_at.isoformat(),
        **{k: v for k, v in totals.items() if k != 'first_cover_url'},
    }
    if items:
        data['items'] = [payload for _, payload in entries]
    return data


def _context(request, contact):
    return {
        'request': request,
        'contact': contact,
        'can_premium': tiers.can_open_private(contact),
        'saved_tracks': _saved_ids(contact, SavedItem.Kind.TRACK),
    }


def featured_playlist(contact):
    return (openable_playlists(contact)
            .filter(owner__isnull=True, is_featured=True).first())


# --------------------------------------------------------------------------
# tracks
# --------------------------------------------------------------------------

class MusicHomeView(APIView):
    """GET /music/home/ — the top of Music & chants (5.15): the playlist
    of the week, the kinds that have tracks (with counts) and, for a
    signed-in reader, what they played last."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [AllowAny]

    def get(self, request):
        contact = _contact(request)
        context = _context(request, contact)
        featured = featured_playlist(contact)
        counts = {
            row['kind']: row['n'] for row in visible_tracks(contact)
            .order_by().values('kind').annotate(n=Count('id'))}
        recent = []
        if _signed_in(contact):
            plays = (TrackPlay.objects.filter(
                contact=contact, track__in=visible_tracks(contact))
                .select_related('track')[:RECENT_LIMIT])
            recent = [track_json(p.track, context['saved_tracks'],
                                  contact=contact)
                      for p in plays]
        return Response({
            'featured': (playlist_json(featured, contact, context)
                         if featured else None),
            'kinds': [{'value': value, 'count': counts.get(value, 0)}
                      for value in Track.Kind.values],
            'recent': recent,
        })


class TrackListView(APIView):
    """GET /music/tracks/?kind=chant&search=peace"""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [AllowAny]

    def get(self, request):
        contact = _contact(request)
        qs = visible_tracks(contact)
        kind = request.query_params.get('kind')
        if kind:
            if kind not in Track.Kind.values:
                return Response({'detail': 'Unknown kind.'}, status=400)
            qs = qs.filter(kind=kind)
        search = (request.query_params.get('search') or '').strip()
        if search:
            qs = qs.filter(Q(title__icontains=search)
                           | Q(credit__icontains=search)
                           | Q(words__icontains=search))
        saved = _saved_ids(contact, SavedItem.Kind.TRACK)
        rows = list(qs[:200])
        return Response({
            'count': len(rows),
            'results': [track_json(t, saved, contact=contact) for t in rows],
        })


class TrackDetailView(APIView):
    """GET /music/tracks/<id>/ — with the words, their meaning and the
    share link (5.16)."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [AllowAny]

    def get(self, request, pk):
        contact = _contact(request)
        track = get_object_or_404(visible_tracks(contact), pk=pk)
        saved = _saved_ids(contact, SavedItem.Kind.TRACK)
        return Response(track_json(track, saved, detail=True,
                                   contact=contact))


class TrackPlayedView(APIView):
    """POST /music/tracks/<id>/played/ — feeds "Recently played"."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsStudent]

    def post(self, request, pk):
        contact = request.member
        track = get_object_or_404(visible_tracks(contact), pk=pk)
        now = timezone.now()
        play, created = TrackPlay.objects.get_or_create(
            contact=contact, track=track, defaults={'last_played_at': now})
        if not created:
            play.play_count += 1
            play.last_played_at = now
            play.save(update_fields=['play_count', 'last_played_at'])
        return Response({'track_id': track.id, 'play_count': play.play_count})


# --------------------------------------------------------------------------
# playlists
# --------------------------------------------------------------------------

class PlaylistListView(APIView):
    """GET /playlists/ — JCF's playlists ("From JCF", 5.17), with the
    playlist of the week first."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [AllowAny]

    def get(self, request):
        contact = _contact(request)
        context = _context(request, contact)
        saved = _saved_ids(contact, SavedItem.Kind.PLAYLIST)
        rows = (Playlist.objects.filter(owner__isnull=True, is_published=True)
                .order_by('-is_featured', 'order', '-created_at', 'id'))
        results = [playlist_json(p, contact, context, saved_ids=saved)
                   for p in rows]
        # A JCF playlist with nothing this caller may open is not shown.
        results = [r for r in results if r['item_count'] > 0]
        return Response({'count': len(results), 'results': results})


def _clean_title(value):
    title = (value or '').strip()
    if not title:
        return None, 'Give the playlist a name.'
    if len(title) > TITLE_MAX:
        return None, f'Keep the name to {TITLE_MAX} characters.'
    return title, None


class MyPlaylistsView(APIView):
    """GET/POST /playlists/mine/ — the member's own playlists (D-125)."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsStudent]

    def get(self, request):
        contact = request.member
        context = _context(request, contact)
        rows = Playlist.objects.filter(owner=contact).order_by('-updated_at')
        return Response({
            'count': rows.count(),
            'results': [playlist_json(p, contact, context) for p in rows],
        })

    def post(self, request):
        contact = request.member
        title, error = _clean_title(request.data.get('title'))
        if error:
            return Response({'detail': error, 'field': 'title'}, status=400)
        playlist = Playlist.objects.create(
            owner=contact, title=title,
            description=(request.data.get('description') or '').strip())
        return Response(
            playlist_json(playlist, contact, _context(request, contact),
                          items=True),
            status=201)


def _own(request, pk):
    return get_object_or_404(Playlist, pk=pk, owner=request.member)


class PlaylistDetailView(APIView):
    """GET /playlists/<id>/ — a JCF playlist or the caller's own, with its
    items, count, total length and total size when known (5.18).

    PATCH {title?, description?} renames, DELETE deletes; own only."""

    authentication_classes = [MobileTokenAuthentication]

    def get_permissions(self):
        if self.request.method == 'GET':
            return [AllowAny()]
        return [IsStudent()]

    def _detail(self, request, playlist, status=200):
        contact = _contact(request)
        saved = _saved_ids(contact, SavedItem.Kind.PLAYLIST)
        return Response(
            playlist_json(playlist, contact, _context(request, contact),
                          items=True, saved_ids=saved),
            status=status)

    def get(self, request, pk):
        contact = _contact(request)
        playlist = get_object_or_404(openable_playlists(contact), pk=pk)
        return self._detail(request, playlist)

    def patch(self, request, pk):
        playlist = _own(request, pk)
        fields = []
        if 'title' in request.data:
            title, error = _clean_title(request.data.get('title'))
            if error:
                return Response({'detail': error, 'field': 'title'},
                                status=400)
            playlist.title = title
            fields.append('title')
        if 'description' in request.data:
            playlist.description = (request.data.get('description')
                                    or '').strip()
            fields.append('description')
        if fields:
            playlist.save(update_fields=fields + ['updated_at'])
        return self._detail(request, playlist)

    def delete(self, request, pk):
        _own(request, pk).delete()
        return Response(status=204)


class PlaylistItemsView(APIView):
    """POST /playlists/<id>/items/ {kind: track|teaching, object_id} —
    adds to the end of the member's own playlist. Adding what is already
    there answers the playlist unchanged with `added: false`."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsStudent]

    def post(self, request, pk):
        contact = request.member
        playlist = _own(request, pk)
        kind = request.data.get('kind')
        try:
            object_id = int(request.data.get('object_id'))
        except (TypeError, ValueError):
            return Response({'detail': 'object_id must be a number.'},
                            status=400)
        if kind == 'track':
            target = visible_tracks(contact).filter(pk=object_id).first()
            lookup = {'track': target}
        elif kind == 'teaching':
            target = visible_teachings(contact).filter(pk=object_id).first()
            lookup = {'teaching': target}
        else:
            return Response({'detail': 'kind must be track or teaching.'},
                            status=400)
        if target is None:
            return Response({'detail': 'Not found.'}, status=404)
        added = False
        with transaction.atomic():
            if not playlist.items.filter(**lookup).exists():
                if playlist.items.count() >= MAX_PLAYLIST_ITEMS:
                    return Response({'detail': 'This playlist is full.'},
                                    status=400)
                last = playlist.items.aggregate(m=Max('order'))['m']
                PlaylistItem.objects.create(
                    playlist=playlist,
                    order=0 if last is None else last + 1, **lookup)
                added = True
                playlist.save(update_fields=['updated_at'])
        data = playlist_json(playlist, contact, _context(request, contact),
                             items=True)
        data['added'] = added
        return Response(data, status=201 if added else 200)


class PlaylistItemDeleteView(APIView):
    """DELETE /playlists/<id>/items/<item_id>/ — own playlist only."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsStudent]

    def delete(self, request, pk, item_id):
        playlist = _own(request, pk)
        get_object_or_404(PlaylistItem, pk=item_id, playlist=playlist).delete()
        playlist.save(update_fields=['updated_at'])
        contact = request.member
        return Response(playlist_json(
            playlist, contact, _context(request, contact), items=True))


class PlaylistReorderView(APIView):
    """PUT /playlists/<id>/items/order/ {item_ids: [...]} — the new order.
    Must name every item of the playlist exactly once."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsStudent]

    def put(self, request, pk):
        playlist = _own(request, pk)
        ids = request.data.get('item_ids')
        if not isinstance(ids, list):
            return Response({'detail': 'item_ids must be a list.'},
                            status=400)
        try:
            ids = [int(i) for i in ids]
        except (TypeError, ValueError):
            return Response({'detail': 'item_ids must be numbers.'},
                            status=400)
        current = set(playlist.items.values_list('id', flat=True))
        if len(ids) != len(set(ids)) or set(ids) != current:
            return Response(
                {'detail': 'item_ids must list every item once.'},
                status=400)
        with transaction.atomic():
            for index, item_id in enumerate(ids):
                PlaylistItem.objects.filter(pk=item_id).update(order=index)
            playlist.save(update_fields=['updated_at'])
        contact = request.member
        return Response(playlist_json(
            playlist, contact, _context(request, contact), items=True))

    post = put
