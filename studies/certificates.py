"""Certificates of completion (Practice designs 6.19–6.22).

**When one is issued** (D-168, D-191): automatically, never by hand —

* a *level* certificate when a `LevelCompletion` is written (the D-187
  rule, mobile_api/journey.py), and for any completion that predates
  certificates the next time the journey is read;
* a *course* certificate when every lesson of a course the student can see
  is completed (the course page's rule, D-145). For the course of the
  student's own enrolment every level must be complete too (D-187), so the
  practice days and reflection count.

One per student and level, one per student and course: issuing again
returns the certificate already there (a database constraint backs that up
against two requests at once).

**The ID** is JCF-C-YYYY-NNNN: the issue year and a number counted per year
from 1, padded to four digits (a fifth appears after 9999). Numbers come
from `CertificateCounter` under a row lock, so they never repeat.

**The name** is the contact's `full_name` when issued — the legal name on
the record (D-168). The title and name are snapshots.

**Revoking** (D-192): staff revoke with a reason and can restore. The
holder still sees a revoked certificate, marked revoked; verification
says "revoked"; the PDF is refused.

**PDFs** (D-170): made on the server with reportlab — A4 landscape, the
foundation's wordmark, the holder, the title, the date, the ID and a QR
code of the verification link — on first request, then kept in default
storage (R2 in production) under the certificate's code and revision.
English only (D-194): a contact has no stored language to print in.
"""
import io
import logging
import re
from pathlib import Path

from django.conf import settings
from django.core.files.base import ContentFile
from django.db import IntegrityError, transaction
from django.db.models import F
from django.utils import timezone

from .models import Certificate, CertificateCounter, Enrolment, LevelCompletion

logger = logging.getLogger(__name__)

CODE_RE = re.compile(r'JCF-C-(\d{4})-(\d{4,})', re.IGNORECASE)


# ---------------------------------------------------------------------------
# Codes
# ---------------------------------------------------------------------------

def format_code(year, number):
    return f'JCF-C-{year}-{number:04d}'


def find_code(text):
    """The certificate ID in [text] — a bare ID or any link that ends in
    one (the website's /verify/<id>, this server's) — upper-cased, or
    None."""
    match = CODE_RE.search(text or '')
    if match is None:
        return None
    return format_code(int(match.group(1)), int(match.group(2)))


def next_number(year):
    """The next number for [year]. Call inside a transaction: the UPDATE
    holds the counter row until it commits, so concurrent issues queue."""
    CertificateCounter.objects.get_or_create(year=year)
    CertificateCounter.objects.filter(year=year).update(last=F('last') + 1)
    return CertificateCounter.objects.get(year=year).last


def verify_url(code):
    base = settings.CERTIFICATE_VERIFY_BASE_URL
    if not base.endswith('/'):
        base += '/'
    return f'{base}{code}'


# ---------------------------------------------------------------------------
# Issuing
# ---------------------------------------------------------------------------

def _issue(lookup, defaults):
    """Get the certificate matching [lookup], or create it with a fresh
    number. Safe against a concurrent issue of the same certificate."""
    existing = Certificate.objects.filter(**lookup).first()
    if existing is not None:
        return existing, False
    now = timezone.now()
    try:
        with transaction.atomic():
            # Two requests can pass the check above together; the unique
            # constraints make the second one fail here, and it reads the
            # first one's row below.
            number = next_number(now.year)
            certificate = Certificate.objects.create(
                **lookup, **defaults,
                code=format_code(now.year, number),
                year=now.year, number=number, issued_at=now)
    except IntegrityError:
        certificate = Certificate.objects.filter(**lookup).first()
        if certificate is None:
            raise
        return certificate, False
    notify_certificate_issued(certificate)
    return certificate, True


def notify_certificate_issued(certificate):
    """Inbox + push for a newly issued certificate (D-271: tapping it
    opens the certificate, 6.20). Best effort: never fails the issue."""
    try:
        from engagement.notify import deliver, notification_data

        deliver(
            certificate.contact,
            'Your certificate is ready',
            f'{certificate.title} · {certificate.code}',
            notification_data('certificate_issued', code=certificate.code),
        )
    except Exception:
        logger.exception('Certificate notice failed for %s', certificate.pk)


def issue_level_certificate(completion, level_number, enrolment=None):
    """The certificate for a `LevelCompletion`; issued once."""
    module = completion.module
    enrolment = enrolment or completion.enrolment
    context = ''
    if enrolment is not None and enrolment.program_id:
        context = enrolment.program.title
    return _issue(
        {'contact': completion.contact, 'module': module,
         'kind': Certificate.Kind.LEVEL},
        {'series': module.series,
         'level_completion': completion,
         'level_number': level_number,
         'title': f'Level {level_number} · {module.title}',
         'context_title': context,
         'holder_name': completion.contact.full_name})


def issue_course_certificate(contact, series):
    """The certificate for a finished course; issued once."""
    return _issue(
        {'contact': contact, 'series': series,
         'kind': Certificate.Kind.COURSE},
        {'title': series.title,
         'context_title': '',
         'holder_name': contact.full_name})


def course_is_complete(contact, series):
    """Every lesson of [series] the contact can see is completed — and, for
    the course of one of their enrolments, every level is complete (D-191).
    """
    from mobile_api.courses_api import course_lessons, course_status, progress_maps

    lessons = course_lessons(series, contact)
    progress_by_id, completed_ids = progress_maps(contact)
    status, _done = course_status(lessons, progress_by_id, completed_ids)
    if status != 'completed':
        return False
    if Enrolment.objects.filter(contact=contact, series=series).exists():
        level_modules = {t.module_id for t in lessons if t.module_id}
        completed = set(LevelCompletion.objects.filter(
            contact=contact, module_id__in=level_modules)
            .values_list('module_id', flat=True))
        if level_modules - completed:
            return False
    return True


def sync_course_certificate(contact, series):
    """Issues the course certificate when the course is now complete.
    -> the certificate or None. Never raises: issuing must not fail the
    lesson save that triggered it."""
    if contact is None or series is None:
        return None
    try:
        existing = Certificate.objects.filter(
            contact=contact, series=series,
            kind=Certificate.Kind.COURSE).first()
        if existing is not None:
            return existing
        if not course_is_complete(contact, series):
            return None
        certificate, _created = issue_course_certificate(contact, series)
        return certificate
    except Exception:
        logger.exception('Course certificate failed for contact %s, '
                         'series %s', contact.pk, series.pk)
        return None


# ---------------------------------------------------------------------------
# Staff actions (D-192)
# ---------------------------------------------------------------------------

def revoke(certificate, reason='', user=None):
    if certificate.is_revoked:
        return certificate
    certificate.revoked_at = timezone.now()
    certificate.revoked_reason = (reason or '').strip()[:255]
    certificate.revoked_by = user if getattr(user, 'pk', None) else None
    certificate.save(update_fields=[
        'revoked_at', 'revoked_reason', 'revoked_by'])
    return certificate


def restore(certificate):
    if not certificate.is_revoked:
        return certificate
    certificate.revoked_at = None
    certificate.revoked_reason = ''
    certificate.revoked_by = None
    certificate.save(update_fields=[
        'revoked_at', 'revoked_reason', 'revoked_by'])
    return certificate


def reissue_snapshot(certificate):
    """Takes the holder's name from the record again (after a correction)
    and bumps the revision, so the next PDF shows it."""
    certificate.holder_name = certificate.contact.full_name
    certificate.revision = F('revision') + 1
    certificate.save(update_fields=['holder_name', 'revision'])
    certificate.refresh_from_db()
    return certificate


# ---------------------------------------------------------------------------
# JSON
# ---------------------------------------------------------------------------

def _iso(value):
    return value.isoformat() if value else None


def certificate_json(certificate):
    """The holder's own view (6.19, 6.20)."""
    return {
        'code': certificate.code,
        'kind': certificate.kind,
        'title': certificate.title,
        'context_title': certificate.context_title,
        'holder_name': certificate.holder_name,
        'level_number': certificate.level_number,
        'module_id': certificate.module_id,
        'series_slug': (certificate.series.slug
                        if certificate.series_id else None),
        'issued_at': _iso(certificate.issued_at),
        'status': 'revoked' if certificate.is_revoked else 'valid',
        'revoked_at': _iso(certificate.revoked_at),
        'verify_url': verify_url(certificate.code),
        'revision': certificate.revision,
    }


def public_json(certificate):
    """What anyone may see (D-169): the name, the title, the date and
    whether it is valid — nothing else about the holder."""
    return {
        'code': certificate.code,
        'status': 'revoked' if certificate.is_revoked else 'valid',
        'holder_name': certificate.holder_name,
        'title': certificate.title,
        'context_title': certificate.context_title,
        'issued_at': _iso(certificate.issued_at),
    }


# ---------------------------------------------------------------------------
# PDF (D-170)
# ---------------------------------------------------------------------------

INK = (0x0B / 255, 0x1B / 255, 0x4D / 255)
BODY = (0x2A / 255, 0x3A / 255, 0x66 / 255)
META = (0x66 / 255, 0x73 / 255, 0x9A / 255)
GOLD = (0xE8 / 255, 0xC7 / 255, 0x7A / 255)
GOLD_INK = (0x9A / 255, 0x6A / 255, 0x0B / 255)
CREAM = (0xFF / 255, 0xFC / 255, 0xF5 / 255)


FONT_DIR = Path(__file__).resolve().parent / 'fonts'
_fonts = None


def _register_fonts():
    """Inter (the app's body font, OFL) so names with letters beyond
    Latin-1 (ɛ, ɔ, ŋ…) print — Plus Jakarta Sans lacks them; Helvetica if
    the files are missing. -> (regular, bold, display)."""
    global _fonts
    if _fonts is not None:
        return _fonts
    try:
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        pdfmetrics.registerFont(
            TTFont('JCF-Regular', str(FONT_DIR / 'Inter-Regular.ttf')))
        pdfmetrics.registerFont(
            TTFont('JCF-Bold', str(FONT_DIR / 'Inter-Bold.ttf')))
        pdfmetrics.registerFont(TTFont(
            'JCF-Display', str(FONT_DIR / 'Inter-ExtraBold.ttf')))
        _fonts = ('JCF-Regular', 'JCF-Bold', 'JCF-Display')
    except Exception:
        logger.warning('Certificate fonts missing; using Helvetica')
        _fonts = ('Helvetica', 'Helvetica-Bold', 'Helvetica-Bold')
    return _fonts


def qr_png(data, box_size=10):
    import qrcode
    image = qrcode.make(data, box_size=box_size, border=1)
    buffer = io.BytesIO()
    image.save(buffer, format='PNG')
    return buffer.getvalue()


def render_pdf(certificate):
    """-> the certificate as A4 landscape PDF bytes."""
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen import canvas

    regular, bold, display = _register_fonts()
    width, height = landscape(A4)
    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=(width, height))
    pdf.setTitle(f'Certificate {certificate.code}')
    pdf.setAuthor('Jan Cosmic Foundation')
    pdf.setSubject(certificate.title)

    # Paper and the gold frame.
    pdf.setFillColorRGB(*CREAM)
    pdf.rect(0, 0, width, height, stroke=0, fill=1)
    pdf.setStrokeColorRGB(*GOLD)
    pdf.setLineWidth(3)
    pdf.roundRect(28, 28, width - 56, height - 56, 14, stroke=1, fill=0)
    pdf.setLineWidth(1)
    pdf.roundRect(38, 38, width - 76, height - 76, 10, stroke=1, fill=0)

    centre = width / 2
    pdf.setFillColorRGB(*INK)
    pdf.setFont(bold, 16)
    pdf.drawCentredString(centre, height - 92, 'JAN COSMIC FOUNDATION')

    pdf.setFillColorRGB(*GOLD_INK)
    pdf.setFont(bold, 13)
    pdf.drawCentredString(centre, height - 140, 'CERTIFICATE OF COMPLETION')

    pdf.setFillColorRGB(*META)
    pdf.setFont(regular, 13)
    pdf.drawCentredString(centre, height - 190, 'This certifies that')

    pdf.setFillColorRGB(*INK)
    name_size = 34
    while (name_size > 18 and pdf.stringWidth(
            certificate.holder_name, display, name_size)
            > width - 200):
        name_size -= 2
    pdf.setFont(display, name_size)
    pdf.drawCentredString(centre, height - 240, certificate.holder_name)

    pdf.setFillColorRGB(*BODY)
    pdf.setFont(regular, 14)
    pdf.drawCentredString(centre, height - 285, 'has completed')
    title_size = 20
    while (title_size > 12 and pdf.stringWidth(
            certificate.title, bold, title_size)
            > width - 200):
        title_size -= 1
    pdf.setFillColorRGB(*INK)
    pdf.setFont(bold, title_size)
    pdf.drawCentredString(centre, height - 315, certificate.title)
    if certificate.context_title:
        pdf.setFillColorRGB(*BODY)
        pdf.setFont(regular, 14)
        pdf.drawCentredString(
            centre, height - 342, f'of the {certificate.context_title}')

    # Issued and ID at the bottom left, the QR at the bottom right.
    left = 80
    pdf.setFillColorRGB(*META)
    pdf.setFont(regular, 10)
    pdf.drawString(left, 150, 'Issued')
    pdf.drawString(left, 108, 'Certificate ID')
    pdf.setFillColorRGB(*INK)
    pdf.setFont(bold, 13)
    issued = timezone.localtime(certificate.issued_at)
    pdf.drawString(left, 132, f'{issued.day} {issued:%B %Y}')
    pdf.drawString(left, 90, certificate.code)

    link = verify_url(certificate.code)
    size = 104
    qr_x = width - 80 - size
    pdf.drawImage(ImageReader(io.BytesIO(qr_png(link))), qr_x, 80,
                  width=size, height=size)
    pdf.setFillColorRGB(*META)
    pdf.setFont(regular, 8)
    pdf.drawRightString(width - 80, 68, link)
    pdf.drawRightString(width - 80, 194, 'Scan to verify')

    pdf.showPage()
    pdf.save()
    return buffer.getvalue()


def pdf_file(certificate):
    """The stored PDF for the certificate's current revision, made now if
    there is none. -> the FieldFile."""
    if (certificate.pdf and certificate.pdf_revision == certificate.revision
            and certificate.pdf.storage.exists(certificate.pdf.name)):
        return certificate.pdf
    content = render_pdf(certificate)
    old = certificate.pdf.name if certificate.pdf else None
    name = f'{certificate.code}-r{certificate.revision}.pdf'
    certificate.pdf.save(name, ContentFile(content), save=False)
    certificate.pdf_revision = certificate.revision
    certificate.save(update_fields=['pdf', 'pdf_revision'])
    if old and old != certificate.pdf.name:
        try:
            certificate.pdf.storage.delete(old)
        except Exception:  # an orphaned old file is harmless
            logger.warning('Could not delete old certificate PDF %s', old)
    return certificate.pdf
