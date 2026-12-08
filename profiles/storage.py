"""Where profile photos live, and how they are shown (D-81, D-316).

The media bucket is PUBLIC (every file has a permanent public URL), so a
profile photo must never go there. Photos go to a private store:

- `PROFILE_PHOTO_BUCKET` set: a separate R2 bucket with no public domain;
  files are read with the bucket keys only.
- Otherwise, when `PROFILE_PHOTOS_LOCAL` is on (development, tests): a
  folder outside MEDIA_ROOT that no URL serves.
- Otherwise uploads are switched off (`photos_enabled()` is False): the app
  says photos are not open yet and the card shows initials.

A photo is never given a storage URL. It is streamed by Django to the
member themself (a signed link that lasts a few minutes, made only inside
their own authenticated profile/card response) and to signed-in staff
(dashboard views behind login). Nobody else can reach the bytes.
"""
from django.conf import settings
from django.core import signing
from django.core.files.storage import FileSystemStorage
from django.urls import reverse
from django.utils.functional import LazyObject

PHOTO_LINK_SALT = 'jcf.profile-photo'
PHOTO_LINK_SECONDS = 10 * 60


def photos_enabled():
    return bool(getattr(settings, 'PROFILE_PHOTO_BUCKET', '')
                or getattr(settings, 'PROFILE_PHOTOS_LOCAL', False))


class _PrivatePhotoStorage(LazyObject):
    def _setup(self):
        bucket = getattr(settings, 'PROFILE_PHOTO_BUCKET', '')
        if bucket:
            from storages.backends.s3boto3 import S3Boto3Storage

            self._wrapped = S3Boto3Storage(
                access_key=getattr(settings, 'CLOUDFLARE_R2_ACCESS_KEY_ID', None),
                secret_key=getattr(settings, 'CLOUDFLARE_R2_SECRET_ACCESS_KEY', None),
                bucket_name=bucket,
                endpoint_url=getattr(settings, 'CLOUDFLARE_R2_ENDPOINT', None),
                region_name='auto',
                custom_domain=None,
                default_acl='private',
                querystring_auth=True,
                querystring_expire=PHOTO_LINK_SECONDS,
                file_overwrite=False,
            )
        else:
            self._wrapped = FileSystemStorage(
                location=getattr(settings, 'PROFILE_PHOTOS_ROOT',
                                 settings.BASE_DIR / 'private_media'),
                base_url=None,
            )


private_photo_storage = _PrivatePhotoStorage()


def get_private_photo_storage():
    """The storage callable the FileFields use (kept out of migrations)."""
    return private_photo_storage


def photo_link(request, kind, pk):
    """A short-lived link to one photo for the member who owns it.

    [kind] is 'profile' (the approved photo) or 'request' (a photo waiting
    in a change request). The token carries the kind, the row and the
    contact; it expires after PHOTO_LINK_SECONDS.
    """
    token = signing.dumps({'k': kind, 'p': pk}, salt=PHOTO_LINK_SALT, compress=True)
    url = reverse('mobile_api:profile_photo_file', args=[token])
    return request.build_absolute_uri(url) if request is not None else url


def read_photo_link(token):
    """-> (kind, pk) or None when the link is forged or expired."""
    try:
        data = signing.loads(token, salt=PHOTO_LINK_SALT, max_age=PHOTO_LINK_SECONDS)
    except signing.BadSignature:
        return None
    if not isinstance(data, dict) or data.get('k') not in ('profile', 'request'):
        return None
    try:
        return data['k'], int(data['p'])
    except (KeyError, TypeError, ValueError):
        return None
