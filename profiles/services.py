"""Profile & membership rules (design 20).

- Change requests (D-79, D-80): which fields a member may change, how a
  request is checked, how the office's decisions are applied.
- Sign-in email change (S-09, D-315): a code to the NEW address first.
- Photos (D-81, D-316): checked, re-encoded without metadata, private.
- Membership numbers (D-82, D-314): JCF-M-#####, race-safe.
- The card's QR (D-83): a signed, revocable code with no personal data.
- My activity (D-85, D-319): one timeline from the existing records.

Personal values are never logged.
"""
import io
import logging
from datetime import date, datetime, time, timedelta

from django.core import signing
from django.core.files.base import ContentFile
from django.core.mail import send_mail
from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import F
from django.urls import reverse
from django.utils import timezone

from members.models import Contact

from .models import (ActivityHide, EmailChangeCode, EMAIL_CODE_MAX_ATTEMPTS,
                     MemberProfile, MembershipNumberCounter, ProfileChangeRequest)
from .storage import photos_enabled

logger = logging.getLogger(__name__)

# --- Fields (D-79) ------------------------------------------------------------

PERSONAL_FIELDS = ('full_name', 'gender', 'date_of_birth', 'profession',
                   'residence', 'hometown', 'country')
CONTACT_FIELDS = ('phone', 'telephone', 'email')
CENTRE_FIELD = 'centre'
PHOTO_FIELD = 'photo'
EDITABLE_FIELDS = PERSONAL_FIELDS + CONTACT_FIELDS + (CENTRE_FIELD,)
# Kept by the office only: never shown in the app, never accepted.
OFFICE_ONLY_FIELDS = ('father_name', 'mother_name', 'religion', 'referral')

MAX_TEXT = 255
NOTE_MAX = 500
PHOTO_MAX_BYTES = 8 * 1024 * 1024
PHOTO_MAX_SIDE = 1024
EMAIL_TOKEN_SALT = 'jcf.email-change'
EMAIL_TOKEN_SECONDS = 60 * 60
CARD_SALT = 'jcf.membership-card'
MEMBERSHIP_PREFIX = 'JCF-M-'

ITEM_PENDING = 'pending'
ITEM_APPROVED = 'approved'
ITEM_DECLINED = 'declined'
ITEM_WITHDRAWN = 'withdrawn'


class ProfileRefused(Exception):
    """The server will not do it; `code` is what the app reads."""

    def __init__(self, code, detail='', field=''):
        super().__init__(code)
        self.code = code
        self.detail = detail
        self.field = field


def profile_of(contact):
    profile, _ = MemberProfile.objects.get_or_create(contact=contact)
    return profile


def current_value(contact, field):
    """The record's value of [field] as the app shows it (a string, or the
    centre id)."""
    if field == CENTRE_FIELD:
        return contact.centre_id
    if field == 'date_of_birth':
        return contact.date_of_birth.isoformat() if contact.date_of_birth else ''
    if field in ('phone', 'telephone'):
        value = getattr(contact, field)
        return str(value) if value else ''
    if field == PHOTO_FIELD:
        profile = MemberProfile.objects.filter(contact=contact).first()
        return 'photo' if profile and profile.photo else ''
    return getattr(contact, field) or ''


def centre_label(centre_id):
    if centre_id is None:
        return ''
    from centres.models import Centre

    centre = Centre.objects.filter(pk=centre_id).first()
    return centre.name if centre else ''


def _clean_phone(value, required):
    from phonenumber_field.phonenumber import to_python

    value = (value or '').strip()
    if not value:
        if required:
            raise ProfileRefused('invalid_value', field='phone')
        return ''
    number = to_python(value, region=getattr(settings, 'PHONENUMBER_DEFAULT_REGION', 'GH'))
    if number is None or not number.is_valid():
        raise ProfileRefused('invalid_value', field='phone' if required else 'telephone')
    return number.as_e164


def clean_value(field, raw):
    """The canonical value for [field], or ProfileRefused."""
    if field == CENTRE_FIELD:
        if raw in (None, '', 0):
            return None
        try:
            centre_id = int(raw)
        except (TypeError, ValueError):
            raise ProfileRefused('invalid_value', field=field)
        from centres.models import Centre

        if not Centre.objects.filter(pk=centre_id, is_active=True).exists():
            raise ProfileRefused('invalid_value', field=field)
        return centre_id
    if raw is None:
        raw = ''
    if not isinstance(raw, str):
        raise ProfileRefused('invalid_value', field=field)
    value = ' '.join(raw.split()) if field != 'email' else raw.strip().lower()
    if len(value) > MAX_TEXT:
        raise ProfileRefused('invalid_value', field=field)
    if field == 'full_name':
        if len(value) < 2:
            raise ProfileRefused('invalid_value', field=field)
    elif field == 'gender':
        if value not in ('', *Contact.Gender.values):
            raise ProfileRefused('invalid_value', field=field)
    elif field == 'date_of_birth':
        if value:
            try:
                born = date.fromisoformat(value)
            except ValueError:
                raise ProfileRefused('invalid_value', field=field)
            if born > timezone.localdate() or born.year < 1900:
                raise ProfileRefused('invalid_value', field=field)
    elif field == 'phone':
        value = _clean_phone(value, required=True)
    elif field == 'telephone':
        value = _clean_phone(value, required=False)
    elif field == 'email':
        from django.core.validators import validate_email
        from django.core.exceptions import ValidationError

        try:
            validate_email(value)
        except ValidationError:
            raise ProfileRefused('invalid_value', field=field)
    elif field == 'country':
        if not value:
            raise ProfileRefused('invalid_value', field=field)
    return value


def pending_fields(contact):
    fields = set()
    for request in ProfileChangeRequest.objects.filter(
            contact=contact, status=ProfileChangeRequest.Status.PENDING):
        fields.update(request.pending_fields)
    return fields


def email_in_use(email, contact):
    return Contact.objects.filter(email__iexact=email).exclude(pk=contact.pk).exists()


# --- Sign-in email change (S-09, D-315) ---------------------------------------

def request_email_code(contact, raw_email):
    email = clean_value('email', raw_email)
    if email == (contact.email or '').strip().lower():
        raise ProfileRefused('nothing_changed', field='email')
    if email_in_use(email, contact):
        # Two records sharing one sign-in email are refused at sign-in
        # (S-09), so the change cannot be allowed to create that.
        raise ProfileRefused('email_in_use', field='email')
    latest = EmailChangeCode.objects.filter(
        contact=contact, consumed_at__isnull=True).first()
    from mobile_api.otp import RESEND_COOLDOWN_SECONDS

    if latest and latest.email == email and not latest.is_expired:
        age = (timezone.now() - latest.created_at).total_seconds()
        if age < RESEND_COOLDOWN_SECONDS:
            return email, int(RESEND_COOLDOWN_SECONDS - age), None
    row, code = EmailChangeCode.issue(contact, email)
    try:
        send_mail(
            'Confirm your new JCF sign-in email',
            (f'Hello {contact.full_name},\n\n'
             f'Your code to confirm this email for the JCF app is {code}. '
             f'It expires in 10 minutes.\n\n'
             'If you did not ask for this, you can ignore this email.'),
            settings.DEFAULT_FROM_EMAIL, [email], fail_silently=False)
    except Exception:  # delivery must never 500 the request
        logger.exception('Email-change code could not be sent (contact %s).', contact.pk)
    return email, RESEND_COOLDOWN_SECONDS, code


def confirm_email_code(contact, raw_email, code):
    """-> a signed token the change request must carry for this email."""
    email = clean_value('email', raw_email)
    row = EmailChangeCode.objects.filter(
        contact=contact, email=email, consumed_at__isnull=True).first()
    if row is None or row.is_expired:
        raise ProfileRefused('invalid_code', field='email')
    if row.attempts >= EMAIL_CODE_MAX_ATTEMPTS:
        raise ProfileRefused('too_many_attempts', field='email')
    if not row.matches((code or '').strip()):
        row.attempts += 1
        row.save(update_fields=['attempts'])
        raise ProfileRefused('invalid_code', field='email')
    row.consumed_at = timezone.now()
    row.save(update_fields=['consumed_at'])
    return signing.dumps({'c': contact.pk, 'e': email}, salt=EMAIL_TOKEN_SALT)


def email_token_ok(contact, email, token):
    try:
        data = signing.loads(token or '', salt=EMAIL_TOKEN_SALT, max_age=EMAIL_TOKEN_SECONDS)
    except signing.BadSignature:
        return False
    return isinstance(data, dict) and data.get('c') == contact.pk and data.get('e') == email


# --- Photos (D-81, D-316) -------------------------------------------------------

def clean_photo(upload):
    """A checked JPEG with no metadata (no GPS, no camera details), at most
    PHOTO_MAX_SIDE pixels on its long side. -> ContentFile."""
    from PIL import Image, ImageOps, UnidentifiedImageError

    if upload is None:
        raise ProfileRefused('invalid_photo', field=PHOTO_FIELD)
    if upload.size > PHOTO_MAX_BYTES:
        raise ProfileRefused('photo_too_large', field=PHOTO_FIELD)
    try:
        image = Image.open(upload)
        image.verify()
        upload.seek(0)
        image = Image.open(upload)
        image = ImageOps.exif_transpose(image)
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError):
        raise ProfileRefused('invalid_photo', field=PHOTO_FIELD)
    if image.format not in (None, 'JPEG', 'PNG', 'HEIF', 'WEBP', 'MPO'):
        raise ProfileRefused('invalid_photo', field=PHOTO_FIELD)
    image = image.convert('RGB')
    image.thumbnail((PHOTO_MAX_SIDE, PHOTO_MAX_SIDE))
    out = io.BytesIO()
    image.save(out, format='JPEG', quality=85)  # no exif= : metadata dropped
    return ContentFile(out.getvalue(), name='photo.jpg')


def remove_photo(contact):
    """Removing your own photo is immediate (D-316): no reason to make a
    member wait to take their face down. Pending photo requests are
    withdrawn too."""
    profile = profile_of(contact)
    if profile.photo:
        profile.photo.delete(save=False)
        profile.photo = ''
        profile.photo_approved_at = None
        profile.save(update_fields=['photo', 'photo_approved_at', 'updated_at'])
    for request in ProfileChangeRequest.objects.filter(
            contact=contact, status=ProfileChangeRequest.Status.PENDING):
        item = request.item(PHOTO_FIELD)
        if item and item.get('status') == ITEM_PENDING:
            item['status'] = ITEM_WITHDRAWN
            request.status = overall_status(request.changes)
            request.save(update_fields=['changes', 'status'])


# --- Change requests (D-80) -----------------------------------------------------

def create_request(contact, raw_changes, note='', photo=None, email_token=''):
    """Check and store one request (20.6). -> ProfileChangeRequest."""
    if not isinstance(raw_changes, dict):
        raise ProfileRefused('invalid_request')
    note = (note or '').strip()
    if len(note) > NOTE_MAX:
        raise ProfileRefused('note_too_long')
    already = pending_fields(contact)
    items = []
    for field, raw in raw_changes.items():
        if field in OFFICE_ONLY_FIELDS or field not in EDITABLE_FIELDS:
            raise ProfileRefused('field_not_editable', field=str(field)[:40])
        if field in already:
            raise ProfileRefused('field_pending', field=field)
        after = clean_value(field, raw)
        before = current_value(contact, field)
        if after == before:
            continue
        if field == 'email':
            if email_in_use(after, contact):
                raise ProfileRefused('email_in_use', field=field)
            if not email_token_ok(contact, after, email_token):
                raise ProfileRefused('email_not_verified', field=field)
        item = {'field': field, 'before': before, 'after': after,
                'status': ITEM_PENDING, 'reason': ''}
        if field == CENTRE_FIELD:
            item['before_label'] = centre_label(before)
            item['after_label'] = centre_label(after)
        items.append(item)
    photo_file = None
    if photo is not None:
        if not photos_enabled():
            raise ProfileRefused('photos_unavailable', field=PHOTO_FIELD)
        if PHOTO_FIELD in already:
            raise ProfileRefused('field_pending', field=PHOTO_FIELD)
        photo_file = clean_photo(photo)
        items.append({'field': PHOTO_FIELD, 'before': current_value(contact, PHOTO_FIELD),
                      'after': 'photo', 'status': ITEM_PENDING, 'reason': ''})
    if not items:
        raise ProfileRefused('nothing_changed')
    request = ProfileChangeRequest(contact=contact, changes=items, note=note)
    if photo_file is not None:
        request.photo.save('photo.jpg', photo_file, save=False)
    request.save()
    return request


def overall_status(items):
    S = ProfileChangeRequest.Status
    statuses = [i.get('status') for i in items]
    if ITEM_PENDING in statuses:
        return S.PENDING
    decided = [s for s in statuses if s != ITEM_WITHDRAWN]
    if not decided:
        return S.WITHDRAWN
    if all(s == ITEM_APPROVED for s in decided):
        return S.APPROVED
    if all(s == ITEM_DECLINED for s in decided):
        return S.DECLINED
    return S.PARTLY_APPROVED


def withdraw(request):
    """The member takes back what is still waiting (20.7)."""
    if request.status != ProfileChangeRequest.Status.PENDING:
        raise ProfileRefused('not_pending')
    for item in request.changes:
        if item.get('status') == ITEM_PENDING:
            item['status'] = ITEM_WITHDRAWN
    request.status = overall_status(request.changes)
    request.withdrawn_at = timezone.now()
    request.save(update_fields=['changes', 'status', 'withdrawn_at'])
    if request.photo:
        request.photo.delete(save=False)
        request.photo = ''
        request.save(update_fields=['photo'])
    return request


class ReviewError(Exception):
    pass


def _apply(contact, item, request):
    field = item['field']
    after = item['after']
    if field == PHOTO_FIELD:
        profile = profile_of(contact)
        if not request.photo:
            raise ReviewError('The photo file is missing.')
        if profile.photo:
            profile.photo.delete(save=False)
        request.photo.open('rb')
        try:
            profile.photo.save('photo.jpg', ContentFile(request.photo.read()), save=False)
        finally:
            request.photo.close()
        profile.photo_approved_at = timezone.now()
        profile.save(update_fields=['photo', 'photo_approved_at', 'updated_at'])
        return
    if field == 'email' and email_in_use(after, contact):
        raise ReviewError('Another contact already uses that email.')
    if field == CENTRE_FIELD:
        contact.centre_id = after
    elif field == 'date_of_birth':
        contact.date_of_birth = date.fromisoformat(after) if after else None
    else:
        setattr(contact, field, after)


def review(request, decisions, user):
    """Apply the office's decisions: {field: ('approve'|'decline', reason)}.

    Approved changes are written to the Contact in one transaction; if any
    cannot be written, nothing is. Notifies the member.
    """
    approved, declined = [], []
    with transaction.atomic():
        locked = ProfileChangeRequest.objects.select_for_update().get(pk=request.pk)
        if locked.status != ProfileChangeRequest.Status.PENDING:
            raise ReviewError('This request is no longer waiting.')
        contact = Contact.objects.select_for_update().get(pk=locked.contact_id)
        for item in locked.changes:
            if item.get('status') != ITEM_PENDING:
                continue
            decision = decisions.get(item['field'])
            if not decision:
                continue
            action, reason = decision
            if action == 'approve':
                _apply(contact, item, locked)
                item['status'] = ITEM_APPROVED
                approved.append(item['field'])
            elif action == 'decline':
                item['status'] = ITEM_DECLINED
                item['reason'] = (reason or '').strip()[:300]
                declined.append(item['field'])
        if not approved and not declined:
            raise ReviewError('Choose approve or decline for at least one change.')
        try:
            with transaction.atomic():
                contact.save()
        except IntegrityError:
            raise ReviewError('That name and phone number already belong to another contact.')
        locked.status = overall_status(locked.changes)
        locked.reviewed_by = user
        locked.reviewed_at = timezone.now()
        locked.save(update_fields=['changes', 'status', 'reviewed_by', 'reviewed_at'])
        if PHOTO_FIELD in approved or PHOTO_FIELD in declined:
            if locked.photo:
                locked.photo.delete(save=False)
                locked.photo = ''
                locked.save(update_fields=['photo'])
    _notify_review(locked, approved, declined)
    return locked


def _notify_review(request, approved, declined):
    from engagement import notify

    try:
        if approved:
            notify.deliver(
                request.contact, 'Profile changes approved',
                'The office approved your profile changes.',
                notify.notification_data('profile_change_approved', request_id=request.pk))
        if declined:
            notify.deliver(
                request.contact, 'A profile change was not approved',
                'Open your profile changes to see why.',
                notify.notification_data('profile_change_declined', request_id=request.pk))
    except Exception:
        logger.exception('Review notification failed for request %s', request.pk)


# --- Membership numbers (D-82, D-314) -------------------------------------------

def eligible_for_number(contact):
    return bool(contact.is_member or contact.is_student)


def issue_membership_number(contact, notify_member=True):
    """JCF-M-#####, once per person. Race-safe: the profile row is locked
    and the counter is taken with an UPDATE inside the transaction."""
    if not eligible_for_number(contact):
        return None
    issued = False
    with transaction.atomic():
        profile, _ = MemberProfile.objects.get_or_create(contact=contact)
        profile = MemberProfile.objects.select_for_update().get(pk=profile.pk)
        if profile.membership_number:
            return profile.membership_number
        MembershipNumberCounter.objects.get_or_create(name='membership')
        MembershipNumberCounter.objects.filter(name='membership').update(last=F('last') + 1)
        number = MembershipNumberCounter.objects.get(name='membership').last
        profile.membership_number = f'{MEMBERSHIP_PREFIX}{number:05d}'
        profile.membership_number_issued_at = timezone.now()
        profile.save(update_fields=['membership_number', 'membership_number_issued_at', 'updated_at'])
        issued = True
    if issued and notify_member:
        from engagement import notify

        try:
            notify.deliver(
                contact, 'Your membership card is ready',
                f'Your membership number is {profile.membership_number}.',
                notify.notification_data('membership_number_issued'))
        except Exception:
            logger.exception('Membership-number notification failed for %s', contact.pk)
    return profile.membership_number


# --- The card's QR (D-83) -------------------------------------------------------

def card_code(profile):
    """A signed code over the card key: no name, phone or email in it."""
    return signing.dumps({'k': profile.card_key}, salt=CARD_SALT)


def card_qr_payload(profile, request=None):
    url = reverse('profiles:card_verify', args=[card_code(profile)])
    return request.build_absolute_uri(url) if request is not None else url


def verify_card_code(code):
    """-> (MemberProfile, None) or (None, reason): 'invalid' | 'revoked'."""
    try:
        data = signing.loads(code or '', salt=CARD_SALT)
    except signing.BadSignature:
        return None, 'invalid'
    key = data.get('k') if isinstance(data, dict) else None
    profile = MemberProfile.objects.select_related('contact__centre').filter(card_key=key).first()
    if profile is None:
        # Signed but rotated away: an old, reissued code.
        return None, 'revoked'
    if profile.card_revoked:
        return None, 'revoked'
    return profile, None


# --- Student summary --------------------------------------------------------------

def student_summary(contact):
    if not contact.is_student:
        return None
    try:
        from mobile_api.journey import build_journey

        journey, _reason = build_journey(contact, sync=False)
    except Exception:
        logger.exception('Journey summary failed for %s', contact.pk)
        journey = None
    if journey is None or journey.current is None:
        return {'level_number': None, 'level_title': '', 'lessons_done': 0, 'lessons_total': 0}
    level = journey.current
    return {
        'level_number': level.number,
        'level_title': level.module.title,
        'lessons_done': level.lessons_done,
        'lessons_total': level.lessons_total,
    }


# --- My activity (D-85, D-319) ----------------------------------------------------

ACTIVITY_KINDS = ('registration', 'event', 'order', 'giving', 'learning',
                  'practice', 'volunteering')
HIDEABLE = {'practice': ActivityHide.Kind.PRACTICE,
            'learning': ActivityHide.Kind.LEARNING,
            'level': ActivityHide.Kind.LEVEL}
PAGE_SIZE = 40


def _at(value):
    if isinstance(value, datetime):
        return value if timezone.is_aware(value) else timezone.make_aware(value)
    if isinstance(value, date):
        return timezone.make_aware(datetime.combine(value, time(12)))
    return None


def _money(value):
    return f'{value:.2f}' if value is not None else None


def _item(source, pk, kind, when, title, route, **extra):
    return {'id': f'{source}:{pk}', 'source': source, 'kind': kind,
            'occurred_at': when.isoformat() if when else None,
            'title': title or '', 'route': route,
            'hideable': source in HIDEABLE, **extra}


def _hidden(contact):
    return {(h.kind, h.object_id)
            for h in ActivityHide.objects.filter(contact=contact)}


def _registrations(contact, before, limit):
    from programs.models import Registration

    qs = (Registration.objects.filter(contact=contact)
          .exclude(status=Registration.Status.EXPIRED).select_related('program'))
    if before:
        qs = qs.filter(created_at__lt=before)
    return [_item('registration', r.pk, 'registration', r.created_at, r.program.title,
                  f'/programs/registrations/{r.reference}', reference=r.reference,
                  status=r.status, amount=_money(r.amount), currency=r.currency,
                  starts_at=_iso(getattr(r.program, 'starts_on', None)))
            for r in qs.order_by('-created_at')[:limit]]


def _iso(value):
    return value.isoformat() if value else None


def _events(contact, before, limit):
    from activities.models import ActivityRegistration

    qs = (ActivityRegistration.objects.filter(contact=contact)
          .exclude(status=ActivityRegistration.Status.CANCELLED).select_related('activity'))
    if before:
        qs = qs.filter(created_at__lt=before)
    return [_item('event', r.pk, 'event', r.created_at, r.activity.title,
                  f'/activities/{r.activity_id}', status=r.status,
                  starts_at=_iso(r.activity.starts_at))
            for r in qs.order_by('-created_at')[:limit]]


def _orders(contact, before, limit):
    from shop.models import Order

    qs = Order.objects.filter(contact=contact).exclude(
        status__in=[Order.Status.PENDING_PAYMENT, Order.Status.EXPIRED])
    if before:
        qs = qs.filter(created_at__lt=before)
    return [_item('order', o.pk, 'order', o.created_at, '', f'/shop/orders/{o.reference}',
                  reference=o.reference, status=o.status, amount=_money(o.total),
                  currency=o.currency)
            for o in qs.order_by('-created_at')[:limit]]


def _giving(contact, before, limit):
    from causes.models import Donation

    qs = Donation.objects.filter(contact=contact, status=Donation.Status.COMPLETED).select_related('cause')
    if before:
        qs = qs.filter(donated_at__lt=before)
    return [_item('giving', d.pk, 'giving', d.donated_at, d.cause.title if d.cause_id else '',
                  f'/give/mine/gifts/{d.pk}', amount=_money(d.amount), currency=d.currency,
                  reference=d.receipt_number or '')
            for d in qs.order_by('-donated_at')[:limit]]


def _practice(contact, before, limit, hidden):
    from practices.models import PracticeLog

    qs = PracticeLog.objects.filter(contact=contact).select_related('practice')
    if before:
        qs = qs.filter(date__lte=timezone.localtime(before).date())
    rows = []
    for log in qs.order_by('-date', '-created_at')[:limit * 2]:
        if ('practice', log.pk) in hidden:
            continue
        when = log.started_at or _at(log.date)
        if before and when >= before:
            continue
        practice = log.practice
        rows.append(_item(
            'practice', log.pk, 'practice', when, practice.title if practice else '',
            f'/practice/{practice.slug}' if practice and practice.slug else '/practice/history',
            minutes=log.minutes, practice_kind=log.kind))
        if len(rows) >= limit:
            break
    return rows


def _learning(contact, before, limit, hidden):
    from studies.models import LevelCompletion
    from teachings.models import TeachingProgress

    rows = []
    qs = TeachingProgress.objects.filter(contact=contact, completed=True).select_related('teaching')
    if before:
        qs = qs.filter(last_viewed_at__lt=before)
    for p in qs.order_by('-last_viewed_at')[:limit * 2]:
        if ('learning', p.pk) in hidden:
            continue
        rows.append(_item('learning', p.pk, 'learning', p.last_viewed_at, p.teaching.topic,
                          f'/lessons/{p.teaching.slug}', learning_kind='lesson'))
    lq = LevelCompletion.objects.filter(contact=contact).select_related('module')
    if before:
        lq = lq.filter(completed_at__lt=before)
    for c in lq.order_by('-completed_at')[:limit]:
        if ('level', c.pk) in hidden:
            continue
        rows.append(_item('level', c.pk, 'learning', c.completed_at, c.module.title,
                          f'/practice/journey/levels/{c.module_id}', learning_kind='level',
                          lessons_done=c.lessons_done))
    return rows


def _volunteering(contact, before, limit):
    from website.models import ServiceHours

    qs = ServiceHours.objects.filter(contact=contact, status=ServiceHours.Status.CONFIRMED)
    if before:
        qs = qs.filter(date__lte=timezone.localtime(before).date())
    rows = []
    for h in qs.order_by('-date')[:limit]:
        when = _at(h.date)
        if before and when >= before:
            continue
        rows.append(_item('volunteering', h.pk, 'volunteering', when, h.title,
                          '/volunteer/hours', hours=f'{h.hours:.1f}'))
    return rows


def activity_feed(contact, kind=None, before=None, limit=PAGE_SIZE):
    """Newest first. -> (items, next_before or None)."""
    hidden = _hidden(contact)
    sources = {
        'registration': lambda: _registrations(contact, before, limit),
        'event': lambda: _events(contact, before, limit),
        'order': lambda: _orders(contact, before, limit),
        'giving': lambda: _giving(contact, before, limit),
        'learning': lambda: _learning(contact, before, limit, hidden),
        'practice': lambda: _practice(contact, before, limit, hidden),
        'volunteering': lambda: _volunteering(contact, before, limit),
    }
    wanted = [kind] if kind in sources else list(sources)
    items = []
    for name in wanted:
        try:
            items.extend(sources[name]())
        except Exception:  # one broken source must not empty the page
            logger.exception('Activity source %s failed for %s', name, contact.pk)
    items = [i for i in items if i['occurred_at']]
    items.sort(key=lambda i: i['occurred_at'], reverse=True)
    page = items[:limit]
    more = len(items) > limit
    return page, (page[-1]['occurred_at'] if more and page else None)


def activity_detail(contact, source, pk):
    """One entry with what its detail screen shows (20.13), or None."""
    hidden = _hidden(contact)
    if source in HIDEABLE and (source, pk) in hidden:
        return None
    finders = {
        'registration': lambda: _registrations(contact, None, 500),
        'event': lambda: _events(contact, None, 500),
        'order': lambda: _orders(contact, None, 500),
        'giving': lambda: _giving(contact, None, 500),
        'volunteering': lambda: _volunteering(contact, None, 500),
    }
    item = None
    if source == 'practice':
        from practices.models import PracticeLog

        log = PracticeLog.objects.filter(contact=contact, pk=pk).select_related('practice').first()
        if log is None:
            return None
        practice = log.practice
        item = _item('practice', log.pk, 'practice', log.started_at or _at(log.date),
                     practice.title if practice else '',
                     f'/practice/{practice.slug}' if practice and practice.slug else '/practice/history',
                     minutes=log.minutes, practice_kind=log.kind)
        # The member's own note and mood: shown only to them (D-163).
        item['note'] = log.note
        item['mood'] = log.mood
        days = set(PracticeLog.objects.filter(contact=contact).values_list('date', flat=True))
        today = timezone.localdate()
        week_start = today - timedelta(days=today.weekday())
        from mobile_api.streaks import current_streak

        item['week_sessions'] = PracticeLog.objects.filter(
            contact=contact, date__gte=week_start, date__lte=today).count()
        item['streak_days'] = current_streak(days, today)
        item['level_title'] = (practice.level.title if practice and practice.level_id
                               and hasattr(practice.level, 'title') else '')
        return item
    if source in ('learning', 'level'):
        for row in _learning(contact, None, 500, hidden):
            if row['id'] == f'{source}:{pk}':
                return row
        return None
    if source in finders:
        for row in finders[source]():
            if row['id'] == f'{source}:{pk}':
                return row
    return item


def hide_activity(contact, source, pk):
    if source not in HIDEABLE:
        raise ProfileRefused('not_hideable')
    if ActivityHide.objects.filter(contact=contact, kind=HIDEABLE[source], object_id=pk).exists():
        return
    if activity_detail(contact, source, pk) is None:
        raise ProfileRefused('not_found')
    ActivityHide.objects.get_or_create(contact=contact, kind=HIDEABLE[source], object_id=pk)


def unhide_activity(contact, source, pk):
    if source not in HIDEABLE:
        raise ProfileRefused('not_hideable')
    ActivityHide.objects.filter(contact=contact, kind=HIDEABLE[source], object_id=pk).delete()
