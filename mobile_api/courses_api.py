"""Learn phase 3 — courses (designs 5.9–5.12).

A course is a `TeachingSeries`, broken into modules (`TeachingModule`) and
lessons (`Teaching`), in order. Everything the course screens show is
worked out here, from the same helpers Continue learning uses, so a lesson
reads the same state on every screen:

* **Course order** is module order, then lesson order. Lessons without a
  module come first (a series authored before modules existed has only
  those). Lessons in an unpublished module are left out.
* **What the caller sees** follows `visible_teachings`: a guest is not
  shown private lessons (D-129), so counts, durations and the audience
  badge are worked out over what this caller may see.
* **Lesson state** is `lesson_json`'s: completed, in_progress,
  not_started, locked (by prerequisite or by tier), plus `is_next` on the
  lesson the course resumes at. A guest's lessons are open or locked by
  tier only — prerequisites need saved progress, which is signed-in only
  (D-124).
* **Module unlocking** (S-01, D-102/D-103) is the lesson `prerequisite`:
  staff point a module's first lesson at the previous module's last. There
  is no separate module gate (D-142).
"""
from django.db.models import F, Q
from django.utils import timezone
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from studies.models import Enrolment
from teachings.models import Teaching, TeachingProgress, TeachingSeries

from . import tiers
from .authentication import IsSignedIn, MobileTokenAuthentication

# Module order, then lesson order; module-less lessons first.
COURSE_ORDER = [
    F('module__order').asc(nulls_first=True),
    F('module_id').asc(nulls_first=True),
    'order', 'id',
]

AUDIENCE_PUBLIC = 'public'
AUDIENCE_STUDENTS = 'students'
AUDIENCE_MIXED = 'mixed'


def _contact(request):
    token = getattr(request, 'auth', None)
    return token.contact if token is not None else None


def course_lessons(series, contact):
    """The lessons of [series] this caller may see, in course order."""
    from .content import visible_teachings
    return list(
        visible_teachings(contact).filter(series=series)
        .filter(Q(module__isnull=True) | Q(module__is_published=True))
        .select_related('series', 'module', 'prerequisite')
        .order_by(*COURSE_ORDER))


def audience_of(lessons):
    """The course's audience badge (D-141): Free when every lesson the
    caller sees is open to everyone, Students when every one is private,
    Mixed when some are. Teachings have no members-only tier, so the
    server never answers "members" today."""
    premium = sum(1 for t in lessons if t.is_premium)
    if premium == 0:
        return AUDIENCE_PUBLIC
    if premium == len(lessons):
        return AUDIENCE_STUDENTS
    return AUDIENCE_MIXED


def progress_maps(contact):
    """-> (progress row by teaching id, completed teaching ids). Empty for
    a guest. Over every row the member has, so a prerequisite outside the
    course still counts."""
    if not tiers.is_signed_in(contact):
        return {}, set()
    from .continue_learning_api import _clamp_percent
    rows = TeachingProgress.objects.filter(contact=contact)
    by_id = {r.teaching_id: r for r in rows}
    completed = {
        i for i, r in by_id.items()
        if r.completed or _clamp_percent(r.percent) >= 100}
    return by_id, completed


def lesson_seconds_spent(teaching, progress):
    """How much of a lesson the member has been through (D-143): all of
    it once completed, else its duration times the high-water percent.
    Content time, not wall-clock time — the app does not log sessions."""
    from .continue_learning_api import _clamp_percent
    duration = teaching.duration_seconds or 0
    if progress is None or not duration:
        return 0
    if progress.completed or _clamp_percent(progress.percent) >= 100:
        return duration
    return round(duration * _clamp_percent(progress.percent) / 100)


def course_status(lessons, progress_by_id, completed_ids):
    """-> (status, lessons done). Opening a lesson starts the course, as
    it does on Continue learning."""
    done = sum(1 for t in lessons if t.id in completed_ids)
    if lessons and done == len(lessons):
        return 'completed', done
    if done or any(t.id in progress_by_id for t in lessons):
        return 'in_progress', done
    return 'not_started', done


def progress_summary(lessons, progress_by_id, completed_ids):
    status, done = course_status(lessons, progress_by_id, completed_ids)
    total = len(lessons)
    return {
        'percent': round(done * 100 / total) if total else 0,
        'status': status,
        'lessons_done': done,
        'lessons_total': total,
    }


def _no_prerequisite():
    return {
        'required': False,
        'satisfied': True,
        'prerequisite_lesson_id': None,
        'prerequisite_lesson_slug': None,
        'prerequisite_title': '',
        'reason': '',
    }


def course_lesson_rows(series, lessons, contact, progress_by_id,
                       completed_ids):
    """One `lesson_json` row per lesson, with its place in the course and
    why it is locked (`locked_reason`: prerequisite | tier | expired)."""
    from django.conf import settings

    from .continue_learning_api import lesson_json
    signed_in = tiers.is_signed_in(contact)
    enrolment = (Enrolment.objects.filter(contact=contact, series=series)
                 .order_by('-created_at').first() if signed_in else None)
    rows = []
    module_counts = {}
    module_numbers = {}
    for index, teaching in enumerate(lessons, start=1):
        payload = lesson_json(
            teaching, contact, progress_by_id, completed_ids, enrolment)
        if not signed_in:
            payload['prerequisite'] = _no_prerequisite()
            payload['status'] = (
                'not_started' if payload['access']['allowed'] else 'locked')
        if payload['status'] == 'locked':
            if not payload['access']['allowed']:
                reason = payload['access']['restriction_reason'] or 'tier'
            else:
                reason = 'prerequisite'
        else:
            reason = ''
        module_id = teaching.module_id
        if module_id is not None and module_id not in module_numbers:
            module_numbers[module_id] = len(module_numbers) + 1
        module_counts[module_id] = module_counts.get(module_id, 0) + 1
        payload.update({
            'slug': teaching.slug,
            'index': index,
            'module_index': module_numbers.get(module_id),
            'module_lesson_index': module_counts[module_id],
            'is_next': False,
            'locked_reason': reason,
            'path_name': (settings.STUDENT_PATH_NAME
                          if reason == 'tier' else ''),
            # Whether the lesson can be taken offline at all; whether this
            # reader may is `download.downloadable` and the course's
            # `download_total_bytes`.
            'downloadable': bool(teaching.downloadable
                                 and teaching.media_file),
        })
        rows.append(payload)
    for row in rows:
        row['module_lesson_count'] = module_counts[row['module_id']]
    return rows


def resume_row(rows, progress_by_id):
    """The lesson the course picks up at: the most recently opened
    unfinished one, else the first unfinished one. Locked lessons are
    never offered. None when every open lesson is done."""
    open_rows = [r for r in rows
                 if r['status'] not in ('locked', 'completed')]
    touched = [r for r in open_rows if r['lesson_id'] in progress_by_id]
    if touched:
        return max(touched,
                   key=lambda r: progress_by_id[r['lesson_id']].last_viewed_at)
    return open_rows[0] if open_rows else None


def group_modules(rows, lessons):
    """Rows grouped into modules, in course order. Lessons without a
    module form a group with no id and no title."""
    groups = []
    for row, teaching in zip(rows, lessons):
        if not groups or groups[-1]['id'] != teaching.module_id:
            module = teaching.module
            groups.append({
                'id': teaching.module_id,
                'index': row['module_index'],
                'title': module.title if module else '',
                'description': module.description if module else '',
                'lessons': [],
            })
        groups[-1]['lessons'].append(row)
    return groups


def series_summary(series, contact, lessons=None, maps=None):
    """A course card (design 5.9): counts, length, audience and, for a
    signed-in caller, their progress."""
    lessons = course_lessons(series, contact) if lessons is None else lessons
    signed_in = tiers.is_signed_in(contact)
    progress_by_id, completed_ids = (
        maps if maps is not None else progress_maps(contact))
    audience = audience_of(lessons)
    published = Teaching.objects.filter(
        series=series, status=Teaching.Status.PUBLISHED)
    module_ids = {t.module_id for t in lessons if t.module_id is not None}
    return {
        'id': series.id,
        'slug': series.slug,
        'title': series.title,
        'description': series.description,
        'cover_url': series.cover.url if series.cover else '',
        'category': series.category,
        'facilitator': series.facilitator,
        'is_recommended': series.is_recommended,
        'start_here': series.start_here,
        'lesson_count': len(lessons),
        # The phase-1 fields, unchanged for older apps: over every
        # published lesson, whoever is asking.
        'teaching_count': published.count(),
        'module_count': len(module_ids),
        'total_duration_seconds': sum(
            t.duration_seconds or 0 for t in lessons),
        'audience': audience,
        'is_free': not published.filter(tier=Teaching.Tier.PREMIUM).exists(),
        'first_lesson_slug': lessons[0].slug if lessons else None,
        'progress': (progress_summary(lessons, progress_by_id, completed_ids)
                     if signed_in else None),
    }


def series_detail(series, contact):
    """The course page (design 5.10)."""
    lessons = course_lessons(series, contact)
    maps = progress_maps(contact)
    progress_by_id, completed_ids = maps
    payload = series_summary(series, contact, lessons, maps)
    rows = course_lesson_rows(
        series, lessons, contact, progress_by_id, completed_ids)
    progress = payload['progress']
    resume = resume_row(rows, progress_by_id)
    if progress and progress['status'] == 'completed':
        action = 'review'
        resume = next((r for r in rows if r['status'] != 'locked'), None)
    elif resume is None:
        action = None
    elif progress and progress['status'] == 'in_progress':
        action = 'continue'
    else:
        action = 'start'
    if resume is not None and action != 'review':
        resume['is_next'] = True
    from .downloads_api import course_download_totals
    total_bytes, downloadable_count = course_download_totals(lessons, contact)
    payload.update({
        'download_total_bytes': total_bytes,
        'downloadable_count': downloadable_count,
        'modules': group_modules(rows, lessons),
        'resume_lesson': resume,
        'primary_action': action,
    })
    return payload


def course_position(teaching, contact):
    """Where a teaching sits in its course (design 5.11): lesson n of the
    course, its module, and the lessons either side. None outside a
    course, or when the caller cannot see the teaching in it."""
    series = teaching.series
    if series is None or not series.is_published:
        return None
    lessons = course_lessons(series, contact)
    ids = [t.id for t in lessons]
    if teaching.id not in ids:
        return None
    at = ids.index(teaching.id)
    module_lessons = [t for t in lessons if t.module_id == teaching.module_id]
    module_ids = []
    for t in lessons:
        if t.module_id is not None and t.module_id not in module_ids:
            module_ids.append(t.module_id)

    def neighbour(t):
        if t is None:
            return None
        return {
            'slug': t.slug,
            'title': t.topic,
            'index': ids.index(t.id) + 1,
            'kind': t.kind,
            'is_locked': t.is_premium and not tiers.can_open_private(contact),
        }

    return {
        'lessons': lessons,
        'series_slug': series.slug,
        'series_title': series.title,
        'index': at + 1,
        'total': len(lessons),
        'module_index': (module_ids.index(teaching.module_id) + 1
                         if teaching.module_id in module_ids else None),
        'module_title': teaching.module.title if teaching.module else '',
        'module_lesson_index': module_lessons.index(teaching) + 1,
        'module_lesson_count': len(module_lessons),
        'previous': neighbour(lessons[at - 1] if at > 0 else None),
        'next': neighbour(lessons[at + 1] if at + 1 < len(lessons) else None),
    }


def course_progress(series, contact, now=None):
    """The member's progress page for one course (design 5.12)."""
    now = now or timezone.now()
    lessons = course_lessons(series, contact)
    progress_by_id, completed_ids = progress_maps(contact)
    rows = course_lesson_rows(
        series, lessons, contact, progress_by_id, completed_ids)
    summary = progress_summary(lessons, progress_by_id, completed_ids)

    spent = sum(lesson_seconds_spent(t, progress_by_id.get(t.id))
                for t in lessons)
    total_seconds = sum(t.duration_seconds or 0 for t in lessons)
    touched = [progress_by_id[t.id] for t in lessons if t.id in progress_by_id]
    last_activity = max((p.last_viewed_at for p in touched), default=None)

    modules = []
    for group in group_modules(rows, lessons):
        group_rows = group['lessons']
        total = len(group_rows)
        done = sum(1 for r in group_rows if r['status'] == 'completed')
        if total and done == total:
            status = 'completed'
        elif done or any(r['lesson_id'] in progress_by_id for r in group_rows):
            status = 'in_progress'
        elif group_rows and group_rows[0]['locked_reason'] == 'prerequisite':
            status = 'locked'
        else:
            status = 'not_started'
        modules.append({
            'id': group['id'],
            'index': group['index'],
            'title': group['title'],
            'lessons_done': done,
            'lessons_total': total,
            'percent': round(done * 100 / total) if total else 0,
            'status': status,
        })

    resume = resume_row(rows, progress_by_id)
    if resume is not None:
        resume['is_next'] = True

    from .continue_learning_api import ContinueLearningView
    all_rows = list(TeachingProgress.objects.filter(contact=contact))
    complete = summary['status'] == 'completed'
    return {
        'series': {
            'id': series.id,
            'slug': series.slug,
            'title': series.title,
            'category': series.category,
            'cover_url': series.cover.url if series.cover else '',
        },
        **summary,
        'time_spent_seconds': spent,
        'time_left_seconds': max(total_seconds - spent, 0),
        'total_duration_seconds': total_seconds,
        # The learning streak across the app, as Continue learning counts
        # it (D-08's working rule).
        'streak_days': ContinueLearningView()._streak(all_rows, now),
        'last_activity_at': (
            last_activity.isoformat() if last_activity else None),
        'modules': modules,
        'next_lesson': resume,
        # D-168: the course certificate once issued (issued here too if
        # the course was finished before certificates existed).
        # `eligible` says whether every lesson is done.
        'certificate': _certificate_payload(series, contact, complete),
    }


def _certificate_payload(series, contact, complete):
    from studies.certificates import sync_course_certificate
    from studies.models import Certificate

    certificate = None
    if contact is not None:
        certificate = Certificate.objects.filter(
            contact=contact, series=series,
            kind=Certificate.Kind.COURSE).first()
        if certificate is None and complete:
            certificate = sync_course_certificate(contact, series)
    return {
        'available': certificate is not None,
        'eligible': complete,
        'rule': 'lessons',
        'code': certificate.code if certificate else None,
        'status': (None if certificate is None
                   else 'revoked' if certificate.is_revoked else 'valid'),
    }


# --------------------------------------------------------------------------
# views
# --------------------------------------------------------------------------

class CourseDetailView(APIView):
    """GET /series/<slug>/ — the course page (design 5.10): the summary,
    modules with their lessons and states, where to resume and the
    primary action (start | continue | review | null). `teachings` keeps
    the flat list older apps read."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [AllowAny]

    def get(self, request, slug):
        series = TeachingSeries.objects.filter(
            slug=slug, is_published=True).first()
        if series is None:
            return Response({'detail': 'Course not found.'}, status=404)
        contact = _contact(request)
        payload = series_detail(series, contact)

        from .content import TeachingListSerializer, _can_premium
        flat = [t for t in course_lessons(series, contact)]
        payload['teachings'] = TeachingListSerializer(
            flat, many=True,
            context={'request': request, 'contact': contact,
                     'can_premium': _can_premium(request)}).data
        return Response(payload)


class CourseProgressView(APIView):
    """GET /series/<slug>/progress/ — the member's progress in a course
    (design 5.12). Signed-in only (D-124)."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsSignedIn]

    def get(self, request, slug):
        series = TeachingSeries.objects.filter(
            slug=slug, is_published=True).first()
        if series is None:
            return Response({'detail': 'Course not found.'}, status=404)
        return Response(course_progress(series, request.member))
