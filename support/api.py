"""Support, help centre and data-rights API (designs 21, 22), mounted under
/api/mobile/v1/support/ and /api/mobile/v1/privacy/.

Contact details, the FAQ and "report a problem" are open to guests; the
privacy requests and "my reports" need a signed-in member.
"""
from django.db.models import Case, F, IntegerField, Q, Value, When
from rest_framework import status
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response
from mobile_api.throttling import MobileScopedRateThrottle
from rest_framework.views import APIView

from centres.models import Centre
from mobile_api.authentication import (IsSignedIn, MobileTokenAuthentication,
                                       OptionalMobileTokenAuthentication)
from mobile_api.models import MobileToken
from teachings.models import Teaching

from . import services
from .models import (AccountDeletionRequest, DataExportRequest, FaqEntry,
                     ProblemReport, SupportSettings)
from .services import SupportRefused

Q_MAX = 100
REPORTS_MAX = 30


def _refused(error, http=status.HTTP_400_BAD_REQUEST):
    body = {'code': error.code}
    if error.field:
        body['field'] = error.field
    return Response(body, status=http)


def _iso(value):
    return value.isoformat() if value else None


def _hhmm(value):
    return value.strftime('%H:%M') if value else ''


def _signed_in_contact(request):
    return request.auth.contact if isinstance(request.auth, MobileToken) else None


class _Optional(APIView):
    authentication_classes = [OptionalMobileTokenAuthentication]
    permission_classes = []


class _SignedIn(APIView):
    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsSignedIn]

    @property
    def contact(self):
        return self.request.auth.contact


# --- Contact & support, About (21, D-324) ------------------------------------------

def _centre_json(contact):
    if contact is None or not contact.centre_id:
        return None
    centre = contact.centre
    if not centre.is_active:
        return None
    return {
        'id': centre.pk,
        'name': centre.name,
        'phone': str(centre.contact_phone or ''),
        'email': centre.contact_email or '',
        'whatsapp_link': centre.whatsapp_link or '',
    }


class SupportView(_Optional):
    def get(self, request):
        cfg = SupportSettings.load()
        published = Teaching.objects.filter(status=Teaching.Status.PUBLISHED)
        languages = published.order_by().values('language').distinct().count()
        return Response({
            'channels': {'whatsapp': cfg.whatsapp, 'email': cfg.email, 'phone': cfg.phone},
            'office_days': cfg.office_weekdays(),
            'office_opens': _hhmm(cfg.office_opens),
            'office_closes': _hhmm(cfg.office_closes),
            'about': {
                'centres': Centre.objects.filter(is_active=True).count(),
                'teachings': published.count(),
                'languages': max(languages, 1),
                'website': cfg.website,
                'story_url': cfg.story_url,
                'social': cfg.social_links(),
            },
            'centre': _centre_json(_signed_in_contact(request)),
        })


# --- FAQ (22, D-328) ---------------------------------------------------------------

def request_language(request):
    """The first two letters of the caller's language: Accept-Language
    first (FAQ languages are not limited to settings.LANGUAGES), then the
    locale middleware's choice, then English."""
    header = request.META.get('HTTP_ACCEPT_LANGUAGE', '')
    first = header.split(',')[0].split(';')[0].strip()
    if len(first) >= 2 and first[:2].isalpha() and first != '*':
        return first[:2].lower()
    code = getattr(request, 'LANGUAGE_CODE', '') or 'en'
    return code[:2].lower()


CATEGORY_ORDER = Case(
    *[When(category=value, then=Value(i))
      for i, value in enumerate(FaqEntry.Category.values)],
    default=Value(99), output_field=IntegerField())


class FaqView(_Optional):
    def get(self, request):
        language = request_language(request)
        published = FaqEntry.objects.filter(is_published=True)
        fallback = False
        if not published.filter(language=language).exists() and language != 'en':
            language, fallback = 'en', True
        qs = published.filter(language=language)
        category = (request.query_params.get('category') or '').strip()
        if category:
            qs = qs.filter(category=category)
        q = (request.query_params.get('q') or '').strip()[:Q_MAX]
        if q:
            qs = qs.filter(Q(question__icontains=q) | Q(answer__icontains=q))
        qs = qs.annotate(category_rank=CATEGORY_ORDER).order_by('category_rank', 'order', 'id')
        return Response({
            'language': language,
            'fallback': fallback,
            'results': [
                {'id': e.pk, 'category': e.category, 'question': e.question, 'answer': e.answer}
                for e in qs
            ],
        })


class FaqHelpfulView(_Optional):
    throttle_classes = [MobileScopedRateThrottle]
    throttle_scope = 'faq_helpful'

    def post(self, request, pk):
        value = request.data.get('helpful')
        if not isinstance(value, bool):
            return Response({'code': 'invalid_value', 'field': 'helpful'},
                            status=status.HTTP_400_BAD_REQUEST)
        column = 'helpful_yes' if value else 'helpful_no'
        updated = FaqEntry.objects.filter(pk=pk, is_published=True).update(
            **{column: F(column) + 1})
        if not updated:
            return Response({'code': 'not_found'}, status=status.HTTP_404_NOT_FOUND)
        return Response(status=status.HTTP_204_NO_CONTENT)


# --- Report a problem (22, D-325) --------------------------------------------------

def report_json(report):
    return {
        'id': report.pk,
        'reference': report.reference,
        'category': report.category,
        'details': report.details,
        'status': report.status,
        'created_at': _iso(report.created_at),
        'reply': report.staff_reply,
        'replied_at': _iso(report.replied_at),
    }


class ProblemReportsView(APIView):
    """POST: anyone, guests included. GET: your own reports."""

    authentication_classes = [OptionalMobileTokenAuthentication]
    parser_classes = [JSONParser, MultiPartParser, FormParser]
    throttle_scope = 'problem_report'

    def get_permissions(self):
        if self.request.method == 'GET':
            return [IsSignedIn()]
        return []

    def get_throttles(self):
        if self.request.method == 'POST':
            return [MobileScopedRateThrottle()]
        return []

    def get(self, request):
        rows = ProblemReport.objects.filter(contact=request.auth.contact)[:REPORTS_MAX]
        return Response({'results': [report_json(r) for r in rows]})

    def post(self, request):
        try:
            report = services.create_problem_report(
                _signed_in_contact(request), request.data, request.FILES.get('screenshot'))
        except SupportRefused as error:
            return _refused(error)
        return Response({
            'id': report.pk,
            'reference': report.reference,
            'status': report.status,
            'created_at': _iso(report.created_at),
        }, status=status.HTTP_201_CREATED)


# --- Data & privacy (21, D-326, D-327) ---------------------------------------------

def privacy_request_json(row):
    if row is None:
        return None
    return {
        'id': row.pk,
        'status': row.status,
        'created_at': _iso(row.created_at),
        'completed_at': _iso(row.completed_at),
        'due_by': _iso(row.due_by),
    }


class PrivacyView(_SignedIn):
    def get(self, request):
        return Response({
            'data_export': privacy_request_json(
                services.latest_request(DataExportRequest, self.contact)),
            'account_deletion': privacy_request_json(
                services.latest_request(AccountDeletionRequest, self.contact)),
        })


class DataExportView(_SignedIn):
    def post(self, request):
        row, created = services.request_data_export(self.contact)
        return Response(privacy_request_json(row),
                        status=status.HTTP_201_CREATED if created else status.HTTP_200_OK)


class AccountDeletionView(_SignedIn):
    def post(self, request):
        if request.data.get('confirm') is not True:
            return Response({'code': 'confirm_required', 'field': 'confirm'},
                            status=status.HTTP_400_BAD_REQUEST)
        row, created = services.request_account_deletion(
            self.contact, str(request.data.get('reason') or ''))
        return Response(privacy_request_json(row),
                        status=status.HTTP_201_CREATED if created else status.HTTP_200_OK)


class AccountDeletionCancelView(_SignedIn):
    def post(self, request):
        try:
            row = services.cancel_account_deletion(self.contact)
        except SupportRefused as error:
            http = (status.HTTP_404_NOT_FOUND if error.code == 'not_found'
                    else status.HTTP_409_CONFLICT)
            return _refused(error, http)
        return Response(privacy_request_json(row))
