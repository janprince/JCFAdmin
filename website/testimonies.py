"""Member testimonies (design 17): submit, moderate, publish, withdraw.

- The writer chooses how their name appears (short, full, anonymous) and
  whether the website and printed materials may use it (D-61, D-284).
  Sending is their consent to publication in the app as chosen; the time
  is recorded.
- An editor may shorten the text; the writer approves the edit before it
  goes live (D-63). "Keep my version" sends it back to the editor, who
  publishes the original or declines.
- A testimony can be withdrawn at any time, also after publishing (D-292).
- An anonymous testimony never carries the writer's name anywhere public.
"""
from django.db import transaction
from django.utils import timezone

from engagement.notify import deliver, notification_data

from .models import Testimonial

TITLE_MAX_LENGTH = 120
BODY_MAX_LENGTH = 2000
BODY_MIN_LENGTH = 20
ANONYMOUS_NAME = 'A member'


class TestimonyError(Exception):
    def __init__(self, code, message, status=400):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def short_name(full_name):
    """"Ama O." from "Ama Owusu"."""
    parts = (full_name or '').split()
    if not parts:
        return ANONYMOUS_NAME
    if len(parts) == 1:
        return parts[0]
    return f'{parts[0]} {parts[-1][0].upper()}.'


def display_name(contact, choice):
    if choice == Testimonial.NameDisplay.ANONYMOUS or contact is None:
        return ANONYMOUS_NAME
    if choice == Testimonial.NameDisplay.FULL:
        return contact.full_name
    return short_name(contact.full_name)


def _notify(t, title, body):
    if t.contact_id:
        deliver(t.contact, title, body, notification_data('testimony', id=t.id))


@transaction.atomic
def submit(contact, *, title, body, theme, name_display, website_consent, consent):
    if consent is not True:
        raise TestimonyError('consent_required', 'Please agree to publication before sending.')
    title = (title or '').strip()
    body = (body or '').strip()
    if not title or len(title) > TITLE_MAX_LENGTH:
        raise TestimonyError('bad_title', f'Give it a title of up to {TITLE_MAX_LENGTH} characters.')
    if len(body) < BODY_MIN_LENGTH or len(body) > BODY_MAX_LENGTH:
        raise TestimonyError('bad_body', f'Write between {BODY_MIN_LENGTH} and {BODY_MAX_LENGTH} characters.')
    if theme not in Testimonial.Theme.values:
        theme = Testimonial.Theme.OTHER
    if name_display not in Testimonial.NameDisplay.values:
        raise TestimonyError('bad_name', 'Choose how your name appears.')
    centre = contact.centre if contact.centre_id else None
    return Testimonial.objects.create(
        source=Testimonial.Source.APP, contact=contact, centre=centre,
        name=display_name(contact, name_display),
        role=centre.name if centre else '',
        title=title, quote=body, theme=theme, name_display=name_display,
        website_consent=bool(website_consent), consented_at=timezone.now(),
        status=Testimonial.Status.SUBMITTED, is_published=False,
    )


def _own_open(t):
    if t.status in (Testimonial.Status.WITHDRAWN, Testimonial.Status.DECLINED):
        raise TestimonyError('closed', 'This testimony is closed.')


@transaction.atomic
def approve_edit(t):
    """The writer accepts the editor's shorter version: it goes live."""
    if t.status != Testimonial.Status.CHANGES_SUGGESTED or not t.suggested_quote:
        raise TestimonyError('no_suggestion', 'There is no suggested change to approve.')
    t.quote = t.suggested_quote
    t.suggested_quote = ''
    t.status = Testimonial.Status.PUBLISHED
    t.is_published = True
    t.published_at = timezone.now()
    t.save()
    return t


@transaction.atomic
def keep_original(t):
    if t.status != Testimonial.Status.CHANGES_SUGGESTED:
        raise TestimonyError('no_suggestion', 'There is no suggested change.')
    t.suggested_quote = ''
    t.writer_kept_original = True
    t.status = Testimonial.Status.IN_REVIEW
    t.save()
    return t


@transaction.atomic
def withdraw(t):
    if t.status == Testimonial.Status.WITHDRAWN:
        return t
    t.status = Testimonial.Status.WITHDRAWN
    t.is_published = False
    t.save()
    return t


# --- Editors (dashboard) ---------------------------------------------------

def start_review(t, staff_user):
    if t.status == Testimonial.Status.SUBMITTED:
        t.status = Testimonial.Status.IN_REVIEW
        t.reviewed_by = staff_user
        t.save(update_fields=['status', 'reviewed_by', 'updated_at'])
    return t


@transaction.atomic
def suggest_edit(t, staff_user, suggested, note=''):
    _own_open(t)
    suggested = (suggested or '').strip()
    if not suggested or suggested == t.quote:
        raise TestimonyError('no_change', 'Write the shortened version.')
    t.suggested_quote = suggested[:BODY_MAX_LENGTH]
    t.editor_note = (note or '').strip()[:500]
    t.status = Testimonial.Status.CHANGES_SUGGESTED
    t.is_published = False
    t.reviewed_by = staff_user
    t.save()
    _notify(t, 'Your testimony', 'An editor suggested a change. Your answer is needed.')
    return t


@transaction.atomic
def publish(t, staff_user, health_note=None):
    """Publishes the writer's own words. Never publishes an edit the writer
    has not approved (D-63)."""
    _own_open(t)
    if t.status == Testimonial.Status.CHANGES_SUGGESTED:
        raise TestimonyError('awaiting_writer', 'The writer has not answered the suggested change.')
    if health_note is not None:
        t.health_note = bool(health_note)
    t.status = Testimonial.Status.PUBLISHED
    t.is_published = True
    t.published_at = t.published_at or timezone.now()
    t.reviewed_by = staff_user
    t.save()
    _notify(t, 'Your testimony is published', f'"{t.title}" is now in the app. Thank you for sharing.')
    return t


@transaction.atomic
def decline(t, staff_user, reason=''):
    _own_open(t)
    t.status = Testimonial.Status.DECLINED
    t.is_published = False
    t.decline_reason = (reason or '').strip()[:500]
    t.reviewed_by = staff_user
    t.save()
    _notify(t, 'About your testimony', 'An editor has replied about your testimony.')
    return t
