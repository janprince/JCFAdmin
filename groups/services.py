"""Decision logic for groups (design 15), shared by the dashboard, the
mobile API and tests.

Who decides (D-50): a group's named leaders, or staff holding the
`groups.change_groupmembership` permission (superusers included). A group
with no leaders is decided by those staff only.
"""
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from engagement.notify import deliver, deliver_many, notification_data

from .models import GroupMembership, GroupNote, GroupWatch


def can_decide(user, group):
    if user is None or not user.is_authenticated:
        return False
    if user.is_superuser or user.has_perm('groups.change_groupmembership'):
        return True
    return group.leaders.filter(pk=user.pk).exists()


def _check(user, group):
    if not can_decide(user, group):
        raise PermissionDenied('Only this group’s leaders can decide its requests.')


@transaction.atomic
def approve_request(membership, staff_user, *, check_permission=False):
    if check_permission:
        _check(staff_user, membership.group)
    if membership.status == GroupMembership.Status.APPROVED:
        return membership
    group = membership.group
    if group.is_full:
        raise ValidationError(f'"{group.name}" is full ({group.capacity} members).')

    membership.status = GroupMembership.Status.APPROVED
    membership.decided_at = timezone.now()
    membership.decided_by = staff_user
    membership.decision_note = ''
    membership.save(update_fields=['status', 'decided_at', 'decided_by', 'decision_note'])
    GroupWatch.objects.filter(group=group, contact=membership.contact).delete()

    deliver(
        membership.contact,
        'Group request approved',
        f'You are now a member of "{group.name}".',
        notification_data('group', group_id=group.id),
    )
    return membership


@transaction.atomic
def decline_request(membership, staff_user, note='', *, check_permission=False):
    if check_permission:
        _check(staff_user, membership.group)
    if membership.status == GroupMembership.Status.DECLINED:
        return membership
    membership.status = GroupMembership.Status.DECLINED
    membership.decided_at = timezone.now()
    membership.decided_by = staff_user
    membership.decision_note = (note or '').strip()[:500]
    membership.save(update_fields=['status', 'decided_at', 'decided_by', 'decision_note'])

    deliver(
        membership.contact,
        'Group request declined',
        f'Your request to join "{membership.group.name}" was not accepted this time.',
        notification_data('group', group_id=membership.group_id),
    )
    return membership


def notify_place_open(group):
    """Tell everyone following a full group that a place opened (D-54).
    Each person is told once: their follow ends with the notice."""
    if group.is_full or not group.is_active:
        return 0
    watches = list(GroupWatch.objects.filter(group=group).select_related('contact'))
    if not watches:
        return 0
    deliver_many(
        [w.contact for w in watches],
        'A place opened',
        f'"{group.name}" has a place. Ask to join if you still would like to.',
        notification_data('group', group_id=group.id),
    )
    GroupWatch.objects.filter(pk__in=[w.pk for w in watches]).delete()
    return len(watches)


@transaction.atomic
def leave_group(membership):
    """The member leaves (15.12): the row goes, so they may ask again."""
    group = membership.group
    membership.delete()
    notify_place_open(group)


def remove_member(membership):
    leave_group(membership)


@transaction.atomic
def post_note(group, body, staff_user, author_name=''):
    """A leader's note to members (15.9). Members are told in the inbox."""
    note = GroupNote.objects.create(
        group=group, body=body.strip()[:1000], created_by=staff_user,
        author_name=(author_name or group.leader_name or '').strip()[:120],
    )
    members = [m.contact for m in group.memberships.filter(
        status=GroupMembership.Status.APPROVED).select_related('contact')]
    if members:
        deliver_many(
            members,
            group.name,
            'A new note from the leader.',
            notification_data('group', group_id=group.id),
        )
    return note
