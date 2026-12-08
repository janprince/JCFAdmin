"""Mobile engagement API: announcements, daily inspiration, push device
tokens, notifications, appointments."""
from django.db.models import BooleanField, Case, Q, Value, When
from django.utils import timezone
from rest_framework import generics, serializers, status
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from consultations.models import Consultation
from engagement.models import (Announcement, AnnouncementRead,
                               DailyInspiration, DeviceToken, Notification,
                               NotificationPreference)
from . import tiers
from .authentication import IsSignedIn, MobileTokenAuthentication


def allowed_audience_values(contact):
    """What this caller may see: public always, students once signed in.

"""
    return set(tiers.attendable_audiences(contact))


def visible_announcements(contact):
    """Published announcements this caller may see.

    The audience tier first, then the centre (D-98): an announcement with a
    centre reaches only signed-in members of that centre, and a guest or a
    member without a centre never sees one.
    """
    rows = Announcement.objects.filter(
        is_published=True, audience__in=allowed_audience_values(contact))
    if tiers.is_signed_in(contact) and contact.centre_id:
        return rows.filter(
            Q(centre__isnull=True) | Q(centre_id=contact.centre_id))
    return rows.filter(centre__isnull=True)


# The app's filter chips (design 4.10), each a server-side filter so the
# choice applies to every page, not only the first one loaded.
AUDIENCE_FILTERS = {
    'everyone': Q(audience=Announcement.Audience.PUBLIC, centre__isnull=True),
    'members': Q(audience=Announcement.Audience.MEMBERS, centre__isnull=True),
    'students': Q(audience=Announcement.Audience.STUDENTS, centre__isnull=True),
    'centre': Q(centre__isnull=False),
}


# --- Serializers ---

class AnnouncementSerializer(serializers.ModelSerializer):
    image_url = serializers.SerializerMethodField()
    is_read = serializers.SerializerMethodField()
    summary = serializers.CharField(source='summary_text', read_only=True)
    centre_name = serializers.SerializerMethodField()
    pinned = serializers.SerializerMethodField()
    pinned_until = serializers.SerializerMethodField()

    class Meta:
        model = Announcement
        fields = ['id', 'title', 'summary', 'body', 'audience', 'centre_name',
                  'image_url', 'pinned', 'pinned_until', 'is_read', 'created_at']

    def get_pinned(self, obj):
        # D-40: a pin past its end date is an ordinary announcement.
        return obj.is_pinned_at(timezone.now())

    def get_pinned_until(self, obj):
        if not self.get_pinned(obj) or obj.pinned_until is None:
            return None
        return obj.pinned_until.isoformat()

    def get_image_url(self, obj):
        return obj.image.url if obj.image else ''

    def get_centre_name(self, obj):
        return obj.centre.name if obj.centre_id else ''

    def get_is_read(self, obj):
        # Guests carry no read state, so they see no unread dots.
        read_ids = self.context.get('read_ids')
        return True if read_ids is None else obj.id in read_ids


class NotificationSerializer(serializers.ModelSerializer):
    is_read = serializers.BooleanField(read_only=True)

    class Meta:
        model = Notification
        fields = ['id', 'title', 'body', 'data', 'is_read', 'created_at']


class AppointmentSerializer(serializers.ModelSerializer):
    class Meta:
        model = Consultation
        fields = ['id', 'mode', 'scheduled_date', 'status', 'note', 'created_at']
        read_only_fields = ['status', 'created_at']

    def validate_mode(self, value):
        if value not in Consultation.Mode.values:
            raise serializers.ValidationError('Invalid mode.')
        return value


# --- Views ---

class AnnouncementListView(generics.ListAPIView):
    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [AllowAny]
    serializer_class = AnnouncementSerializer

    def get_queryset(self):
        """GET /announcements/?audience=everyone|members|students|centre.

        An unknown filter is ignored rather than rejected, so an older or
        newer app never gets an error for a chip the server lacks.
        """
        contact = self.request.auth.contact if self.request.auth else None
        rows = with_pin_state(
            visible_announcements(contact).select_related('centre'))
        audience = self.request.query_params.get('audience', '')
        if audience in AUDIENCE_FILTERS:
            rows = rows.filter(AUDIENCE_FILTERS[audience])
        # 13.5 "Pinned": only what is pinned now.
        if self.request.query_params.get('pinned') == '1':
            rows = rows.filter(pinned_now=True)
        return rows.order_by('-pinned_now', '-created_at')

    def get_serializer_context(self):
        context = super().get_serializer_context()
        contact = self.request.auth.contact if self.request.auth else None
        if contact is not None:
            context['read_ids'] = set(
                AnnouncementRead.objects.filter(contact=contact)
                .values_list('announcement_id', flat=True))
        return context


def with_pin_state(rows):
    """Annotates `pinned_now` (D-40: an expired pin no longer counts)."""
    now = timezone.now()
    return rows.annotate(pinned_now=Case(
        When(Q(pinned=True) & (Q(pinned_until__isnull=True)
                               | Q(pinned_until__gt=now)), then=Value(True)),
        default=Value(False), output_field=BooleanField()))


def _read_ids(contact):
    if contact is None:
        return None
    return set(AnnouncementRead.objects.filter(contact=contact)
               .values_list('announcement_id', flat=True))


class AnnouncementDetailView(APIView):
    """GET /announcements/<pk>/ — one announcement (13.2), for a
    notification tap or a link. Only what the caller may see; anything
    else is a 404, never a 403, so ids cannot be probed."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [AllowAny]

    def get(self, request, pk):
        contact = request.auth.contact if request.auth else None
        announcement = visible_announcements(contact).select_related(
            'centre').filter(pk=pk).first()
        if announcement is None:
            return Response({'detail': 'Not found.'}, status=404)
        return Response(AnnouncementSerializer(
            announcement, context={'read_ids': _read_ids(contact)}).data)


class AnnouncementReadView(APIView):
    """POST /announcements/<pk>/read/ — clear the unread dot."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsSignedIn]

    def post(self, request, pk):
        announcement = Announcement.objects.filter(
            pk=pk, is_published=True).first()
        if announcement is None:
            return Response({'detail': 'Not found.'}, status=404)
        AnnouncementRead.objects.get_or_create(
            contact=request.member, announcement=announcement)
        return Response({'is_read': True})


class AnnouncementReadAllView(APIView):
    """POST /announcements/read-all/ — "Mark all read" (design 4.10).

    Marks every announcement the caller can currently see, and nothing
    they cannot: a members-only or another centre's item stays untouched.
    """

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsSignedIn]

    def post(self, request):
        contact = request.member
        already = AnnouncementRead.objects.filter(
            contact=contact).values_list('announcement_id', flat=True)
        unread = visible_announcements(contact).exclude(
            id__in=already).values_list('id', flat=True)
        created = AnnouncementRead.objects.bulk_create(
            [AnnouncementRead(contact=contact, announcement_id=pk)
             for pk in unread],
            ignore_conflicts=True)
        return Response({'marked': len(created)})


class DeviceRegisterView(APIView):
    """POST a push token -> register or refresh it (links the member if authed).

    DELETE {registration_key} -> deactivate that install's registrations.
    The key, not the token, is the handle: a token in a request path ends up
    in access logs and crash reports, and anyone reading one there could send
    that device a notification.
    """

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [AllowAny]

    # Everything else the app may send. Anything not listed is ignored
    # rather than written, so a new client field cannot set a column by
    # accident.
    OPTIONAL_FIELDS = ('registration_key', 'locale', 'timezone',
                       'app_version', 'permission_status')

    def post(self, request):
        token = str(request.data.get('token', '')).strip()
        platform = request.data.get('platform')
        if not token or platform not in DeviceToken.Platform.values:
            raise ValidationError('token and a valid platform (ios/android) are required.')

        contact = request.auth.contact if request.auth else None
        defaults = {'platform': platform, 'contact': contact, 'is_active': True}
        for field in self.OPTIONAL_FIELDS:
            value = request.data.get(field)
            if value is not None:
                # Truncated, not rejected: a longer-than-expected locale is
                # no reason to refuse a registration.
                max_length = DeviceToken._meta.get_field(field).max_length
                defaults[field] = str(value).strip()[:max_length]

        DeviceToken.objects.update_or_create(token=token, defaults=defaults)

        # Token rotation: the same install reporting a new token retires the
        # old row instead of leaving two active registrations that would
        # each receive a copy of every notification.
        key = defaults.get('registration_key')
        if key:
            DeviceToken.objects.filter(
                registration_key=key, is_active=True,
            ).exclude(token=token).update(is_active=False)

        return Response({'registered': True}, status=status.HTTP_200_OK)

    def delete(self, request):
        key = str(request.data.get('registration_key', '')).strip()
        if not key:
            raise ValidationError('registration_key is required.')
        DeviceToken.objects.filter(registration_key=key).update(is_active=False)
        return Response(status=status.HTTP_204_NO_CONTENT)


class DeviceUnregisterView(APIView):
    """DELETE /devices/<token>/ -> deactivate a token.

    Kept for clients already shipping this call. New callers use the
    registration key on DeviceRegisterView instead: this one puts the token
    in the request path, where logs and crash reports will keep it.
    """

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [AllowAny]

    def delete(self, request, token):
        DeviceToken.objects.filter(token=token).update(is_active=False)
        return Response(status=status.HTTP_204_NO_CONTENT)


class NotificationListView(generics.ListAPIView):
    """GET /notifications/ — the inbox (13.3), newest first. Each row's
    `data` follows engagement.notify (type, ids, route). `?unread=1` lists
    only unread ones."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsSignedIn]
    serializer_class = NotificationSerializer

    def get_queryset(self):
        rows = Notification.objects.filter(contact=self.request.auth.contact)
        if self.request.query_params.get('unread') == '1':
            rows = rows.filter(read_at__isnull=True)
        return rows


class NotificationDetailView(APIView):
    """GET one notification (13.4), DELETE it (13.4 "Delete")."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsSignedIn]

    def _row(self, request, pk):
        return Notification.objects.filter(
            pk=pk, contact=request.auth.contact).first()

    def get(self, request, pk):
        row = self._row(request, pk)
        if row is None:
            return Response({'detail': 'Not found.'}, status=404)
        return Response(NotificationSerializer(row).data)

    def delete(self, request, pk):
        row = self._row(request, pk)
        if row is None:
            return Response({'detail': 'Not found.'}, status=404)
        row.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class NotificationReadAllView(APIView):
    """POST /notifications/read-all/ — "Mark all as read" (13.6). Returns
    the ids it marked so the app's Undo can put exactly those back."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsSignedIn]

    def post(self, request):
        rows = Notification.objects.filter(
            contact=request.auth.contact, read_at__isnull=True)
        ids = list(rows.values_list('id', flat=True))
        Notification.objects.filter(id__in=ids).update(read_at=timezone.now())
        return Response({'marked': len(ids), 'ids': ids})


class NotificationMarkUnreadView(APIView):
    """POST /notifications/mark-unread/ {ids: [...]} — the Undo of 13.6.
    Only the caller's own rows; anything else is ignored."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsSignedIn]

    def post(self, request):
        raw = request.data.get('ids') or []
        if not isinstance(raw, list):
            raise ValidationError({'ids': 'A list of ids.'})
        ids = [i for i in raw if isinstance(i, int)][:500]
        updated = Notification.objects.filter(
            contact=request.auth.contact, id__in=ids).update(read_at=None)
        return Response({'updated': updated})


class NotificationPreferenceSerializer(serializers.ModelSerializer):
    quiet_start = serializers.TimeField(format='%H:%M')
    quiet_end = serializers.TimeField(format='%H:%M')

    class Meta:
        model = NotificationPreference
        fields = ['announcements', 'replies', 'reminders', 'daily_inspiration',
                  'giving', 'sms_bookings', 'email', 'quiet_hours_enabled',
                  'quiet_start', 'quiet_end']


class NotificationPreferencesView(APIView):
    """GET / PATCH /notifications/preferences/ (13.7, D-86). The row is
    created with the defaults on first read."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsSignedIn]

    def _prefs(self, request):
        prefs, _ = NotificationPreference.objects.get_or_create(
            contact=request.auth.contact)
        return prefs

    def get(self, request):
        return Response(NotificationPreferenceSerializer(self._prefs(request)).data)

    def patch(self, request):
        serializer = NotificationPreferenceSerializer(
            self._prefs(request), data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)


class NotificationUnreadCountView(APIView):
    """How many of the caller's notifications are unread.

    The home header's bell badge. Its own call so the badge does not have
    to page through the whole list; the student home already carries the
    same number in its aggregate payload.
    """

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsSignedIn]

    def get(self, request):
        count = Notification.objects.filter(
            contact=request.auth.contact, read_at__isnull=True).count()
        return Response({'unread_count': count})


class NotificationReadView(APIView):
    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsSignedIn]

    def post(self, request, pk):
        updated = Notification.objects.filter(
            pk=pk, contact=request.auth.contact, read_at__isnull=True
        ).update(read_at=timezone.now())
        return Response({'updated': bool(updated)})


class AppointmentListView(generics.ListAPIView):
    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsSignedIn]
    serializer_class = AppointmentSerializer

    def get_queryset(self):
        return Consultation.objects.filter(contact=self.request.auth.contact)


class AppointmentCreateView(generics.CreateAPIView):
    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsSignedIn]
    serializer_class = AppointmentSerializer

    def perform_create(self, serializer):
        serializer.save(
            contact=self.request.auth.contact,
            status=Consultation.Status.REQUESTED,
        )


class InspirationSerializer(serializers.ModelSerializer):
    related_teaching = serializers.SerializerMethodField()

    class Meta:
        model = DailyInspiration
        fields = ['id', 'date', 'quote', 'author', 'reflection', 'related_teaching']

    def get_related_teaching(self, obj):
        teaching = obj.related_teaching
        if teaching is None or teaching.status != teaching.Status.PUBLISHED:
            return None
        return {'slug': teaching.slug, 'topic': teaching.topic}


class InspirationTodayView(APIView):
    """Today's inspiration (or the most recent published past entry) for the
    Home hero and inspiration page (designs 19/22). Public."""

    authentication_classes = []
    permission_classes = [AllowAny]

    def get(self, request):
        entry = (
            DailyInspiration.objects.filter(
                is_published=True, date__lte=timezone.localdate())
            .select_related('related_teaching')
            .order_by('-date')
            .first()
        )
        if entry is None:
            return Response(status=status.HTTP_204_NO_CONTENT)
        return Response(InspirationSerializer(entry).data)


class InspirationRecentView(APIView):
    """The last few published inspirations, newest first — the Home hero
    carousel (design 19). Public."""

    authentication_classes = []
    permission_classes = [AllowAny]

    def get(self, request):
        entries = (
            DailyInspiration.objects.filter(
                is_published=True, date__lte=timezone.localdate())
            .select_related('related_teaching')
            .order_by('-date')[:3]
        )
        return Response(
            {'results': [InspirationSerializer(e).data for e in entries]})
