"""Offline downloads (Learn phase 5, D-123, D-124).

The server does not track what a phone holds. It says what a reader may
take offline and from where, and, when the app comes back online, which
of the things it holds the reader may still keep.

* Downloads are signed-in only (D-124): a guest is never offered one.
* A download lasts `EXPIRES_IN_DAYS` from when it was taken and is
  re-checked online (D-123) through `downloads/check/`. Whatever that
  answer leaves out — unpublished, no longer downloadable, now locked,
  file removed — the app deletes.
* Two qualities: `standard` (the media file) and, for a video that has
  one, `high` (`media_file_high`). A track only has `standard`.
"""
from django.utils import timezone
from rest_framework.response import Response
from rest_framework.views import APIView

from music.models import Track
from teachings.models import Teaching

from . import tiers
from .authentication import IsStudent, MobileTokenAuthentication

EXPIRES_IN_DAYS = 28
# A guard on the re-check body, not a product rule.
MAX_CHECK_IDS = 500

STANDARD = 'standard'
HIGH = 'high'


# --------------------------------------------------------------------------
# teachings
# --------------------------------------------------------------------------

def teaching_openable(teaching, contact):
    """Whether this reader may open [teaching] (content.py's lock rule)."""
    return not teaching.is_premium or tiers.can_open_private(contact)


def teaching_download_allowed(teaching, contact):
    return bool(teaching.downloadable
                and teaching.media_file
                and tiers.is_signed_in(contact)
                and teaching_openable(teaching, contact))


def teaching_assets(teaching):
    assets = [{
        'quality': STANDARD,
        'url': teaching.media_file.url,
        'size_bytes': teaching.media_size_bytes,
    }]
    if (teaching.media_file_high
            and teaching.media_kind == Teaching.MediaKind.VIDEO):
        assets.append({
            'quality': HIGH,
            'url': teaching.media_file_high.url,
            'size_bytes': teaching.media_high_size_bytes,
        })
    return assets


def teaching_download_json(teaching, contact, allowed=None):
    """The `download` object of teachings/<slug>/. [allowed] may be passed
    when the caller already worked it out."""
    if allowed is None:
        allowed = teaching_download_allowed(teaching, contact)
    allowed = bool(allowed and teaching.media_file)
    return {
        'allowed': allowed,
        'expires_in_days': EXPIRES_IN_DAYS,
        'assets': teaching_assets(teaching) if allowed else [],
    }


def downloadable_teachings_for(contact):
    """Published, downloadable teachings with a file this reader may
    keep offline. Empty for a guest."""
    if not tiers.is_signed_in(contact):
        return Teaching.objects.none()
    qs = (Teaching.objects.filter(
        status=Teaching.Status.PUBLISHED, downloadable=True)
        .exclude(media_file=''))
    if not tiers.can_open_private(contact):
        qs = qs.exclude(tier=Teaching.Tier.PREMIUM)
    return qs


def course_download_totals(lessons, contact):
    """-> (total bytes, count) over the course's lessons this reader may
    download. A lesson of unknown size counts towards the count only."""
    count = 0
    total = 0
    for teaching in lessons:
        if teaching_download_allowed(teaching, contact):
            count += 1
            total += teaching.media_size_bytes or 0
    return total, count


# --------------------------------------------------------------------------
# tracks
# --------------------------------------------------------------------------

def track_download_allowed(track, contact):
    """[track] is assumed published; whether its audience lets this
    reader open it is checked here too, so a caller need not."""
    return bool(tiers.is_signed_in(contact)
                and track.is_published
                and tiers.may_open(track.audience, contact)
                and track.resolved_audio_url)


def track_download_json(track, contact, allowed=None):
    if allowed is None:
        allowed = track_download_allowed(track, contact)
    allowed = bool(allowed and track.resolved_audio_url)
    return {
        'allowed': allowed,
        'expires_in_days': EXPIRES_IN_DAYS,
        'assets': [{
            'quality': STANDARD,
            'url': track.resolved_audio_url,
            'size_bytes': track.file_size_bytes,
        }] if allowed else [],
    }


def downloadable_tracks_for(contact):
    if not tiers.is_signed_in(contact):
        return Track.objects.none()
    return (Track.objects.filter(
        is_published=True,
        audience__in=tiers.attendable_audiences(contact))
        .exclude(audio_file='', audio_url=''))


# --------------------------------------------------------------------------
# the re-check
# --------------------------------------------------------------------------

def _ids(value):
    """Ints from a list, at most MAX_CHECK_IDS; anything else ignored."""
    if not isinstance(value, list):
        return []
    ids = []
    for item in value:
        # bool is an int to Python; a `true` is not an id.
        if isinstance(item, int) and not isinstance(item, bool):
            ids.append(item)
        elif isinstance(item, str) and item.strip().isdigit():
            ids.append(int(item.strip()))
        if len(ids) >= MAX_CHECK_IDS:
            break
    return ids


class DownloadsCheckView(APIView):
    """POST /downloads/check/ {teachings: [ids], tracks: [ids]} — which of
    the downloads the app holds this reader may still keep (D-123).

    Answers the ids still allowed; the app removes the rest. Signed-in
    only (D-124)."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsStudent]

    def post(self, request):
        contact = request.member
        data = request.data if isinstance(request.data, dict) else {}
        teaching_ids = _ids(data.get('teachings'))
        track_ids = _ids(data.get('tracks'))
        teachings = (sorted(downloadable_teachings_for(contact)
                            .filter(id__in=teaching_ids)
                            .values_list('id', flat=True))
                     if teaching_ids else [])
        tracks = (sorted(downloadable_tracks_for(contact)
                         .filter(id__in=track_ids)
                         .values_list('id', flat=True))
                  if track_ids else [])
        return Response({
            'teachings': teachings,
            'tracks': tracks,
            'expires_in_days': EXPIRES_IN_DAYS,
            'checked_at': timezone.now().isoformat(),
        })
