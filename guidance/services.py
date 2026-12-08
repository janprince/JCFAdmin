"""Guidance request rules (design 12), shared by the app API and the
dashboard. Nothing here logs a title or a message body."""
import logging

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .models import (BODY_MAX_LENGTH, TITLE_MAX_LENGTH, GuidanceCategory,
                     GuidanceMessage, GuidanceRequest)

logger = logging.getLogger(__name__)

# Open requests one member may have at once (D-265).
MAX_OPEN_PER_MEMBER = 5


def reply_days():
    """The promised reply time, in days (D-34): a server setting."""
    return int(getattr(settings, 'GUIDANCE_REPLY_DAYS', 14))


class GuidanceError(Exception):
    def __init__(self, code, message, status=400):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def _clean_body(body):
    body = (body or '').strip()
    if not body:
        raise GuidanceError('body_required', 'Write your request first.')
    if len(body) > BODY_MAX_LENGTH:
        raise GuidanceError('body_too_long', 'Your request is too long.')
    return body


@transaction.atomic
def create_request(contact, *, kind, title, body, category=None, follow_up_of=None):
    if kind not in GuidanceRequest.Kind.values:
        raise GuidanceError('bad_kind', 'Unknown kind of request.')
    title = (title or '').strip()
    if not title:
        raise GuidanceError('title_required', 'Give your request a short title.')
    if len(title) > TITLE_MAX_LENGTH:
        raise GuidanceError('title_too_long', 'The title is too long.')
    body = _clean_body(body)
    if category is not None and not category.is_active:
        category = None
    if follow_up_of is not None and follow_up_of.contact_id != contact.pk:
        follow_up_of = None
    open_count = GuidanceRequest.objects.filter(
        contact=contact, status__in=GuidanceRequest.OPEN).count()
    if open_count >= MAX_OPEN_PER_MEMBER:
        raise GuidanceError(
            'too_many', 'You have several requests waiting. Please wait for a reply first.', 429)
    request = GuidanceRequest.objects.create(
        contact=contact, kind=kind, title=title, category=category, follow_up_of=follow_up_of)
    GuidanceMessage.objects.create(request=request, author=GuidanceMessage.Author.MEMBER, body=body)
    return request


@transaction.atomic
def add_member_message(request, body):
    """"Add something to this request" (12.9) — only while it is open."""
    request = GuidanceRequest.objects.select_for_update().get(pk=request.pk)
    if not request.is_open:
        raise GuidanceError('closed', 'This request is no longer open. Ask a follow-up instead.', 409)
    message = GuidanceMessage.objects.create(
        request=request, author=GuidanceMessage.Author.MEMBER, body=_clean_body(body))
    request.save(update_fields=['updated_at'])
    return message


@transaction.atomic
def withdraw(request):
    """Withdrawing is possible until a reply arrives (D-38)."""
    request = GuidanceRequest.objects.select_for_update().get(pk=request.pk)
    if not request.is_open:
        raise GuidanceError('not_open', 'Only a request still waiting can be withdrawn.', 409)
    request.status = GuidanceRequest.Status.WITHDRAWN
    request.closed_at = timezone.now()
    request.closed_by = GuidanceRequest.ClosedBy.MEMBER
    request.save()
    return request


@transaction.atomic
def close_by_member(request, helpful=None):
    """"Thank you, close" (12.10). A closed request stays readable."""
    request = GuidanceRequest.objects.select_for_update().get(pk=request.pk)
    if request.status != GuidanceRequest.Status.ANSWERED:
        raise GuidanceError('not_answered', 'Only an answered request can be closed.', 409)
    request.status = GuidanceRequest.Status.CLOSED
    request.closed_at = timezone.now()
    request.closed_by = GuidanceRequest.ClosedBy.MEMBER
    if helpful is not None:
        request.helpful = helpful
    request.save()
    return request


def set_helpful(request, helpful):
    if request.status not in (GuidanceRequest.Status.ANSWERED, GuidanceRequest.Status.CLOSED):
        raise GuidanceError('not_answered', 'There is no reply yet.', 409)
    request.helpful = helpful
    request.save(update_fields=['helpful', 'updated_at'])
    return request


def mark_read_by_member(request):
    """The member opened the thread: the team's replies are read."""
    return GuidanceMessage.objects.filter(
        request=request, author=GuidanceMessage.Author.STAFF, read_at__isnull=True,
    ).update(read_at=timezone.now())


def mark_read_by_staff(request):
    return GuidanceMessage.objects.filter(
        request=request, author=GuidanceMessage.Author.MEMBER, read_at__isnull=True,
    ).update(read_at=timezone.now())


# ---------------------------------------------------------------------------
# Staff
# ---------------------------------------------------------------------------

def mark_with_master(request, staff_user):
    if request.status != GuidanceRequest.Status.SENT:
        return request
    request.status = GuidanceRequest.Status.WITH_MASTER
    request.with_master_at = timezone.now()
    if request.assigned_to_id is None:
        request.assigned_to = staff_user
    request.save()
    return request


@transaction.atomic
def staff_reply(request, staff_user, body, suggested_teaching=None):
    """A reply from the guidance team: the request is answered and the
    member is told a reply has arrived — never what it says."""
    request = GuidanceRequest.objects.select_for_update().get(pk=request.pk)
    if request.status == GuidanceRequest.Status.WITHDRAWN:
        raise GuidanceError('withdrawn', 'The member withdrew this request.')
    message = GuidanceMessage.objects.create(
        request=request, author=GuidanceMessage.Author.STAFF, staff_user=staff_user,
        body=_clean_body(body), suggested_teaching=suggested_teaching)
    now = timezone.now()
    request.status = GuidanceRequest.Status.ANSWERED
    request.answered_at = now
    request.closed_at = None
    request.closed_by = ''
    if request.with_master_at is None:
        request.with_master_at = now
    if request.assigned_to_id is None:
        request.assigned_to = staff_user
    request.save()
    transaction.on_commit(lambda: notify_reply(request.pk))
    return message


def staff_close(request, staff_user):
    request.status = GuidanceRequest.Status.CLOSED
    request.closed_at = timezone.now()
    request.closed_by = GuidanceRequest.ClosedBy.STAFF
    request.save()
    return request


def notify_reply(request_id):
    """Inbox + push. Says only that a reply arrived (12.6)."""
    from engagement.notify import deliver, notification_data

    request = GuidanceRequest.objects.select_related('contact').filter(pk=request_id).first()
    if request is None:
        return False
    title = 'A reply has arrived'
    body = 'Open the app to read it.'
    data = notification_data('guidance', id=request.id)
    try:
        deliver(request.contact, title, body, data)
    except Exception:  # best effort: the reply itself is saved
        logger.exception('Guidance reply notice failed for request %s', request_id)
        return False
    return True


def active_categories():
    return GuidanceCategory.objects.filter(is_active=True)
