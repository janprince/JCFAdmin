"""Learn: saved items and content-language preference (designs 5.5, 5.22,
5.27).

Saving is signed-in only (D-124): a guest has no account to keep it in.
The content-language choice is readable by everyone — a guest gets the
defaults and the languages that have content — but stored only for a
signed-in person; guests keep theirs on the device.
"""
from django.utils import timezone
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from activities.live_models import LiveSave, LiveSession
from activities.models import Activity, ActivitySave
from engagement.models import DailyInspiration, InspirationSave
from teachings.models import Teaching

from . import tiers
from .authentication import IsStudent, MobileTokenAuthentication
from .content import (
    TeachingListSerializer, _can_premium, _contact, language_counts,
    visible_teachings)
from .models import ContentPreference, SavedItem
from .music_api import (
    openable_playlists, playlist_json, track_json, visible_tracks)


def _truthy(value):
    if isinstance(value, bool):
        return value
    return str(value).lower() in ('1', 'true', 'yes', 'on')


# --------------------------------------------------------------------------
# saved
#
# One list for everything a member keeps (design 5.22). Teachings, tracks
# and playlists live in SavedItem; inspirations, activities and live
# replays keep the save tables they already had, and are read in here
# rather than migrated (D-147). `saved/toggle/` writes to whichever table
# a kind lives in, so the app has one way to save and unsave.
# --------------------------------------------------------------------------

INSPIRATION = 'inspiration'
ACTIVITY = 'activity'
REPLAY = 'replay'
# The Saved screen's chips, in this order.
SAVE_KINDS = [SavedItem.Kind.TEACHING, SavedItem.Kind.TRACK,
              SavedItem.Kind.PLAYLIST, INSPIRATION, ACTIVITY, REPLAY]


def _inspirations():
    return DailyInspiration.objects.filter(
        is_published=True, date__lte=timezone.localdate())


def _activities(contact):
    return Activity.objects.filter(
        is_active=True, audience__in=tiers.visible_audiences(contact))


def _sessions(contact):
    return LiveSession.objects.select_related('activity').filter(
        activity__in=_activities(contact))


def _resolve(kind, object_id, contact):
    """The saved thing, if it still exists and the caller may see it."""
    if kind == SavedItem.Kind.TEACHING:
        return visible_teachings(contact).filter(pk=object_id).first()
    if kind == SavedItem.Kind.TRACK:
        return visible_tracks(contact).filter(pk=object_id).first()
    if kind == SavedItem.Kind.PLAYLIST:
        return openable_playlists(contact).filter(pk=object_id).first()
    if kind == INSPIRATION:
        return _inspirations().filter(pk=object_id).first()
    if kind == ACTIVITY:
        return _activities(contact).filter(pk=object_id).first()
    if kind == REPLAY:
        # A replay is saved by its event (activity) id, as live/ does.
        return _sessions(contact).filter(activity_id=object_id).first()
    return None


def _image(field):
    return field.url if field else ''


def _row(kind, object_id, saved_at, title, image_url='', duration=None,
         **payload):
    return {
        'kind': kind,
        'object_id': object_id,
        'saved_at': saved_at.isoformat(),
        'title': title,
        'image_url': image_url,
        'duration_seconds': duration,
        **payload,
    }


def saved_rows(request, contact):
    """Every saved thing the caller may still see, newest first."""
    context = {'request': request, 'can_premium': _can_premium(request),
               'contact': contact}
    items = list(SavedItem.objects.filter(contact=contact))
    ids = {kind: [r.object_id for r in items if r.kind == kind]
           for kind in SavedItem.Kind.values}
    teachings = {
        t.id: t for t in visible_teachings(contact)
        .filter(id__in=ids[SavedItem.Kind.TEACHING])
        .select_related('series').prefetch_related('topics')}
    tracks = {t.id: t for t in visible_tracks(contact)
              .filter(id__in=ids[SavedItem.Kind.TRACK])}
    playlists = {p.id: p for p in openable_playlists(contact)
                 .filter(id__in=ids[SavedItem.Kind.PLAYLIST])}
    track_ids = set(ids[SavedItem.Kind.TRACK])
    music_context = {**context, 'saved_tracks': track_ids}

    rows = []
    for item in items:
        if item.kind == SavedItem.Kind.TEACHING:
            teaching = teachings.get(item.object_id)
            if teaching is None:
                continue
            data = TeachingListSerializer(teaching, context=context).data
            rows.append(_row(
                item.kind, item.object_id, item.created_at, teaching.topic,
                data['thumbnail_url'], teaching.duration_seconds,
                teaching=data))
        elif item.kind == SavedItem.Kind.TRACK:
            track = tracks.get(item.object_id)
            if track is None:
                continue
            rows.append(_row(
                item.kind, item.object_id, item.created_at, track.title,
                track.cover_url, track.duration_seconds,
                track=track_json(track, track_ids, contact=contact)))
        elif item.kind == SavedItem.Kind.PLAYLIST:
            playlist = playlists.get(item.object_id)
            if playlist is None:
                continue
            data = playlist_json(playlist, contact, music_context,
                                 saved_ids={playlist.id})
            rows.append(_row(
                item.kind, item.object_id, item.created_at, playlist.title,
                data['cover_url'], data['total_duration_seconds'],
                playlist=data))

    for save in (InspirationSave.objects.filter(
            contact=contact, inspiration__in=_inspirations())
            .select_related('inspiration')):
        insp = save.inspiration
        rows.append(_row(
            INSPIRATION, insp.id, save.created_at, insp.display_title,
            _image(insp.hero_image), insp.audio_duration_seconds,
            inspiration={
                'id': insp.id, 'slug': insp.slug,
                'category': insp.category,
                'reading_time_minutes': insp.reading_time_minutes(),
            }))

    for save in (ActivitySave.objects.filter(
            contact=contact, activity__in=_activities(contact))
            .select_related('activity')):
        activity = save.activity
        rows.append(_row(
            ACTIVITY, activity.id, save.created_at, activity.title,
            _image(activity.image), activity.duration_minutes * 60,
            activity={
                'id': activity.id,
                'starts_at': activity.starts_at.isoformat(),
                'all_day': activity.all_day,
            }))

    for save in (LiveSave.objects.filter(
            contact=contact, session__in=_sessions(contact))
            .select_related('session__activity')):
        activity = save.session.activity
        rows.append(_row(
            REPLAY, activity.id, save.created_at, activity.title,
            _image(activity.image), save.session.replay_duration_seconds,
            replay={
                'event_id': activity.id,
                'starts_at': activity.starts_at.isoformat(),
            }))

    rows.sort(key=lambda r: r['saved_at'], reverse=True)
    return rows


class SavedListView(APIView):
    """GET /saved/?kind=track — newest first, with `counts` per kind (the
    chips). Rows whose object has gone or is no longer visible are
    skipped, not shown broken."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsStudent]

    def get(self, request):
        rows = saved_rows(request, request.member)
        counts = {kind: 0 for kind in SAVE_KINDS}
        for row in rows:
            counts[row['kind']] = counts.get(row['kind'], 0) + 1
        kind = request.query_params.get('kind')
        if kind:
            rows = [r for r in rows if r['kind'] == kind]
        return Response({
            'count': len(rows),
            'total': sum(counts.values()),
            'counts': counts,
            'results': rows,
        })


def _set_other(kind, target, contact, want):
    """Saves or unsaves in the per-kind tables that predate SavedItem."""
    if kind == INSPIRATION:
        qs = InspirationSave.objects.filter(contact=contact,
                                            inspiration=target)
        create = {'inspiration': target}
        model = InspirationSave
    elif kind == ACTIVITY:
        qs = ActivitySave.objects.filter(contact=contact, activity=target)
        create = {'activity': target}
        model = ActivitySave
    else:
        qs = LiveSave.objects.filter(contact=contact, session=target)
        create = {'session': target}
        model = LiveSave
    if want is None:
        want = not qs.exists()
    if want:
        model.objects.get_or_create(contact=contact, **create)
    else:
        qs.delete()
    return want


class SavedToggleView(APIView):
    """POST /saved/toggle/ {kind, object_id, saved?}

    Kinds: teaching, track, playlist, inspiration, activity, replay (an
    event id). With `saved` the call sets that state, so a retried request
    cannot flip it back (and the Saved screen's undo can put a row back);
    without it the call toggles. Answers the new state."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsStudent]

    def post(self, request):
        contact = request.member
        kind = request.data.get('kind')
        if kind == 'chant':  # the name before tracks existed
            kind = SavedItem.Kind.TRACK
        if kind not in SAVE_KINDS:
            return Response({'detail': 'Unknown kind.'}, status=400)
        try:
            object_id = int(request.data.get('object_id'))
        except (TypeError, ValueError):
            return Response({'detail': 'object_id must be a number.'},
                            status=400)
        target = _resolve(kind, object_id, contact)
        if target is None:
            return Response({'detail': 'Not found.'}, status=404)
        want = (_truthy(request.data.get('saved'))
                if 'saved' in request.data else None)

        if kind not in SavedItem.Kind.values:
            want = _set_other(kind, target, contact, want)
            return Response({'kind': kind, 'object_id': object_id,
                             'saved': want})

        existing = SavedItem.objects.filter(
            contact=contact, kind=kind, object_id=object_id)
        if want is None:
            want = not existing.exists()
        if want:
            SavedItem.objects.get_or_create(
                contact=contact, kind=kind, object_id=object_id)
        else:
            existing.delete()
        return Response({'kind': kind, 'object_id': object_id, 'saved': want})


# --------------------------------------------------------------------------
# content language
# --------------------------------------------------------------------------

LANGUAGE_CODES = [code for code, _ in Teaching.Language.choices]


class ContentLanguageView(APIView):
    """GET/PUT /preferences/content-language/

    GET answers the stored choice (or the defaults: every language, with
    English as a fallback) and `available`: each language that has
    teachings, with its count. PUT {languages, fallback_english} stores
    it for a signed-in person."""

    authentication_classes = [MobileTokenAuthentication]

    def get_permissions(self):
        if self.request.method == 'GET':
            return [AllowAny()]
        return [IsStudent()]

    def _payload(self, contact, pref):
        return {
            'languages': list(pref.languages) if pref else [],
            'fallback_english': pref.fallback_english if pref else True,
            'stored': pref is not None,
            'available': language_counts(contact),
        }

    def get(self, request):
        contact = _contact(request)
        pref = (ContentPreference.objects.filter(contact=contact).first()
                if contact is not None else None)
        return Response(self._payload(contact, pref))

    def put(self, request):
        contact = request.member
        languages = request.data.get('languages', [])
        if not isinstance(languages, list) or any(
                code not in LANGUAGE_CODES for code in languages):
            return Response(
                {'detail': 'languages must be a list of '
                           f'{", ".join(LANGUAGE_CODES)}.'}, status=400)
        # Order-preserving dedupe.
        languages = list(dict.fromkeys(languages))
        pref, _ = ContentPreference.objects.get_or_create(contact=contact)
        pref.languages = languages
        if 'fallback_english' in request.data:
            pref.fallback_english = _truthy(request.data['fallback_english'])
        pref.save()
        return Response(self._payload(contact, pref))

    post = put
