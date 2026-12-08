"""Support & privacy rules (designs 21, 22). The API and the dashboard both
go through here so the rules and the notifications live in one place.

Never log personal content (problem details, reasons, notes, screenshots,
emails): ids only.
"""
import io
import logging

from django.core.files.base import ContentFile
from django.db import transaction
from django.utils import timezone

from engagement import notify
from members.models import Contact
from profiles.storage import photos_enabled

from .models import AccountDeletionRequest, DataExportRequest, ProblemReport

logger = logging.getLogger(__name__)

DETAILS_MAX = 1000
REASON_MAX = 500
SCREENSHOT_MAX_BYTES = 5 * 1024 * 1024
SCREENSHOT_MAX_SIDE = 1600
CONTEXT_FIELDS = ('app_version', 'platform', 'os_version', 'device_model', 'locale', 'screen')


class SupportRefused(Exception):
    def __init__(self, code, field=None):
        super().__init__(code)
        self.code = code
        self.field = field


def as_bool(value):
    """A bool, or the strings "true"/"false" (multipart forms). -> bool or None."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in ('true', '1', 'yes'):
            return True
        if lowered in ('false', '0', 'no', ''):
            return False
    return None


# --- Problem reports (D-325) ------------------------------------------------------

def clean_screenshot(upload):
    """A JPEG at most SCREENSHOT_MAX_SIDE on its long side, no metadata."""
    from PIL import Image, ImageOps, UnidentifiedImageError

    if upload is None or upload.size > SCREENSHOT_MAX_BYTES:
        raise SupportRefused('invalid_screenshot', field='screenshot')
    try:
        image = Image.open(upload)
        image.verify()
        upload.seek(0)
        image = Image.open(upload)
        image = ImageOps.exif_transpose(image)
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError):
        raise SupportRefused('invalid_screenshot', field='screenshot')
    if image.format not in (None, 'JPEG', 'PNG', 'HEIF', 'WEBP', 'MPO'):
        raise SupportRefused('invalid_screenshot', field='screenshot')
    image = image.convert('RGB')
    image.thumbnail((SCREENSHOT_MAX_SIDE, SCREENSHOT_MAX_SIDE))
    out = io.BytesIO()
    image.save(out, format='JPEG', quality=85)  # no exif= : metadata dropped
    return ContentFile(out.getvalue(), name='screenshot.jpg')


def create_problem_report(contact, data, screenshot=None):
    """[data] is the request body (a dict-like). [contact] may be None."""
    category = str(data.get('category') or '').strip()
    if category not in ProblemReport.Category.values:
        raise SupportRefused('invalid_category', field='category')
    details = str(data.get('details') or '').strip()
    if not details:
        raise SupportRefused('details_required', field='details')
    if len(details) > DETAILS_MAX:
        raise SupportRefused('details_too_long', field='details')
    include_context = bool(as_bool(data.get('include_context', False)))

    screenshot_file = None
    if screenshot is not None:
        if not photos_enabled():
            raise SupportRefused('screenshots_off', field='screenshot')
        screenshot_file = clean_screenshot(screenshot)

    context = {}
    if include_context:
        for field in CONTEXT_FIELDS:
            limit = ProblemReport._meta.get_field(field).max_length
            context[field] = str(data.get(field) or '').strip()[:limit]

    with transaction.atomic():
        report = ProblemReport.objects.create(
            contact=contact, category=category, details=details,
            include_context=include_context, **context)
        report.reference = f'JCF-PR-{report.pk:06d}'
        fields = ['reference']
        if screenshot_file is not None:
            report.screenshot.save(screenshot_file.name, screenshot_file, save=False)
            fields.append('screenshot')
        report.save(update_fields=fields)
    logger.info('Problem report %s created', report.pk)
    return report


def reply_to_report(report, reply, status, user):
    """Save the office's reply and/or status. A new or changed reply is sent
    to the member in the app."""
    reply = (reply or '').strip()
    fields = []
    replied = bool(reply) and reply != report.staff_reply
    if replied:
        report.staff_reply = reply
        report.replied_by = user
        report.replied_at = timezone.now()
        fields += ['staff_reply', 'replied_by', 'replied_at']
    if status in ProblemReport.Status.values and status != report.status:
        report.status = status
        fields.append('status')
    if fields:
        report.save(update_fields=fields)
    if replied and report.contact_id:
        try:
            notify.deliver(
                report.contact, 'The office replied to your report',
                f'Open report {report.reference} to read the reply.',
                notify.notification_data('problem_report_reply', report_id=report.pk))
        except Exception:
            logger.exception('Reply notification failed for problem report %s', report.pk)
    return replied


# --- Data rights (D-326, D-327) ----------------------------------------------------

def _lock(contact):
    # Serialises a member's requests so a double tap never makes two.
    Contact.objects.select_for_update().filter(pk=contact.pk).first()


def latest_request(model, contact):
    return (model.objects.filter(contact=contact)
            .exclude(status=model.Status.CANCELLED).order_by('-created_at', '-pk').first())


def request_data_export(contact):
    """-> (request, created). An open request is returned, never doubled."""
    with transaction.atomic():
        _lock(contact)
        open_row = DataExportRequest.objects.filter(
            contact=contact, status__in=DataExportRequest.OPEN_STATUSES).first()
        if open_row is not None:
            return open_row, False
        row = DataExportRequest.objects.create(contact=contact)
    logger.info('Data export request %s created', row.pk)
    return row, True


def request_account_deletion(contact, reason=''):
    with transaction.atomic():
        _lock(contact)
        open_row = AccountDeletionRequest.objects.filter(
            contact=contact, status__in=AccountDeletionRequest.OPEN_STATUSES).first()
        if open_row is not None:
            return open_row, False
        row = AccountDeletionRequest.objects.create(
            contact=contact, reason=(reason or '').strip()[:REASON_MAX])
    logger.info('Account deletion request %s created', row.pk)
    return row, True


def cancel_account_deletion(contact):
    """-> the cancelled request. Raises SupportRefused('not_found') or
    ('not_cancellable') once the office has started."""
    with transaction.atomic():
        _lock(contact)
        row = latest_request(AccountDeletionRequest, contact)
        if row is None:
            raise SupportRefused('not_found')
        if row.status != AccountDeletionRequest.Status.PENDING:
            raise SupportRefused('not_cancellable')
        row.status = AccountDeletionRequest.Status.CANCELLED
        row.save(update_fields=['status'])
    logger.info('Account deletion request %s cancelled', row.pk)
    return row


STAFF_ACTIONS = ('in_progress', 'completed', 'declined')


def _check_action(row, action, note):
    if not row.is_open:
        raise SupportRefused('not_open')
    if action not in STAFF_ACTIONS:
        raise SupportRefused('invalid_action')
    if action == 'declined' and not (note or '').strip():
        raise SupportRefused('note_required')


def set_export_status(row, action, user, note=''):
    _check_action(row, action, note)
    row.status = action
    row.handled_by = user
    if (note or '').strip():
        row.staff_note = note.strip()
    if action == 'completed':
        row.completed_at = timezone.now()
    row.save(update_fields=['status', 'handled_by', 'staff_note', 'completed_at'])
    logger.info('Data export request %s set to %s by user %s', row.pk, action, user.pk)
    if action == 'completed':
        try:
            notify.deliver(
                row.contact, 'Your data summary has been sent',
                'Check your email for the summary of the data JCF holds about you.',
                notify.notification_data('data_export_ready'))
        except Exception:
            logger.exception('Export notification failed for request %s', row.pk)


def set_deletion_status(row, action, user, note=''):
    _check_action(row, action, note)
    if action == 'completed':
        if (note or '').strip():
            row.staff_note = note.strip()
        complete_account_deletion(row, user)
        return
    row.status = action
    row.handled_by = user
    if (note or '').strip():
        row.staff_note = note.strip()
    row.save(update_fields=['status', 'handled_by', 'staff_note'])
    logger.info('Account deletion request %s set to %s by user %s', row.pk, action, user.pk)
    if action == 'in_progress':
        title, body = ('Your account deletion has started',
                       'The office is working on your request.')
    else:
        title, body = 'Your account deletion request was declined', row.staff_note
    try:
        notify.deliver(row.contact, title, body,
                       notify.notification_data('account_deletion_update'))
    except Exception:
        logger.exception('Deletion notification failed for request %s', row.pk)


def complete_account_deletion(req, user):
    """Close the member's app account (D-88): sign out every device, stop
    pushes, remove the private profile photo, and mark the request done.

    It does NOT delete the Contact, gifts or orders: financial records are
    kept as the law requires. Staff then archive or anonymise the CRM record
    by hand, per policy.
    """
    from engagement.models import DeviceToken
    from mobile_api.models import MobileToken
    from profiles import services as profile_services

    contact = req.contact
    with transaction.atomic():
        MobileToken.objects.filter(contact=contact).delete()
        DeviceToken.objects.filter(contact=contact).delete()
        req.status = AccountDeletionRequest.Status.COMPLETED
        req.completed_at = timezone.now()
        req.handled_by = user
        req.save(update_fields=['status', 'completed_at', 'handled_by', 'staff_note'])
    try:
        profile_services.remove_photo(contact)
    except Exception:
        logger.exception('Photo removal failed for deletion request %s', req.pk)
    logger.info('Account deletion request %s completed by user %s', req.pk, user.pk)
    return req
