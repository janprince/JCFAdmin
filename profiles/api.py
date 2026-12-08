"""Profile & membership API (design 20), under /api/mobile/v1/profile/.

Signed-in members only. Nothing here writes to the Contact record: edits
become change requests the office reviews (D-80).
"""
import json
from datetime import datetime

from django.conf import settings
from django.http import FileResponse, Http404
from django.utils import timezone
from rest_framework import status
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response
from mobile_api.throttling import MobileScopedRateThrottle
from rest_framework.views import APIView

from mobile_api.authentication import IsSignedIn, MobileTokenAuthentication

from . import services
from .models import MemberProfile, ProfileChangeRequest
from .services import ProfileRefused
from .storage import photo_link, photos_enabled, private_photo_storage, read_photo_link


def _refused(error, http=status.HTTP_400_BAD_REQUEST):
    body = {'code': error.code, 'detail': error.detail}
    if error.field:
        body['field'] = error.field
    return Response(body, status=http)


def _photo_url(request, profile):
    if profile and profile.photo:
        return photo_link(request, 'profile', profile.pk)
    return None


def request_json(change_request, request):
    items = []
    for item in change_request.changes:
        row = dict(item)
        if row['field'] == services.PHOTO_FIELD and change_request.photo \
                and row.get('status') == services.ITEM_PENDING:
            row['photo_url'] = photo_link(request, 'request', change_request.pk)
        items.append(row)
    return {
        'id': change_request.pk,
        'status': change_request.status,
        'note': change_request.note,
        'created_at': change_request.created_at.isoformat(),
        'reviewed_at': change_request.reviewed_at.isoformat() if change_request.reviewed_at else None,
        'changes': items,
    }


def profile_json(contact, request):
    services.issue_membership_number(contact, notify_member=False)
    profile = services.profile_of(contact)
    pending = ProfileChangeRequest.objects.filter(
        contact=contact, status=ProfileChangeRequest.Status.PENDING)
    pending_fields = sorted({f for r in pending for f in r.pending_fields})
    return {
        'id': contact.pk,
        'full_name': contact.full_name,
        'gender': contact.gender,
        'date_of_birth': services.current_value(contact, 'date_of_birth'),
        'phone': services.current_value(contact, 'phone'),
        'telephone': services.current_value(contact, 'telephone'),
        'email': contact.email or '',
        'profession': contact.profession,
        'residence': contact.residence,
        'hometown': contact.hometown,
        'country': contact.country,
        'centre': ({'id': contact.centre_id, 'name': contact.centre.name}
                   if contact.centre_id else None),
        'is_member': contact.is_member,
        'is_student': contact.is_student,
        'is_active': contact.is_active,
        'student': services.student_summary(contact),
        'membership_number': profile.membership_number,
        # D-84: when the record was made, until a joined date exists.
        'on_record_since': timezone.localtime(contact.created_at).date().isoformat(),
        'photo_url': _photo_url(request, profile),
        'photos_enabled': photos_enabled(),
        'leader_may_contact': profile.leader_may_contact,
        'show_name_in_groups': profile.show_name_in_groups,
        'show_name_on_testimonies': profile.show_name_on_testimonies,
        'pending_fields': pending_fields,
        'pending_count': pending.count(),
        'editable_fields': list(services.EDITABLE_FIELDS),
    }


class _Base(APIView):
    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsSignedIn]

    @property
    def contact(self):
        return self.request.auth.contact


class ProfileView(_Base):
    def get(self, request):
        return Response(profile_json(self.contact, request))


PREFERENCE_FIELDS = ('leader_may_contact', 'show_name_in_groups', 'show_name_on_testimonies')


class PreferencesView(_Base):
    """Consents the member owns, so they change straight away: "centre
    leader can contact me" (D-317) and what others see (D-329). Send any of
    PREFERENCE_FIELDS, each a bool."""

    def patch(self, request):
        data = request.data if hasattr(request.data, 'get') else {}
        values = {}
        for field in PREFERENCE_FIELDS:
            if field in data:
                value = data.get(field)
                if not isinstance(value, bool):
                    return Response({'code': 'invalid_value', 'field': field},
                                    status=status.HTTP_400_BAD_REQUEST)
                values[field] = value
        if not values:
            return Response({'code': 'invalid_value'}, status=status.HTTP_400_BAD_REQUEST)
        profile = services.profile_of(self.contact)
        for field, value in values.items():
            setattr(profile, field, value)
        profile.save(update_fields=[*values, 'updated_at'])
        return Response(profile_json(self.contact, request))


class ChangeRequestsView(_Base):
    parser_classes = [JSONParser, MultiPartParser, FormParser]

    def get(self, request):
        rows = ProfileChangeRequest.objects.filter(contact=self.contact)[:30]
        return Response({'results': [request_json(r, request) for r in rows]})

    def post(self, request):
        changes = request.data.get('changes', {})
        if isinstance(changes, str):
            try:
                changes = json.loads(changes or '{}')
            except ValueError:
                return Response({'code': 'invalid_request'}, status=status.HTTP_400_BAD_REQUEST)
        try:
            created = services.create_request(
                self.contact, changes,
                note=request.data.get('note', ''),
                photo=request.FILES.get('photo'),
                email_token=request.data.get('email_verification', ''))
        except ProfileRefused as error:
            return _refused(error)
        return Response(request_json(created, request), status=status.HTTP_201_CREATED)


class ChangeRequestWithdrawView(_Base):
    def post(self, request, pk):
        row = ProfileChangeRequest.objects.filter(contact=self.contact, pk=pk).first()
        if row is None:
            return Response({'code': 'not_found'}, status=status.HTTP_404_NOT_FOUND)
        try:
            services.withdraw(row)
        except ProfileRefused as error:
            return _refused(error, status.HTTP_409_CONFLICT)
        return Response(request_json(row, request))


class EmailCodeView(_Base):
    """Step 1 of a sign-in email change: a code to the NEW address."""

    throttle_classes = [MobileScopedRateThrottle]
    throttle_scope = 'request_code'

    def post(self, request):
        try:
            email, retry_after, code = services.request_email_code(
                self.contact, request.data.get('email', ''))
        except ProfileRefused as error:
            return _refused(error)
        from mobile_api.otp import mask_email

        body = {'status': 'sent', 'masked_destination': mask_email(email),
                'retry_after': retry_after}
        if code and settings.DEBUG:
            body['dev_code'] = code
        return Response(body)


class EmailConfirmView(_Base):
    """Step 2: the code back. -> a token the change request carries."""

    def post(self, request):
        try:
            token = services.confirm_email_code(
                self.contact, request.data.get('email', ''), request.data.get('code', ''))
        except ProfileRefused as error:
            http = (status.HTTP_429_TOO_MANY_REQUESTS if error.code == 'too_many_attempts'
                    else status.HTTP_400_BAD_REQUEST)
            return _refused(error, http)
        return Response({'status': 'verified', 'email_verification': token})


class PhotoView(_Base):
    """DELETE: remove your photo at once (D-316)."""

    def delete(self, request):
        services.remove_photo(self.contact)
        return Response(profile_json(self.contact, request))


class PhotoFileView(APIView):
    """The bytes of one photo, behind a signed link that lasts minutes.

    The link is only ever made inside the owner's authenticated profile,
    card or change-request response; it is the only way to the file.
    """

    authentication_classes = []
    permission_classes = []

    def get(self, request, token):
        found = read_photo_link(token)
        if found is None:
            raise Http404
        kind, pk = found
        if kind == 'profile':
            row = MemberProfile.objects.filter(pk=pk).first()
        else:
            row = ProfileChangeRequest.objects.filter(
                pk=pk, status=ProfileChangeRequest.Status.PENDING).first()
        if row is None or not row.photo:
            raise Http404
        try:
            handle = private_photo_storage.open(row.photo.name, 'rb')
        except Exception:
            raise Http404
        response = FileResponse(handle, content_type='image/jpeg')
        response['Cache-Control'] = 'private, no-store'
        return response


def card_json(contact, request):
    services.issue_membership_number(contact, notify_member=False)
    profile = services.profile_of(contact)
    active = bool(contact.is_active and (contact.is_member or contact.is_student))
    return {
        'full_name': contact.full_name,
        'membership_number': profile.membership_number,
        'centre': contact.centre.name if contact.centre_id else '',
        'is_member': contact.is_member,
        'is_student': contact.is_student,
        'student': services.student_summary(contact),
        'status': 'active' if active else 'inactive',
        'photo_url': _photo_url(request, profile),
        # D-83: a signed code, never the phone number or email.
        'qr': services.card_qr_payload(profile, request) if active and not profile.card_revoked else '',
        'revoked': profile.card_revoked,
        'updated_at': timezone.now().isoformat(),
    }


class CardView(_Base):
    def get(self, request):
        return Response(card_json(self.contact, request))


class CardReissueView(_Base):
    """"Get a new code" (20.10): the old QR stops working at once."""

    def post(self, request):
        services.profile_of(self.contact).rotate_card_key()
        return Response(card_json(self.contact, request))


def _parse_before(raw):
    if not raw:
        return None
    try:
        value = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return value if timezone.is_aware(value) else timezone.make_aware(value)


class ActivityView(_Base):
    def get(self, request):
        kind = request.query_params.get('kind') or None
        if kind and kind not in services.ACTIVITY_KINDS:
            kind = None
        items, next_before = services.activity_feed(
            self.contact, kind=kind, before=_parse_before(request.query_params.get('before')))
        return Response({'results': items, 'next_before': next_before})


class ActivityDetailView(_Base):
    def get(self, request, source, pk):
        item = services.activity_detail(self.contact, source, pk)
        if item is None:
            return Response({'code': 'not_found'}, status=status.HTTP_404_NOT_FOUND)
        return Response(item)


class ActivityHideView(_Base):
    """Remove a practice or learning entry from My activity (D-85). The
    record itself stays. DELETE puts it back (the app's Undo)."""

    def post(self, request, source, pk):
        try:
            services.hide_activity(self.contact, source, pk)
        except ProfileRefused as error:
            http = (status.HTTP_404_NOT_FOUND if error.code == 'not_found'
                    else status.HTTP_403_FORBIDDEN)
            return _refused(error, http)
        return Response(status=status.HTTP_204_NO_CONTENT)

    def delete(self, request, source, pk):
        try:
            services.unhide_activity(self.contact, source, pk)
        except ProfileRefused as error:
            return _refused(error, status.HTTP_403_FORBIDDEN)
        return Response(status=status.HTTP_204_NO_CONTENT)
