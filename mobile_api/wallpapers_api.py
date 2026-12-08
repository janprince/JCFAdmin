"""Wallpapers and the media kit (D-126).

Wallpapers are public: a guest sees the public ones, and a signed-in
reader who passes tiers' members rule also sees those kept for members.
The media kit is members-only: a guest is asked to sign in (401), and a
signed-in contact who is not a member by tiers' rules is refused (403,
`code: members_only`).
"""
from django.db.models import Count
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from media_library.models import MediaKitAsset, Wallpaper

from . import tiers
from .authentication import IsSignedIn, MobileTokenAuthentication
from .content import _contact


def media_kit_allowed(contact):
    return tiers.may_open(tiers.MEMBERS, contact)


def visible_wallpapers(contact):
    """Published wallpapers this caller may see."""
    return Wallpaper.objects.filter(
        is_published=True,
        audience__in=tiers.attendable_audiences(contact))


def wallpaper_json(wallpaper):
    sizes = {
        name: {'url': image.url, 'width': width, 'height': height}
        for name, (image, width, height) in wallpaper.sizes().items()
    }
    return {
        'id': wallpaper.id,
        'title': wallpaper.title,
        'category': wallpaper.category,
        'audience': wallpaper.audience,
        'thumbnail_url': (wallpaper.image_phone.url
                          if wallpaper.image_phone else ''),
        'sizes': sizes,
    }


def media_kit_json(asset):
    return {
        'id': asset.id,
        'title': asset.title,
        'description': asset.description,
        'kind': asset.kind,
        'file_url': asset.file.url if asset.file else '',
        'thumbnail_url': asset.thumbnail.url if asset.thumbnail else '',
        'size_bytes': asset.size_bytes,
    }


class WallpaperListView(APIView):
    """GET /wallpapers/?category=cosmic — the wallpapers this caller may
    save. `categories` counts every category with a wallpaper, whatever
    `category` filters: the app's chips."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [AllowAny]

    def get(self, request):
        contact = _contact(request)
        visible = visible_wallpapers(contact)
        counts = {
            row['category']: row['n'] for row in visible.order_by()
            .values('category').annotate(n=Count('id'))}
        labels = dict(Wallpaper.Category.choices)
        qs = visible
        category = request.query_params.get('category')
        if category in Wallpaper.Category.values:
            qs = qs.filter(category=category)
        return Response({
            'categories': [
                {'value': value, 'label': labels[value],
                 'count': counts[value]}
                for value in Wallpaper.Category.values if counts.get(value)],
            'results': [wallpaper_json(w) for w in qs],
            'media_kit_allowed': media_kit_allowed(contact),
        })


class MediaKitListView(APIView):
    """GET /media-kit/ — logos, photos and documents for members."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsSignedIn]

    def get(self, request):
        if not media_kit_allowed(request.member):
            return Response({
                'detail': 'The media kit is for members.',
                'code': 'members_only',
            }, status=403)
        assets = MediaKitAsset.objects.filter(is_published=True)
        return Response({'results': [media_kit_json(a) for a in assets]})
