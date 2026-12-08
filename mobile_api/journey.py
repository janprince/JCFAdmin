"""The InnerSpace journey (designs 6.11–6.15, 6.18): levels, their
requirements, completion and "notify me when it opens".

**What a level is** (D-06 proposal, D-102): a published module of the
student's enrolment series, numbered by module order — the same modules
the Learn course page groups lessons under. Innerspace's `accessLevel` is
an entitlement and plays no part here.

**When a level is complete** (D-07 working rule, D-187): every lesson the
student can see in the module is completed, the module's
`required_practice_days` (if set) are met and its `reflection_lesson` (if
set) is completed. Private written reflections (D-97) do not exist yet, so
the reflection requirement is that lesson. The first time a level is found
complete a `studies.LevelCompletion` row is written with the date and a
snapshot of the counts; it is never rewritten, so certificates (D-168) can
rely on it.

**Practice days in a level** (D-187): distinct days with any practice log
(D-08: any practice keeps the day) from the local day the level was
started — the first lesson in it opened — to today, or the snapshot once
complete.

**Which levels are open** (D-142, D-188): opening is the lesson
`prerequisite`, as on the course page — a level is `locked` when its first
lesson waits on a prerequisite. A level that is complete is `done`; the
first level that is neither done nor locked is `current`; any later level
that is not locked is `open` (a course can be open throughout).
"""
import logging

from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.translation import gettext as _

logger = logging.getLogger(__name__)

STATE_DONE = 'done'
STATE_CURRENT = 'current'
STATE_OPEN = 'open'
STATE_LOCKED = 'locked'


def _iso(value):
    return value.isoformat() if value else None


class Level:
    """One level's computed state for one student."""

    def __init__(self, module, number):
        self.module = module
        self.number = number
        self.lessons = []
        self.rows = []
        self.lessons_done = 0
        self.reflections_done = 0
        self.started_at = None
        self.practice_days = 0
        self.reflection_done = False
        self.completion = None
        self.certificate = None
        self.locked = False
        self.state = STATE_LOCKED
        self.subscribed = False
        self.prerequisite = None  # the teaching the first lesson waits on

    @property
    def id(self):
        return self.module.id

    @property
    def lessons_total(self):
        return len(self.lessons)

    @property
    def required_days(self):
        return self.module.required_practice_days or 0

    @property
    def has_reflection(self):
        return self.module.reflection_lesson_id is not None

    @property
    def requirements_met(self):
        return (self.lessons_total > 0
                and self.lessons_done == self.lessons_total
                and self.practice_days >= self.required_days
                and (not self.has_reflection or self.reflection_done))

    @property
    def complete(self):
        return self.completion is not None

    @property
    def percent(self):
        """Each requirement counts equally (D-187): lessons, practice
        days when set, the reflection when set."""
        if self.complete:
            return 100
        parts = [self.lessons_done / self.lessons_total
                 if self.lessons_total else 0.0]
        if self.required_days:
            parts.append(min(self.practice_days, self.required_days)
                         / self.required_days)
        if self.has_reflection:
            parts.append(1.0 if self.reflection_done else 0.0)
        return min(99, round(sum(parts) * 100 / len(parts)))

    @property
    def completed_at(self):
        return self.completion.completed_at if self.completion else None

    def summary_text(self):
        module = self.module
        return module.summary or (module.description or '').strip()

    def requirements(self):
        items = [{
            'kind': 'lessons',
            'done': self.lessons_done,
            'required': self.lessons_total,
            'met': self.lessons_total > 0
            and self.lessons_done == self.lessons_total,
        }]
        if self.required_days:
            items.append({
                'kind': 'practice_days',
                'done': min(self.practice_days, self.required_days),
                'required': self.required_days,
                'met': self.practice_days >= self.required_days,
            })
        if self.has_reflection:
            lesson = self.module.reflection_lesson
            items.append({
                'kind': 'reflection',
                'done': 1 if self.reflection_done else 0,
                'required': 1,
                'met': self.reflection_done,
                'title': lesson.topic,
                'lesson_slug': lesson.slug,
            })
        return items

    def left(self):
        """What is still to do to complete the level."""
        reflection = None
        if self.has_reflection:
            reflection = {
                'title': self.module.reflection_lesson.topic,
                'done': self.reflection_done,
            }
        return {
            'lessons_left': max(self.lessons_total - self.lessons_done, 0),
            'practice_days_left': max(
                self.required_days - self.practice_days, 0),
            'reflection': reflection,
        }

    def json(self):
        return {
            'id': self.module.id,
            'number': self.number,
            'title': self.module.title,
            'summary': self.summary_text(),
            'icon': self.module.icon,
            'state': self.state,
            'percent': self.percent,
            'lessons_done': self.lessons_done,
            'lessons_total': self.lessons_total,
            'started_at': _iso(self.started_at),
            'completed_at': _iso(self.completed_at),
            'notify': self.subscribed,
        }


class Journey:
    """Every level of one enrolment for one student, worked out once."""

    def __init__(self, contact, enrolment, levels, lessons, rows,
                 progress_by_id, practice_days):
        self.contact = contact
        self.enrolment = enrolment
        self.levels = levels
        self.lessons = lessons
        self.rows = rows
        self.progress_by_id = progress_by_id
        self.practice_days = practice_days

    @property
    def series(self):
        return self.enrolment.series

    def level(self, module_id):
        return next((lv for lv in self.levels if lv.id == module_id), None)

    def level_of_teaching(self, teaching_id):
        return next((lv for lv in self.levels
                     if any(t.id == teaching_id for t in lv.lessons)), None)

    @property
    def current(self):
        """The level the student is on: the current one; else, with every
        level done, the last; else the first that is not done."""
        current = next(
            (lv for lv in self.levels if lv.state == STATE_CURRENT), None)
        if current is not None:
            return current
        if self.levels and all(lv.complete for lv in self.levels):
            return self.levels[-1]
        return next((lv for lv in self.levels if not lv.complete), None)

    @property
    def lessons_done(self):
        return sum(1 for r in self.rows if r['status'] == 'completed')

    @property
    def percent(self):
        total = len(self.rows)
        return round(self.lessons_done * 100 / total) if total else 0

    @property
    def completed_levels(self):
        return [lv for lv in self.levels if lv.complete]

    def unlock(self, level):
        """For a locked level: the level its first lesson waits on and
        what is left there (design 6.14)."""
        if level.state != STATE_LOCKED or level.prerequisite is None:
            return None
        before = self.level_of_teaching(level.prerequisite.id)
        payload = {
            'prerequisite_title': level.prerequisite.topic,
            'prerequisite_slug': level.prerequisite.slug,
            'after_level': before.number if before else None,
            'after_title': before.module.title if before else '',
            'after_level_id': before.id if before else None,
            'lessons_left': 0,
            'practice_days_left': 0,
            'reflection': None,
        }
        if before is not None:
            payload.update(before.left())
        return payload

    def summary_json(self):
        current = self.current
        return {
            'has_journey': True,
            'reason': '',
            'series_slug': self.series.slug,
            'series_title': self.series.title,
            'program_title': self.enrolment.program.title,
            'enrolment_status': self.enrolment.status,
            'level_number': current.number if current else None,
            'level_count': len(self.levels),
            'current_level_id': current.id if current else None,
            'percent': self.percent,
            'levels': [lv.json() for lv in self.levels],
        }


def empty_journey(reason):
    """No enrolment, no curriculum or no levels: a clear empty state."""
    return {
        'has_journey': False,
        'reason': reason,
        'series_slug': None,
        'series_title': '',
        'program_title': '',
        'enrolment_status': None,
        'level_number': None,
        'level_count': 0,
        'current_level_id': None,
        'percent': 0,
        'levels': [],
    }


def pick_enrolment(contact):
    from .student_home_api import _pick_enrolment
    enrolment, _all = _pick_enrolment(contact)
    return enrolment


def practice_days_of(contact):
    from practices.models import PracticeLog
    return set(PracticeLog.objects.filter(contact=contact)
               .values_list('date', flat=True).distinct())


def build_journey(contact, enrolment=None, today=None, sync=True):
    """-> (Journey, None) or (None, empty reason).

    With [sync], newly met levels are recorded as completions and waiting
    "notify me" subscriptions are honoured.
    """
    from studies.models import LevelCompletion, LevelOpenSubscription

    from .courses_api import course_lesson_rows, course_lessons, progress_maps

    enrolment = enrolment or pick_enrolment(contact)
    if enrolment is None:
        return None, 'no_enrolment'
    if enrolment.series_id is None:
        return None, 'no_curriculum'
    series = enrolment.series
    modules = list(series.modules.filter(is_published=True)
                   .select_related('reflection_lesson')
                   .order_by('order', 'id'))
    if not modules:
        return None, 'no_levels'

    today = today or timezone.localdate()
    lessons = course_lessons(series, contact)
    progress_by_id, completed_ids = progress_maps(contact)
    rows = course_lesson_rows(
        series, lessons, contact, progress_by_id, completed_ids)
    days = practice_days_of(contact)
    completions = {
        c.module_id: c for c in LevelCompletion.objects.filter(
            contact=contact, module__in=modules)}
    waiting = {
        s.module_id: s for s in LevelOpenSubscription.objects.filter(
            contact=contact, module__in=modules)}

    levels = []
    for number, module in enumerate(modules, 1):
        level = Level(module, number)
        pairs = [(t, r) for t, r in zip(lessons, rows)
                 if t.module_id == module.id]
        level.lessons = [t for t, _r in pairs]
        level.rows = [r for _t, r in pairs]
        level.lessons_done = sum(
            1 for t in level.lessons if t.id in completed_ids)
        level.reflections_done = sum(
            1 for t in level.lessons
            if t.id in completed_ids
            and t.lesson_type == t.LessonType.REFLECTION)
        level.reflection_done = (
            module.reflection_lesson_id is not None
            and module.reflection_lesson_id in completed_ids)
        starts = [progress_by_id[t.id].created_at for t in level.lessons
                  if t.id in progress_by_id]
        level.started_at = min(starts) if starts else None
        level.completion = completions.get(module.id)
        if level.completion is not None:
            level.practice_days = level.completion.practice_days
            level.started_at = level.completion.started_at or level.started_at
        elif level.started_at is not None:
            start = timezone.localdate(level.started_at)
            level.practice_days = sum(
                1 for d in days if start <= d <= today)
        first = level.rows[0] if level.rows else None
        level.locked = bool(first and first['locked_reason'] == 'prerequisite')
        if level.locked:
            level.prerequisite = level.lessons[0].prerequisite
        sub = waiting.get(module.id)
        level.subscribed = sub is not None and sub.notified_at is None
        levels.append(level)

    if sync:
        for level in levels:
            if level.completion is None and level.requirements_met:
                level.completion = _record_completion(
                    contact, enrolment, level)
        _sync_level_certificates(contact, enrolment, levels)
    _attach_certificates(contact, levels)

    seen_current = False
    for level in levels:
        if level.complete:
            level.state = STATE_DONE
        elif level.locked:
            level.state = STATE_LOCKED
        elif not seen_current:
            level.state = STATE_CURRENT
            seen_current = True
        else:
            level.state = STATE_OPEN

    journey = Journey(contact, enrolment, levels, lessons, rows,
                      progress_by_id, days)
    if sync:
        for level in levels:
            sub = waiting.get(level.id)
            if (sub is not None and sub.notified_at is None
                    and level.state != STATE_LOCKED):
                _notify_open(contact, level, sub)
                level.subscribed = False
    return journey, None


def _record_completion(contact, enrolment, level):
    from studies.models import LevelCompletion
    try:
        with transaction.atomic():
            completion, _created = LevelCompletion.objects.get_or_create(
                contact=contact, module=level.module,
                defaults={
                    'enrolment': enrolment,
                    'started_at': level.started_at,
                    'completed_at': timezone.now(),
                    'lessons_done': level.lessons_done,
                    'practice_days': level.practice_days,
                    'reflections_done': level.reflections_done,
                })
    except IntegrityError:  # a concurrent request wrote it first
        completion = LevelCompletion.objects.get(
            contact=contact, module=level.module)
    return completion


def _sync_level_certificates(contact, enrolment, levels):
    """D-168: every completed level has its certificate — issued as the
    completion is written, and for completions recorded before
    certificates existed. Best-effort: a failure never breaks the
    journey."""
    from studies.certificates import issue_level_certificate
    from studies.models import Certificate

    completed = [lv for lv in levels if lv.completion is not None]
    if not completed:
        return
    try:
        have = set(Certificate.objects.filter(
            contact=contact, kind=Certificate.Kind.LEVEL,
            module__in=[lv.module for lv in completed])
            .values_list('module_id', flat=True))
        for level in completed:
            if level.id not in have:
                issue_level_certificate(
                    level.completion, level.number, enrolment)
    except Exception:
        logger.exception('Level certificates failed for contact %s',
                         getattr(contact, 'pk', None))


def _attach_certificates(contact, levels):
    """Each completed level's certificate (code and status), for the
    completed-levels list (6.18 "View certificate")."""
    from studies.models import Certificate

    for level in levels:
        level.certificate = None
    done = [lv.module for lv in levels if lv.completion is not None]
    if not done:
        return
    by_module = {
        c.module_id: c for c in Certificate.objects.filter(
            contact=contact, kind=Certificate.Kind.LEVEL, module__in=done)}
    for level in levels:
        level.certificate = by_module.get(level.id)


def _notify_open(contact, level, subscription):
    """D-171: the existing inbox (and push, once FCM is on) — no new
    channel."""
    from engagement.notify import deliver, notification_data

    title = _('Level %(number)s is open') % {'number': level.number}
    body = _('%(title)s is ready for you.') % {'title': level.module.title}
    data = notification_data('level_open', module_id=level.id,
                             level=level.number)
    # deliver() keeps the inbox entry even when the push fails.
    deliver(contact, title, body, data)
    subscription.notified_at = timezone.now()
    subscription.save(update_fields=['notified_at'])


def sync_after_activity(contact, teaching=None):
    """Records completions, certificates and level-open notices after a
    lesson is completed or a practice logged. With the completed
    [teaching], its course is checked for a course certificate (D-168).
    Best-effort: never fails the caller."""
    from studies.certificates import sync_course_certificate

    journey = None
    try:
        journey, _reason = build_journey(contact, sync=True)
    except Exception:
        logger.exception('Journey sync failed for contact %s',
                         getattr(contact, 'pk', None))
    series = []
    if teaching is not None and getattr(teaching, 'series_id', None):
        series.append(teaching.series)
    # A practice day can complete the last level of the enrolment's course.
    if (journey is not None and journey.levels
            and all(lv.complete for lv in journey.levels)
            and journey.series not in series):
        series.append(journey.series)
    for course in series:
        sync_course_certificate(contact, course)


def completed_level_json(level):
    completion = level.completion
    certificate = getattr(level, 'certificate', None)
    started = completion.started_at or level.started_at
    days_taken = None
    if started and completion.completed_at:
        days_taken = (timezone.localdate(completion.completed_at)
                      - timezone.localdate(started)).days + 1
    return {
        'id': level.id,
        'number': level.number,
        'title': level.module.title,
        'summary': level.summary_text(),
        'icon': level.module.icon,
        # What certificates (D-168) key on.
        'completion_id': completion.id,
        'started_at': _iso(started),
        'completed_at': _iso(completion.completed_at),
        'days_taken': days_taken,
        'lessons_done': completion.lessons_done,
        'practice_days': completion.practice_days,
        'reflections_done': completion.reflections_done,
        # D-168: the level's certificate, once issued.
        'certificate_code': certificate.code if certificate else None,
        'certificate_status': (
            None if certificate is None
            else 'revoked' if certificate.is_revoked else 'valid'),
    }
