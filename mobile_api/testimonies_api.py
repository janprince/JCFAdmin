"""Testimonies (design 17).

    GET  testimonies/?theme=peace              published testimonies — guests too
    GET  testimonies/<id>/                     one published testimony — guests too
    POST testimonies/                          {title, body, theme, name_display,
                                                website_consent, consent: true}
    GET  testimonies/mine/                     my testimonies, every status
    GET  testimonies/mine/<id>/
    POST testimonies/mine/<id>/approve-edit/   accept the editor's version (D-63)
    POST testimonies/mine/<id>/keep-original/
    POST testimonies/mine/<id>/withdraw/       at any time, also after publishing

The public feed shows member testimonies only (source=app, D-285). An
anonymous testimony's author is null; the writer's name and contact are
never in a public response. Photos are not taken from the app (D-283).
"""
from rest_framework.response import Response
from rest_framework.views import APIView

from website import testimonies as services
from website.models import Testimonial
from website.testimonies import TestimonyError

from .authentication import (IsAccountHolder, MobileTokenAuthentication,
                             OptionalMobileTokenAuthentication)

PAGE_SIZE = 30


def _iso(dt):
    return dt.isoformat() if dt else None


def _public_author(t):
    if t.name_display == Testimonial.NameDisplay.ANONYMOUS:
        return None
    return t.name


def public_json(t):
    return {
        'id': t.id,
        'title': t.title,
        'body': t.quote,
        'theme': t.theme or Testimonial.Theme.OTHER,
        'author_name': _public_author(t),
        'anonymous': t.name_display == Testimonial.NameDisplay.ANONYMOUS,
        'centre': t.centre.name if t.centre_id else '',
        'published_at': _iso(t.published_at or t.created_at),
        'health_note': t.health_note,
    }


def mine_json(t):
    return {
        **public_json(t),
        # The writer sees their own chosen display either way.
        'author_name': t.name,
        'status': t.status,
        'name_display': t.name_display,
        'website_consent': t.website_consent,
        'submitted_at': _iso(t.created_at),
        'suggested_body': t.suggested_quote if t.status == Testimonial.Status.CHANGES_SUGGESTED else '',
        'editor_note': t.editor_note if t.status == Testimonial.Status.CHANGES_SUGGESTED else '',
        'decline_reason': t.decline_reason if t.status == Testimonial.Status.DECLINED else '',
        'can_withdraw': t.status not in (Testimonial.Status.WITHDRAWN, Testimonial.Status.DECLINED),
    }


def _published():
    return (Testimonial.objects.filter(
        source=Testimonial.Source.APP, status=Testimonial.Status.PUBLISHED, is_published=True)
        .select_related('centre').order_by('-published_at', '-id'))


def _error(err):
    return Response({'code': err.code, 'detail': err.message}, status=err.status)


def _not_found():
    return Response({'code': 'not_found', 'detail': 'Not found.'}, status=404)


class TestimonyListView(APIView):
    authentication_classes = [OptionalMobileTokenAuthentication]
    permission_classes = []

    def get_permissions(self):
        if self.request.method == 'POST':
            return [IsAccountHolder()]
        return []

    def get(self, request):
        rows = _published()
        theme = request.query_params.get('theme')
        if theme in Testimonial.Theme.values:
            rows = rows.filter(theme=theme)
        try:
            page = max(int(request.query_params.get('page') or 1), 1)
        except ValueError:
            page = 1
        start = (page - 1) * PAGE_SIZE
        chunk = list(rows[start:start + PAGE_SIZE + 1])
        return Response({
            'results': [public_json(t) for t in chunk[:PAGE_SIZE]],
            'next_page': page + 1 if len(chunk) > PAGE_SIZE else None,
        })

    def post(self, request):
        try:
            t = services.submit(
                request.member,
                title=request.data.get('title'),
                body=request.data.get('body'),
                theme=request.data.get('theme'),
                name_display=request.data.get('name_display'),
                website_consent=request.data.get('website_consent') is True,
                consent=request.data.get('consent'),
            )
        except TestimonyError as err:
            return _error(err)
        return Response(mine_json(t), status=201)


class TestimonyDetailView(APIView):
    authentication_classes = [OptionalMobileTokenAuthentication]
    permission_classes = []

    def get(self, request, pk):
        t = _published().filter(pk=pk).first()
        return Response(public_json(t)) if t else _not_found()


class _Mine(APIView):
    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsAccountHolder]

    def own(self, request, pk):
        return (Testimonial.objects.filter(pk=pk, contact=request.member,
                                           source=Testimonial.Source.APP)
                .select_related('centre').first())


class MyTestimoniesView(_Mine):
    def get(self, request):
        rows = (Testimonial.objects.filter(contact=request.member, source=Testimonial.Source.APP)
                .select_related('centre').order_by('-created_at'))
        return Response({'results': [mine_json(t) for t in rows]})


class MyTestimonyView(_Mine):
    def get(self, request, pk):
        t = self.own(request, pk)
        return Response(mine_json(t)) if t else _not_found()


class _MyAction(_Mine):
    action = None

    def post(self, request, pk):
        t = self.own(request, pk)
        if t is None:
            return _not_found()
        try:
            type(self).action(t)
        except TestimonyError as err:
            return _error(err)
        t.refresh_from_db()
        return Response(mine_json(t))


class ApproveEditView(_MyAction):
    action = staticmethod(services.approve_edit)


class KeepOriginalView(_MyAction):
    action = staticmethod(services.keep_original)


class WithdrawView(_MyAction):
    action = staticmethod(services.withdraw)
