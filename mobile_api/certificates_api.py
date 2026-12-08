"""Certificates (Practice designs 6.19–6.22, D-168–D-170).

* `certificates/` — the signed-in holder's certificates, newest first,
  and the level they are working towards.
* `certificates/<code>/` — one of them (404 for anyone else's).
* `certificates/<code>/pdf/` — its PDF, made on the server and cached
  (D-170). A revoked certificate's PDF is refused (410, D-192).
* `verify/<code>/` — public: name, title, date and valid/revoked only
  (D-169), limited per IP because IDs are sequential (D-193). An unknown
  ID says only that it was not found.

Issuing is automatic (studies/certificates.py); nothing here creates one.
"""
import logging

from django.http import FileResponse
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from mobile_api.throttling import MobileScopedRateThrottle
from rest_framework.views import APIView

from studies import certificates as service
from studies.models import Certificate

from .authentication import IsSignedIn, MobileTokenAuthentication

logger = logging.getLogger(__name__)


def _own(request, code):
    code = service.find_code(code)
    if code is None:
        return None
    return (Certificate.objects.select_related('series')
            .filter(contact=request.member, code=code).first())


def _working_on(contact):
    """The level the holder is on, for the list's "in progress" row."""
    from .journey import STATE_DONE, build_journey
    try:
        journey, _reason = build_journey(contact)
    except Exception:
        logger.exception('Journey for certificates failed for %s', contact.pk)
        return None
    current = journey.current if journey else None
    if current is None or current.state == STATE_DONE:
        return None
    return {
        'id': current.id,
        'number': current.number,
        'title': current.module.title,
        'percent': current.percent,
    }


class CertificateListView(APIView):
    """GET certificates/ (6.19)."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsSignedIn]

    def get(self, request):
        contact = request.member
        # Reading the journey issues any certificate still owed.
        next_level = _working_on(contact)
        rows = (Certificate.objects.select_related('series')
                .filter(contact=contact).order_by('-issued_at', '-id'))
        return Response({
            'results': [service.certificate_json(c) for c in rows],
            'next_level': next_level,
        })


class CertificateDetailView(APIView):
    """GET certificates/<code>/ (6.20)."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsSignedIn]

    def get(self, request, code):
        certificate = _own(request, code)
        if certificate is None:
            return Response({'detail': 'Certificate not found.'}, status=404)
        return Response(service.certificate_json(certificate))


class CertificatePdfView(APIView):
    """GET certificates/<code>/pdf/ (6.21) — the A4 PDF."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsSignedIn]

    def get(self, request, code):
        certificate = _own(request, code)
        if certificate is None:
            return Response({'detail': 'Certificate not found.'}, status=404)
        if certificate.is_revoked:
            return Response(
                {'detail': 'This certificate has been revoked.',
                 'status': 'revoked'}, status=410)
        try:
            stored = service.pdf_file(certificate)
            handle = stored.storage.open(stored.name, 'rb')
        except Exception:
            logger.exception('Certificate PDF failed for %s', certificate.code)
            return Response(
                {'detail': 'The PDF could not be made. Try again later.'},
                status=503)
        return FileResponse(
            handle, content_type='application/pdf', as_attachment=True,
            filename=f'Certificate-{certificate.code}.pdf')


class CertificateVerifyView(APIView):
    """GET verify/<code>/ — public (6.22, D-169)."""

    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [MobileScopedRateThrottle]
    throttle_scope = 'certificate_verify'

    def get(self, request, code):
        found = service.find_code(code)
        certificate = (Certificate.objects.filter(code=found).first()
                       if found else None)
        if certificate is None:
            return Response({'status': 'not_found', 'code': found or ''},
                            status=404)
        return Response(service.public_json(certificate))
