"""Journey & levels endpoints (designs 6.11–6.15, 6.18). The rules live
in `journey.py`.

* GET  journey/                         — the levels with their states and
  "Level n of N" (6.11)
* GET  journey/levels/<module_id>/      — one level: requirements, lessons,
  linked practices, primary action; what is left when locked (6.12–6.14)
* POST/DELETE journey/levels/<id>/notify/ — "Notify me when it opens"
  (6.14, D-171)
* GET  journey/completed/               — completed levels with dates and
  counts (6.18)
* GET  student/progress/                — the student's progress page
  (6.15)

Signed-in only. Someone with no enrolment, no curriculum or no levels gets
a 200 with `has_journey: false` and a `reason`, not an error.
"""
from django.utils import timezone
from rest_framework.response import Response
from rest_framework.views import APIView

from .authentication import IsStudent, MobileTokenAuthentication
from .journey import (STATE_DONE, STATE_LOCKED, build_journey,
                      completed_level_json, empty_journey, pick_enrolment)
from .streaks import current_streak


def _practices_json(contact, module):
    from practices.models import Practice

    from .practices_api import PracticeAccess, _audiences_for, _practice_json
    access = PracticeAccess(contact)
    rows = (Practice.objects
            .filter(level=module, is_active=True,
                    audience__in=_audiences_for(contact))
            .select_related('level__series')
            .order_by('order', 'id'))
    return [_practice_json(p, access) for p in rows]


def level_detail(journey, level):
    """The level page (6.12), the lessons in it (6.13) and, when locked,
    what is left to open it (6.14)."""
    from .courses_api import resume_row

    rows = [dict(r) for r in level.rows]
    resume = resume_row(rows, journey.progress_by_id)
    if level.state == STATE_LOCKED:
        action = None
        resume = None
    elif level.lessons_total and level.lessons_done == level.lessons_total:
        action = 'review'
        resume = next((r for r in rows if r['status'] != 'locked'), None)
    elif resume is None:
        action = None
    elif level.lessons_done or any(
            r['lesson_id'] in journey.progress_by_id for r in rows):
        action = 'continue'
    else:
        action = 'start'
    if resume is not None and action != 'review':
        resume['is_next'] = True
    payload = level.json()
    payload.update({
        'description': level.module.description,
        'series_slug': journey.series.slug,
        'series_title': journey.series.title,
        'level_count': len(journey.levels),
        'requirements': level.requirements(),
        'left': level.left(),
        'practice_days': level.practice_days,
        'required_practice_days': level.required_days,
        'reflections_done': level.reflections_done,
        'lessons': rows,
        'practices': _practices_json(journey.contact, level.module),
        'unlock': journey.unlock(level),
        'next_lesson': resume,
        'primary_action': action,
        'completion_id': level.completion.id if level.completion else None,
        'certificate_code': (level.certificate.code
                             if level.certificate else None),
    })
    return payload


class JourneyView(APIView):
    """GET journey/ — the journey map (6.11)."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsStudent]

    def get(self, request):
        journey, reason = build_journey(request.member)
        if journey is None:
            return Response(empty_journey(reason))
        return Response(journey.summary_json())


class LevelDetailView(APIView):
    """GET journey/levels/<module_id>/ — one level (6.12–6.14)."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsStudent]

    def get(self, request, module_id):
        journey, _reason = build_journey(request.member)
        level = journey.level(module_id) if journey else None
        if level is None:
            return Response({'detail': 'Level not found.'}, status=404)
        return Response(level_detail(journey, level))


class LevelNotifyView(APIView):
    """POST journey/levels/<id>/notify/ turns "Notify me when it opens"
    on; DELETE turns it off. Only a locked level can be waited for."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsStudent]

    def _level(self, request, module_id):
        journey, _reason = build_journey(request.member)
        return journey.level(module_id) if journey else None

    def post(self, request, module_id):
        from studies.models import LevelOpenSubscription
        level = self._level(request, module_id)
        if level is None:
            return Response({'detail': 'Level not found.'}, status=404)
        if level.state != STATE_LOCKED:
            return Response({'notify': False, 'state': level.state},
                            status=409)
        sub, created = LevelOpenSubscription.objects.get_or_create(
            contact=request.member, module=level.module)
        if not created and sub.notified_at is not None:
            sub.notified_at = None
            sub.save(update_fields=['notified_at'])
        return Response({'notify': True, 'state': level.state})

    def delete(self, request, module_id):
        from studies.models import LevelOpenSubscription
        level = self._level(request, module_id)
        if level is None:
            return Response({'detail': 'Level not found.'}, status=404)
        LevelOpenSubscription.objects.filter(
            contact=request.member, module=level.module).delete()
        return Response({'notify': False, 'state': level.state})


def _next_json(journey):
    current = journey.current if journey else None
    if current is None or current.state == STATE_DONE:
        return None
    return {'id': current.id, 'number': current.number,
            'title': current.module.title, 'percent': current.percent}


class CompletedLevelsView(APIView):
    """GET journey/completed/ — completed levels, oldest first (6.18)."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsStudent]

    def get(self, request):
        journey, reason = build_journey(request.member)
        if journey is None:
            return Response({'has_journey': False, 'reason': reason,
                             'results': [], 'next': None})
        return Response({
            'has_journey': True,
            'reason': '',
            'results': [completed_level_json(lv)
                        for lv in journey.completed_levels],
            'next': _next_json(journey),
        })


class StudentProgressView(APIView):
    """GET student/progress/ — the student's progress page (6.15):
    enrolment, Level n of N, overall percent, lessons, days practised,
    streak, assignments, completed levels and mentor."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsStudent]

    def get(self, request):
        from studies.models import PracticeAssignment

        from .student_home_api import _mentor
        contact = request.member
        enrolment = pick_enrolment(contact)
        journey, reason = (build_journey(contact, enrolment)
                           if enrolment is not None
                           else (None, 'no_enrolment'))
        from .journey import practice_days_of
        days = journey.practice_days if journey else practice_days_of(contact)
        required = PracticeAssignment.objects.filter(
            contact=contact, required=True)
        current = journey.current if journey else None
        mentor = _mentor(contact)

        enrolment_json = None
        if enrolment is not None:
            enrolment_json = {
                'id': enrolment.id,
                'program_title': enrolment.program.title,
                'series_title': (enrolment.series.title
                                 if enrolment.series_id else ''),
                'series_slug': (enrolment.series.slug
                                if enrolment.series_id else None),
                'cohort': enrolment.cohort,
                'status': enrolment.status,
                'enrolled_at': enrolment.created_at.isoformat(),
                'access_expires_at': (
                    enrolment.access_expires_at.isoformat()
                    if enrolment.access_expires_at else None),
            }
        return Response({
            'has_enrolment': enrolment is not None,
            'has_journey': journey is not None,
            'reason': '' if journey is not None else reason,
            'enrolment': enrolment_json,
            'level_number': current.number if current else None,
            'level_title': current.module.title if current else '',
            'level_id': current.id if current else None,
            'level_percent': current.percent if current else 0,
            'level_count': len(journey.levels) if journey else 0,
            'percent': journey.percent if journey else 0,
            'lessons_done': journey.lessons_done if journey else 0,
            'lessons_total': len(journey.rows) if journey else 0,
            'practice_days': len(days),
            'streak_days': current_streak(days, timezone.localdate()),
            'assignments_done': required.filter(
                completed_at__isnull=False).count(),
            'assignments_required': required.count(),
            'completed_levels': ([completed_level_json(lv)
                                  for lv in journey.completed_levels]
                                 if journey else []),
            # No messaging in the app yet: the app shows "Message" as
            # coming soon when this says it is enabled (D-189).
            'mentor': mentor,
        })
