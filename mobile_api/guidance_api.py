"""Guidance requests (design 12) for the signed-in member.

    GET  guidance/options/                 kinds, categories, limits, reply time
    GET  guidance/?status=open|answered|closed
    POST guidance/                         {kind, category_id, title, body, follow_up_of}
    GET  guidance/<id>/
    POST guidance/<id>/read/               the team's replies are read
    POST guidance/<id>/messages/           {body} — add to an open request
    POST guidance/<id>/withdraw/           until answered
    POST guidance/<id>/close/              {helpful} — "Thank you, close"
    POST guidance/<id>/helpful/            {helpful}

Only the member's own requests exist for them: anyone else's answers 404.
Bodies are never logged. Attachments are not taken yet (D-267).
"""
from django.db.models import Count, Max, Q
from rest_framework.response import Response
from rest_framework.views import APIView

from guidance import services
from guidance.models import (BODY_MAX_LENGTH, TITLE_MAX_LENGTH,
                             GuidanceCategory, GuidanceMessage,
                             GuidanceRequest)

from .authentication import IsSignedIn, MobileTokenAuthentication

FILTERS = {
    'open': Q(status__in=GuidanceRequest.OPEN),
    'answered': Q(status=GuidanceRequest.Status.ANSWERED),
    'closed': Q(status__in=[GuidanceRequest.Status.CLOSED, GuidanceRequest.Status.WITHDRAWN]),
}


def _iso(dt):
    return dt.isoformat() if dt else None


def _teaching(teaching):
    if teaching is None or teaching.status != teaching.Status.PUBLISHED:
        return None
    seconds = teaching.duration_seconds
    return {'slug': teaching.slug, 'title': teaching.topic,
            'duration_minutes': round(seconds / 60) if seconds else None}


def _ref(r):
    return {'id': r.id, 'reference': r.reference, 'title': r.title, 'status': r.status}


def row_json(r):
    return {
        'id': r.id,
        'reference': r.reference,
        'kind': r.kind,
        'category': r.category.name if r.category_id else '',
        'title': r.title,
        'status': r.status,
        'created_at': _iso(r.created_at),
        'updated_at': _iso(r.updated_at),
        'answered_at': _iso(r.answered_at),
        'unread_replies': getattr(r, 'unread_replies', 0),
        'last_reply_at': _iso(getattr(r, 'last_reply_at', None)),
    }


def detail_json(r):
    messages = list(r.messages.select_related('suggested_teaching'))
    return {
        **row_json(r),
        'category_id': r.category_id,
        'with_master_at': _iso(r.with_master_at),
        'closed_at': _iso(r.closed_at),
        'closed_by': r.closed_by,
        'helpful': r.helpful,
        'unread_replies': sum(1 for m in messages
                              if m.author == GuidanceMessage.Author.STAFF and m.read_at is None),
        'follow_up_of': _ref(r.follow_up_of) if r.follow_up_of_id else None,
        'follow_ups': [_ref(f) for f in r.follow_ups.order_by('created_at')],
        'messages': [
            {
                'id': m.id,
                # Replies are signed as the master's (D-35); staff names
                # never reach the app.
                'author': 'member' if m.author == GuidanceMessage.Author.MEMBER else 'master',
                'body': m.body,
                'created_at': _iso(m.created_at),
                'read': m.read_at is not None,
                'suggested_teaching': _teaching(m.suggested_teaching),
            }
            for m in messages
        ],
        'can_add': r.is_open,
        'can_withdraw': r.is_open,
        'can_close': r.status == GuidanceRequest.Status.ANSWERED,
        'can_follow_up': r.status in (GuidanceRequest.Status.ANSWERED,
                                      GuidanceRequest.Status.CLOSED),
        'reply_days': services.reply_days(),
    }


def _error(err):
    return Response({'code': err.code, 'detail': err.message}, status=err.status)


class _Base(APIView):
    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsSignedIn]

    def own(self, request, pk):
        return (GuidanceRequest.objects.filter(pk=pk, contact=request.member)
                .select_related('category', 'follow_up_of').first())

    def detail(self, request, pk, status=200):
        return Response(detail_json(self.own(request, pk)), status=status)


class GuidanceOptionsView(_Base):
    def get(self, request):
        return Response({
            'kinds': list(GuidanceRequest.Kind.values),
            'categories': [
                {'id': c.id, 'name': c.name, 'description': c.description}
                for c in services.active_categories()
            ],
            'title_max_length': TITLE_MAX_LENGTH,
            'body_max_length': BODY_MAX_LENGTH,
            'reply_days': services.reply_days(),
            'attachments': {'enabled': False},
        })


class GuidanceListView(_Base):
    def get(self, request):
        rows = (GuidanceRequest.objects.filter(contact=request.member)
                .select_related('category')
                .annotate(
                    unread_replies=Count('messages', filter=Q(
                        messages__author=GuidanceMessage.Author.STAFF,
                        messages__read_at__isnull=True)),
                    last_reply_at=Max('messages__created_at', filter=Q(
                        messages__author=GuidanceMessage.Author.STAFF))))
        status = request.query_params.get('status', '')
        if status in FILTERS:
            rows = rows.filter(FILTERS[status])
        counts = {
            key: GuidanceRequest.objects.filter(contact=request.member).filter(q).count()
            for key, q in FILTERS.items()
        }
        return Response({'counts': counts,
                         'results': [row_json(r) for r in rows.order_by('-updated_at')[:100]]})

    def post(self, request):
        data = request.data
        category = None
        if data.get('category_id'):
            category = GuidanceCategory.objects.filter(pk=data.get('category_id')).first()
        follow_up = None
        if data.get('follow_up_of'):
            follow_up = GuidanceRequest.objects.filter(
                pk=data.get('follow_up_of'), contact=request.member).first()
        try:
            created = services.create_request(
                request.member, kind=str(data.get('kind', '')),
                title=str(data.get('title', '') or ''), body=str(data.get('body', '') or ''),
                category=category, follow_up_of=follow_up)
        except services.GuidanceError as err:
            return _error(err)
        return self.detail(request, created.pk, status=201)


class GuidanceDetailView(_Base):
    def get(self, request, pk):
        if self.own(request, pk) is None:
            return Response({'detail': 'Not found.'}, status=404)
        return self.detail(request, pk)


class GuidanceReadView(_Base):
    def post(self, request, pk):
        r = self.own(request, pk)
        if r is None:
            return Response({'detail': 'Not found.'}, status=404)
        return Response({'marked': services.mark_read_by_member(r)})


class GuidanceMessageView(_Base):
    def post(self, request, pk):
        r = self.own(request, pk)
        if r is None:
            return Response({'detail': 'Not found.'}, status=404)
        try:
            services.add_member_message(r, str(request.data.get('body', '') or ''))
        except services.GuidanceError as err:
            return _error(err)
        return self.detail(request, pk, status=201)


class GuidanceWithdrawView(_Base):
    def post(self, request, pk):
        r = self.own(request, pk)
        if r is None:
            return Response({'detail': 'Not found.'}, status=404)
        try:
            services.withdraw(r)
        except services.GuidanceError as err:
            return _error(err)
        return self.detail(request, pk)


def _helpful(value):
    return value if isinstance(value, bool) else None


class GuidanceCloseView(_Base):
    def post(self, request, pk):
        r = self.own(request, pk)
        if r is None:
            return Response({'detail': 'Not found.'}, status=404)
        try:
            services.close_by_member(r, helpful=_helpful(request.data.get('helpful')))
        except services.GuidanceError as err:
            return _error(err)
        return self.detail(request, pk)


class GuidanceHelpfulView(_Base):
    def post(self, request, pk):
        r = self.own(request, pk)
        if r is None:
            return Response({'detail': 'Not found.'}, status=404)
        helpful = _helpful(request.data.get('helpful'))
        if helpful is None:
            return Response({'detail': 'helpful must be true or false.'}, status=400)
        try:
            services.set_helpful(r, helpful)
        except services.GuidanceError as err:
            return _error(err)
        return self.detail(request, pk)
