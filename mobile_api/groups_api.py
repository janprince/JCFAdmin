"""Mobile groups API (design 15): find a group, ask to join, belong, leave.

    GET    groups/                    active groups, each with the caller's status
    GET    groups/mine/               {results: approved groups, requests: pending + declined}
    GET    groups/<pk>/               detail; members also get the next meeting,
                                      the leader's latest note and the chat link
    POST   groups/<pk>/join/          {message} — ask to join (approval-gated)
    DELETE groups/<pk>/join/          withdraw a request that is still waiting
    POST   groups/<pk>/leave/         leave (15.12); the row goes, so they may ask again
    POST   groups/<pk>/watch/         "Tell me when a place opens" (15.10, D-54)
    DELETE groups/<pk>/watch/
    GET    groups/<pk>/members/       approved members: first name and centre only (D-52)

Who may use it (D-49): signed-in members and students (tiers.is_signed_in,
IsAccountHolder). Guests see nothing. Joining is always a request a leader
approves; only APPROVED rows are membership.
"""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext as _
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from groups import services
from groups.models import Group, GroupMembership, GroupWatch

from .authentication import IsAccountHolder, MobileTokenAuthentication

MESSAGE_MAX_LENGTH = 255


def _iso(dt):
    return dt.isoformat() if dt else None


def _image(field):
    try:
        return field.url if field else ''
    except ValueError:
        return ''


def _zone(group):
    name = group.centre.timezone_name if group.centre_id else 'Africa/Accra'
    try:
        return ZoneInfo(name or 'Africa/Accra')
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo('UTC')


def next_meeting(group, now=None):
    """The next weekly meeting as an aware datetime, or None without a
    weekday and start time. Computed in the group's (centre's) zone."""
    if not group.meeting_weekday or not group.meeting_start:
        return None
    zone = _zone(group)
    local_now = (now or timezone.now()).astimezone(zone)
    days = (group.meeting_weekday - local_now.isoweekday()) % 7
    day = local_now.date() + timedelta(days=days)
    start = datetime.combine(day, group.meeting_start, tzinfo=zone)
    if start <= local_now:
        start += timedelta(days=7)
    return start


def _meeting_end(group, start):
    if start is None or not group.meeting_end:
        return None
    end = datetime.combine(start.date(), group.meeting_end, tzinfo=start.tzinfo)
    return end if end > start else None


def _request_json(m):
    if m is None:
        return None
    return {
        'status': m.status,
        'message': m.message,
        'requested_at': _iso(m.requested_at),
        'decided_at': _iso(m.decided_at),
        # D-51: the leader's optional message, only on a declined request.
        'decision_note': m.decision_note if m.status == GroupMembership.Status.DECLINED else '',
    }


def group_json(g, membership=None, watching=False, now=None):
    start = next_meeting(g, now)
    return {
        'id': g.id,
        'name': g.name,
        'description': g.description,
        'kind': g.kind,
        'image': _image(g.image),
        'centre': {'id': g.centre_id, 'name': g.centre.name} if g.centre_id else None,
        'is_online': g.is_online,
        'location': g.location,
        'meeting_weekday': g.meeting_weekday,
        'meeting_start': g.meeting_start.strftime('%H:%M') if g.meeting_start else None,
        'meeting_end': g.meeting_end.strftime('%H:%M') if g.meeting_end else None,
        'meeting_note': g.meeting_note,
        'next_meeting': _iso(start),
        'next_meeting_end': _iso(_meeting_end(g, start)),
        'leader_name': g.leader_name,
        'capacity': g.capacity,
        'member_count': g.member_count,
        'places_left': g.places_left,
        'is_full': g.is_full,
        'my_status': membership.status if membership else None,
        'my_request': _request_json(membership),
        'watching': watching,
    }


def _mine(contact):
    return {m.group_id: m for m in GroupMembership.objects.filter(contact=contact)}


def _watching(contact):
    return set(GroupWatch.objects.filter(contact=contact).values_list('group_id', flat=True))


def _active():
    return Group.objects.filter(is_active=True).select_related('centre')


class _Base(APIView):
    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsAccountHolder]

    def group(self, pk):
        return _active().filter(pk=pk).first()

    def not_found(self):
        return Response({'code': 'not_found', 'detail': _('Group not found.')},
                        status=status.HTTP_404_NOT_FOUND)

    def refuse(self, code, detail):
        return Response({'code': code, 'detail': detail}, status=status.HTTP_400_BAD_REQUEST)


class GroupListView(_Base):
    """Active groups, each with the caller's own status (15.1, 15.2)."""

    def get(self, request):
        mine = _mine(request.member)
        watching = _watching(request.member)
        rows = _active()
        kind = request.query_params.get('kind')
        if kind in Group.Kind.values:
            rows = rows.filter(kind=kind)
        q = (request.query_params.get('q') or '').strip()
        if q:
            rows = rows.filter(name__icontains=q)
        now = timezone.now()
        return Response({'results': [
            group_json(g, mine.get(g.id), g.id in watching, now) for g in rows
        ]})


class MyGroupsView(_Base):
    """Groups I belong to, kept apart from requests I'm waiting on (15.8)."""

    def get(self, request):
        mine = _mine(request.member)
        now = timezone.now()
        groups = {g.id: g for g in _active().filter(id__in=mine.keys())}
        approved, requests = [], []
        for group_id, m in mine.items():
            g = groups.get(group_id)
            if g is None:
                continue
            row = group_json(g, m, False, now)
            if m.status == GroupMembership.Status.APPROVED:
                approved.append(row)
            else:
                requests.append(row)
        approved.sort(key=lambda r: r['name'])
        requests.sort(key=lambda r: r['my_request']['requested_at'] or '', reverse=True)
        return Response({'results': approved, 'requests': requests})


class GroupDetailView(_Base):
    def get(self, request, pk):
        g = self.group(pk)
        if g is None:
            return self.not_found()
        m = GroupMembership.objects.filter(group=g, contact=request.member).first()
        watching = GroupWatch.objects.filter(group=g, contact=request.member).exists()
        data = group_json(g, m, watching)
        member = m is not None and m.status == GroupMembership.Status.APPROVED
        note = g.notes.first() if member else None
        data.update({
            'member_since': _iso(m.decided_at) if member else None,
            # D-48 / D-53: the chat link and leader notes are for members only.
            'whatsapp_link': g.whatsapp_link if member else '',
            'latest_note': {
                'body': note.body,
                'author_name': note.author_name,
                'created_at': _iso(note.created_at),
            } if note else None,
            'similar': [] if member else self._similar(g, request.member),
        })
        return Response(data)

    def _similar(self, g, contact):
        mine = _mine(contact)
        rows = []
        for other in _active().filter(kind=g.kind).exclude(pk=g.pk)[:12]:
            if other.is_full or other.id in mine:
                continue
            rows.append(group_json(other))
            if len(rows) == 3:
                break
        return rows


class JoinRequestView(_Base):
    """POST: ask to join (15.4). DELETE: withdraw while it is waiting (15.7)."""

    def post(self, request, pk):
        with transaction.atomic():
            group = Group.objects.select_for_update().filter(pk=pk, is_active=True).first()
            if group is None:
                return self.not_found()
            message = str(request.data.get('message', '') or '').strip()[:MESSAGE_MAX_LENGTH]
            membership = GroupMembership.objects.filter(group=group, contact=request.member).first()
            if membership and membership.status == GroupMembership.Status.APPROVED:
                return self.refuse('already_member', _('You are already a member of this group.'))
            if membership and membership.status == GroupMembership.Status.PENDING:
                return self.refuse('already_requested', _('Your request is already awaiting approval.'))
            if group.is_full:
                return self.refuse('full', _('This group is full.'))
            if membership is None:
                membership = GroupMembership.objects.create(
                    group=group, contact=request.member, message=message)
            else:
                # Declined earlier: a fresh request (15.11 "Ask again").
                membership.status = GroupMembership.Status.PENDING
                membership.message = message
                membership.requested_at = timezone.now()
                membership.decided_at = None
                membership.decided_by = None
                membership.decision_note = ''
                membership.save()
            GroupWatch.objects.filter(group=group, contact=request.member).delete()
        data = group_json(group, membership)
        data.update({'status': membership.status, 'group_id': group.id})
        return Response(data, status=status.HTTP_201_CREATED)

    def delete(self, request, pk):
        g = self.group(pk)
        if g is None:
            return self.not_found()
        m = GroupMembership.objects.filter(
            group=g, contact=request.member, status=GroupMembership.Status.PENDING).first()
        if m is None:
            return self.refuse('not_waiting', _('There is no waiting request to withdraw.'))
        m.delete()
        return Response(group_json(g))


class LeaveGroupView(_Base):
    def post(self, request, pk):
        g = self.group(pk)
        if g is None:
            return self.not_found()
        m = GroupMembership.objects.filter(
            group=g, contact=request.member, status=GroupMembership.Status.APPROVED).first()
        if m is None:
            return self.refuse('not_member', _('You are not a member of this group.'))
        services.leave_group(m)
        g.refresh_from_db()
        return Response(group_json(g))


class WatchGroupView(_Base):
    def post(self, request, pk):
        g = self.group(pk)
        if g is None:
            return self.not_found()
        GroupWatch.objects.get_or_create(group=g, contact=request.member)
        m = GroupMembership.objects.filter(group=g, contact=request.member).first()
        return Response(group_json(g, m, True))

    def delete(self, request, pk):
        g = self.group(pk)
        if g is None:
            return self.not_found()
        GroupWatch.objects.filter(group=g, contact=request.member).delete()
        m = GroupMembership.objects.filter(group=g, contact=request.member).first()
        return Response(group_json(g, m, False))


def first_name(full_name):
    parts = (full_name or '').split()
    return parts[0] if parts else ''


class GroupMembersView(_Base):
    """Fellow members, for members only: first names and centres (D-52)."""

    def get(self, request, pk):
        g = self.group(pk)
        if g is None:
            return self.not_found()
        if not GroupMembership.objects.filter(
                group=g, contact=request.member,
                status=GroupMembership.Status.APPROVED).exists():
            return self.not_found()
        rows = list(GroupMembership.objects
                    .filter(group=g, status=GroupMembership.Status.APPROVED)
                    .select_related('contact__centre')
                    .order_by('contact__full_name'))
        # D-329: a member may hide their name from fellow members. One
        # lookup for the whole list; no profile means the default (shown).
        from profiles.models import MemberProfile

        hidden = set(MemberProfile.objects.filter(
            contact_id__in=[m.contact_id for m in rows], show_name_in_groups=False,
        ).values_list('contact_id', flat=True))
        return Response({'results': [
            {
                'first_name': '' if m.contact_id in hidden else first_name(m.contact.full_name),
                'hidden': m.contact_id in hidden,
                'centre': m.contact.centre.name if m.contact.centre_id else '',
                'is_you': m.contact_id == request.member.id,
            }
            for m in rows
        ]})
