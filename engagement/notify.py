"""
The notification data contract (design 13.3/13.4, D-271).

Every in-app notification and push carries a typed `data` payload:

    {'type': '<one of TYPES>', <the ids that type needs>, 'route': '<path>'}

`route` is built here from the ids, never typed by hand at a call site, so
the server and the app agree on where a tap goes. The app does NOT trust
`route`: it rebuilds the destination from `type` and the ids and checks it
against its own allowlist (lib/features/engagement/notification_routes.dart).
A type with no screen of its own (`message`) has no route and opens the
inbox's detail screen (13.4). Sections 15–17 added `group` → the group page,
`volunteer_shift`, `volunteer_hours` and `testimony` (D-288). Section 18
added `donation_receipt`, `monthly_gift_charged` and `monthly_gift_failed`
(D-298), always sent as receipts (D-42). Section 19 (the shop) added
`order_paid`, `order_ready_for_pickup`, `order_out_for_delivery`,
`order_delivered` and `order_refund` → the order (D-307), topic `shop`,
always sent: they are receipts and changes to an order (D-42).
Section 20 added the profile types (D-320). Section 21–22 (support &
privacy, D-325–D-327) added `data_export_ready` and
`account_deletion_update` → the privacy screen, always sent (the answer to
a data-rights request), and `problem_report_reply` → my reports.

Each type also has a preference topic (13.7, D-86). Preferences decide
whether a push is sent; the inbox entry is always kept. Types in
ALWAYS_SENT ignore preferences (D-42: receipts and changes to bookings).
"""
import logging

from .models import DeviceToken, Notification

logger = logging.getLogger(__name__)

# Preference topics (13.7).
TOPIC_ANNOUNCEMENTS = 'announcements'
TOPIC_REPLIES = 'replies'
TOPIC_REMINDERS = 'reminders'
TOPIC_INSPIRATION = 'daily_inspiration'
TOPIC_GIVING = 'giving'
# Shop orders: always sent (no switch of its own), so not in TOPICS.
TOPIC_SHOP = 'shop'
TOPICS = (TOPIC_ANNOUNCEMENTS, TOPIC_REPLIES, TOPIC_REMINDERS,
          TOPIC_INSPIRATION, TOPIC_GIVING)

# type -> (required id keys, route template or None, topic)
TYPES = {
    'announcement': (('id',), '/announcements/{id}', TOPIC_ANNOUNCEMENTS),
    'centre_update': (('centre_id',), '/centres/{centre_id}', TOPIC_ANNOUNCEMENTS),
    'level_open': (('module_id',), '/practice/journey/levels/{module_id}', TOPIC_REMINDERS),
    'certificate_issued': (('code',), '/practice/certificates/{code}', TOPIC_REMINDERS),
    'program_registration_confirmed': (
        ('reference',), '/programs/registrations/{reference}', TOPIC_REMINDERS),
    'program_payment': (
        ('reference',), '/programs/registrations/{reference}/receipt', TOPIC_REMINDERS),
    'program_waitlist': (('program_slug',), '/programs/{program_slug}', TOPIC_REMINDERS),
    'consultation': (('id',), '/consultations/{id}', TOPIC_REPLIES),
    'guidance': (('id',), '/guidance/{id}', TOPIC_REPLIES),
    'session_question': (('id',), '/sessions/questions/{id}', TOPIC_REPLIES),
    'group': (('group_id',), '/groups/{group_id}', TOPIC_REPLIES),
    # A shift sign-up confirmed, declined, changed or cancelled (16.5–16.7).
    'volunteer_shift': (('signup_id',), '/volunteer/shifts/{signup_id}', TOPIC_REMINDERS),
    # Logged hours confirmed or not (16.9).
    'volunteer_hours': ((), '/volunteer/hours', TOPIC_REPLIES),
    # A testimony's edit suggested, published or declined (17.6, 17.7).
    'testimony': (('id',), '/testimonies/mine/{id}', TOPIC_REPLIES),
    # Giving (section 18, D-298): a gift's receipt, a monthly gift taken,
    # a monthly gift that could not be taken.
    'donation_receipt': (('donation_id',), '/give/mine/gifts/{donation_id}/receipt', TOPIC_GIVING),
    'monthly_gift_charged': (('donation_id',), '/give/mine/gifts/{donation_id}', TOPIC_GIVING),
    'monthly_gift_failed': ((), '/give/monthly/manage', TOPIC_GIVING),
    # The shop (section 19, D-307): an order paid, ready at the desk, out
    # with the rider, delivered or collected, refunded.
    'order_paid': (('reference',), '/shop/orders/{reference}', TOPIC_SHOP),
    'order_ready_for_pickup': (('reference',), '/shop/orders/{reference}', TOPIC_SHOP),
    'order_out_for_delivery': (('reference',), '/shop/orders/{reference}/track', TOPIC_SHOP),
    'order_delivered': (('reference',), '/shop/orders/{reference}', TOPIC_SHOP),
    'order_refund': (('reference',), '/shop/orders/{reference}', TOPIC_SHOP),
    # Profile & membership (section 20, D-320).
    'profile_change_approved': (('request_id',), '/profile/changes', TOPIC_REPLIES),
    'profile_change_declined': (('request_id',), '/profile/changes', TOPIC_REPLIES),
    'membership_number_issued': ((), '/profile/card', TOPIC_REPLIES),
    # Support & privacy (sections 21–22, D-325–D-327).
    'data_export_ready': ((), '/settings/privacy', TOPIC_REPLIES),
    'account_deletion_update': ((), '/settings/privacy', TOPIC_REPLIES),
    'problem_report_reply': (('report_id',), '/settings/help/reports', TOPIC_REPLIES),
    'message': ((), None, TOPIC_ANNOUNCEMENTS),
}

# D-42: receipts and changes to bookings are always pushed.
ALWAYS_SENT = frozenset({
    'program_registration_confirmed', 'program_payment', 'program_waitlist',
    'consultation', 'certificate_issued', 'volunteer_shift',
    'donation_receipt', 'monthly_gift_charged', 'monthly_gift_failed',
    'order_paid', 'order_ready_for_pickup', 'order_out_for_delivery',
    'order_delivered', 'order_refund',
    'data_export_ready', 'account_deletion_update',
})


def notification_data(type_, **ids):
    """The `data` payload for a notification of [type_] about [ids].

    Raises ValueError for an unknown type or a missing id, so a creator
    that drifts from the contract fails in its tests, not on a phone.
    Extra keys (e.g. a consultation's `event`) are kept as given.
    """
    if type_ not in TYPES:
        raise ValueError(f'Unknown notification type: {type_}')
    required, template, _topic = TYPES[type_]
    missing = [key for key in required if ids.get(key) in (None, '')]
    if missing:
        raise ValueError(f'{type_} needs {", ".join(missing)}')
    data = {'type': type_, **ids}
    if template is not None:
        data['route'] = template.format(**ids)
    return data


def topic_for(type_):
    entry = TYPES.get(type_)
    return entry[2] if entry else TOPIC_ANNOUNCEMENTS


def push_allowed(contact, type_):
    """Whether [contact] wants a push for a notification of [type_]."""
    if type_ in ALWAYS_SENT:
        return True
    from .models import NotificationPreference

    prefs = NotificationPreference.objects.filter(contact=contact).first()
    if prefs is None:
        return NotificationPreference.default_for(topic_for(type_))
    return prefs.allows(topic_for(type_))


def push_payload(data):
    """FCM data values must be strings."""
    return {key: str(value) for key, value in data.items()}


def deliver(contact, title, body, data):
    """Create the inbox entry and push it (best effort, honouring
    preferences). Returns the Notification."""
    from .push import send_push

    notification = Notification.objects.create(
        contact=contact, title=title, body=body, data=data)
    try:
        if push_allowed(contact, data.get('type', '')):
            tokens = DeviceToken.objects.filter(
                contact=contact, is_active=True).values_list('token', flat=True)
            send_push(list(tokens), title, body, data=push_payload(data))
    except Exception:  # push is best effort; the inbox entry stays
        logger.exception('Push failed for notification %s', notification.pk)
    return notification


def deliver_many(contacts, title, body, data):
    """The inbox entry for each contact, and one push to their devices."""
    from .push import send_push

    contacts = list(contacts)
    Notification.objects.bulk_create([
        Notification(contact=c, title=title, body=body, data=data)
        for c in contacts
    ])
    wanting = [c for c in contacts if push_allowed(c, data.get('type', ''))]
    tokens = DeviceToken.objects.filter(
        is_active=True, contact__in=wanting).values_list('token', flat=True)
    return send_push(list(tokens), title, body, data=push_payload(data))
