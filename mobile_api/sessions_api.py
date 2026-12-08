"""Online Q&A & meetings (design 10).

Online sessions are online Activities (D-14). The app owns the schedule,
the RSVP, the questions and the attendance record; the meeting itself
opens outside the app on whatever platform its link points at (D-17), or
inside it when the activity streams on JCF Live (a LiveSession).

    GET    sessions/?when=upcoming|past&type=qa|meeting|study_circle
    GET    sessions/<id>/
    PUT    sessions/<id>/rsvp/            {status: going|maybe|not_going}
    DELETE sessions/<id>/rsvp/
    GET    sessions/<id>/questions/?sort=top|new|answered
    POST   sessions/<id>/questions/       {text, topic, is_anonymous}
    POST   sessions/<id>/join/            the link, only inside the window
                                          {opening: true} when handing over
    POST   sessions/<id>/attendance/      {attended, feedback, opened_at,
                                           returned_at}
    GET    sessions/<id>/recording/
    GET    questions/mine/
    GET    questions/upvoted/
    GET    questions/<id>/
    PATCH  questions/<id>/                own, still in review: {text, …}
    DELETE questions/<id>/                own, still in review: withdraw
    POST   questions/<id>/vote/           toggle one upvote

No sockets (D-18): the app polls the questions list while a session runs.
An anonymous question hides the asker's name from other members but never
from the hosts (D-20). Attendance is self-confirmed and the host's list
wins (D-19).
"""
from datetime import timedelta

from django.db.models import Count, Q
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.utils.html import strip_tags
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from activities.models import Activity, ActivityRegistration
from activities.session_models import (
    ATTENDANCE_CONFIRM_DAYS, QUESTION_MAX_LENGTH, SessionAttendance,
    SessionQuestion, SessionQuestionVote, SessionRSVP, in_app_stream,
    join_window, join_window_open, meeting_platform, session_ends_at,
    session_type)

from . import tiers
from .authentication import IsSignedIn, MobileTokenAuthentication

LIST_LIMIT = 50
# A member may have this many questions waiting for review per session.
MAX_PENDING_PER_SESSION = 3
SESSION_TYPES = ('qa', 'meeting', 'study_circle')


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------

def _contact(request):
    token = getattr(request, 'auth', None)
    return token.contact if token is not None else None


def _base_queryset(contact):
    return (
        Activity.objects
        .filter(is_active=True,
                activity_format__in=[Activity.Format.ONLINE,
                                     Activity.Format.HYBRID],
                audience__in=tiers.visible_audiences(contact))
        .exclude(category=Activity.Category.SPECIAL_DAY)
        .select_related('facilitator__contact', 'live_session')
    )


def _session(pk, contact):
    return _base_queryset(contact).filter(pk=pk).first()


def _may_attend(activity, contact):
    return tiers.may_open(activity.audience, contact)


def _is_host(activity, contact):
    """Staff and the session's facilitator see anonymous askers (D-20)."""
    if contact is None:
        return False
    if activity.facilitator and activity.facilitator.contact_id == contact.id:
        return True
    return hasattr(contact, 'worker')


def _short_name(contact):
    """"Kwame O." — first name and the last name's initial."""
    parts = (contact.full_name or '').split()
    if not parts:
        return 'Member'
    if len(parts) == 1:
        return parts[0]
    return f'{parts[0]} {parts[-1][0]}.'


def _host_json(activity):
    worker = activity.facilitator
    name = activity.facilitator_name or (
        worker.contact.full_name if worker else '')
    if not name:
        return None
    return {'name': name, 'role': worker.role if worker else ''}


def _platform_json(activity):
    if in_app_stream(activity) is not None:
        return {'key': 'jcf_live', 'label': 'JCF Live'}
    key, label = meeting_platform(
        activity.online_url, fallback=activity.online_platform)
    return {'key': key, 'label': label}


def _registered(activity, contact):
    if contact is None:
        return False
    return ActivityRegistration.objects.filter(
        activity=activity, contact=contact,
        status=ActivityRegistration.Status.REGISTERED).exists()


def _join_block(activity, contact, now):
    """Whether this caller may join now, and if not why (10.9, 10.10).
    Never carries the link — that comes from `join/` only."""
    opens, closes = join_window(activity)
    stream = in_app_stream(activity)
    if activity.cancelled:
        reason = 'cancelled'
    elif not _may_attend(activity, contact):
        reason = 'sign_in' if contact is None else 'not_allowed'
    elif (activity.registration_required
          and not _registered(activity, contact)):
        reason = 'register'
    elif now < opens:
        reason = 'not_open_yet'
    elif now >= closes:
        reason = 'ended'
    elif stream is None and not activity.online_url:
        reason = 'no_link'
    elif stream is not None and not stream.playback_url:
        reason = 'no_link'
    else:
        reason = ''
    return {
        'window_opens_at': opens.isoformat(),
        'window_closes_at': closes.isoformat(),
        'open': join_window_open(activity, now),
        'allowed': reason == '',
        'reason': reason,
    }


def _attendance_block(activity, contact, now, record=None):
    ends = session_ends_at(activity)
    opens, _ = join_window(activity)
    can_confirm = (
        contact is not None and _may_attend(activity, contact)
        and not activity.cancelled
        and in_app_stream(activity) is None
        and opens <= now < ends + timedelta(days=ATTENDANCE_CONFIRM_DAYS))
    if contact is None:
        return {'attended': None, 'source': '', 'can_confirm': False,
                'opened_at': None, 'feedback': ''}
    stream = in_app_stream(activity)
    if stream is not None:
        # JCF Live records attendance by itself: anyone who played it.
        watched = stream.viewer_sessions.filter(contact=contact).exists()
        return {'attended': True if watched else None,
                'source': 'stream' if watched else '',
                'can_confirm': False, 'opened_at': None, 'feedback': ''}
    if record is None:
        record = SessionAttendance.objects.filter(
            activity=activity, contact=contact).first()
    return {
        'attended': record.attended if record else None,
        'source': record.source if record else '',
        'can_confirm': can_confirm,
        'opened_at': (record.opened_at.isoformat()
                      if record and record.opened_at else None),
        'feedback': record.feedback if record else '',
    }


def _recording_block(activity, contact, now):
    stream = in_app_stream(activity)
    allowed = _may_attend(activity, contact)
    if stream is not None:
        ready = stream.status(now) == 'replay_available'
        return {'available': bool(ready and allowed), 'kind': 'replay',
                'duration_seconds': stream.replay_duration_seconds,
                'locked': bool(ready and not allowed)}
    ready = bool(activity.recording_url) and now >= session_ends_at(activity)
    return {'available': bool(ready and allowed),
            'kind': 'external' if activity.recording_url else '',
            'duration_seconds': activity.recording_duration_seconds,
            'locked': bool(ready and not allowed)}


def _visible_questions(activity, contact):
    """Approved and answered questions, plus the caller's own whatever
    their state."""
    visible = Q(status__in=[SessionQuestion.Status.APPROVED,
                            SessionQuestion.Status.ANSWERED])
    if contact is not None:
        visible |= Q(contact=contact)
    return (SessionQuestion.objects
            .filter(activity=activity).filter(visible)
            .select_related('contact', 'merged_into')
            .annotate(upvote_count=Count('votes', distinct=True)))


def _queue_order(activity):
    """Approved, unanswered question ids, most upvoted first."""
    return list(
        SessionQuestion.objects
        .filter(activity=activity, status=SessionQuestion.Status.APPROVED)
        .annotate(n=Count('votes'))
        .order_by('-answering_now', '-n', 'created_at')
        .values_list('id', flat=True))


def _question_json(q, contact, *, host=False, voted_ids=(), queue=None,
                   with_session=False):
    mine = contact is not None and q.contact_id == contact.id
    # D-20: anonymous hides the name from other members, never the hosts
    # and never the asker.
    show_name = mine or host or not q.is_anonymous
    upvotes = getattr(q, 'upvote_count', None)
    if upvotes is None:
        upvotes = q.votes.count()
    data = {
        'id': q.id,
        'session_id': q.activity_id,
        'text': q.text,
        'topic': q.topic,
        'is_anonymous': q.is_anonymous,
        'author_name': _short_name(q.contact) if show_name else '',
        'mine': mine,
        'status': q.status,
        'upvotes': upvotes,
        'upvoted': q.id in voted_ids,
        'answering_now': q.answering_now,
        'created_at': q.created_at.isoformat(),
        'approved_at': q.approved_at.isoformat() if q.approved_at else None,
        'answered_at': q.answered_at.isoformat() if q.answered_at else None,
        'answer_text': q.answer_text,
        'answer_at_seconds': q.answer_at_seconds,
        'queue_position': None,
        # Why a question is not shown goes to the asker only (10.8).
        'hidden_reason': q.hidden_reason if mine else '',
        'hidden_note': q.hidden_note if mine else '',
        'merged_into': None,
    }
    if queue is not None and q.status == SessionQuestion.Status.APPROVED:
        try:
            data['queue_position'] = queue.index(q.id) + 1
        except ValueError:
            pass
    if mine and q.merged_into_id:
        target = q.merged_into
        data['merged_into'] = {
            'id': target.id, 'text': target.text,
            'answer_at_seconds': target.answer_at_seconds,
            'answered': target.status == SessionQuestion.Status.ANSWERED}
    if with_session:
        a = q.activity
        data['session'] = {'id': a.id, 'title': a.title,
                           'starts_at': a.starts_at.isoformat(),
                           'session_type': session_type(a)}
    return data


def _voted_ids(contact, questions=None):
    if contact is None:
        return set()
    qs = SessionQuestionVote.objects.filter(contact=contact)
    if questions is not None:
        qs = qs.filter(question__in=questions)
    return set(qs.values_list('question_id', flat=True))


def _questions_summary(activity, now):
    rows = SessionQuestion.objects.filter(
        activity=activity, status__in=[SessionQuestion.Status.APPROVED,
                                       SessionQuestion.Status.ANSWERED])
    top = (rows.filter(status=SessionQuestion.Status.APPROVED)
           .annotate(n=Count('votes')).order_by('-n', 'created_at').first())
    return {
        'enabled': activity.questions_enabled,
        'open': _questions_open(activity, now),
        'count': rows.count(),
        'answered_count': rows.filter(
            status=SessionQuestion.Status.ANSWERED).count(),
        'top': {'id': top.id, 'text': top.text} if top else None,
    }


def _questions_open(activity, now):
    return (activity.questions_enabled and not activity.cancelled
            and now < session_ends_at(activity))


def session_json(activity, contact, now, *, detail=False, rsvp=None,
                 counts=None):
    ends = session_ends_at(activity)
    stream = in_app_stream(activity)
    if counts is None:
        counts = dict(
            SessionRSVP.objects.filter(activity=activity)
            .values_list('status').annotate(n=Count('id')))
    if rsvp is None and contact is not None:
        rsvp = (SessionRSVP.objects.filter(activity=activity, contact=contact)
                .values_list('status', flat=True).first())
    data = {
        'id': activity.id,
        'title': activity.title,
        'session_type': session_type(activity),
        'starts_at': activity.starts_at.isoformat(),
        'ends_at': ends.isoformat(),
        'duration_minutes': activity.duration_minutes,
        'audience': activity.audience,
        'image_url': activity.image.url if activity.image else '',
        'venue': 'in_app' if stream is not None else 'external',
        'platform': _platform_json(activity),
        'cancelled': activity.cancelled,
        'ended': now >= ends,
        'questions_enabled': activity.questions_enabled,
        'questions_open': _questions_open(activity, now),
        'rsvp': {
            'status': rsvp,
            'going_count': counts.get('going', 0),
            'maybe_count': counts.get('maybe', 0),
        },
        'access': {
            'allowed': _may_attend(activity, contact),
            'sign_in_required': (not _may_attend(activity, contact)
                                 and contact is None),
        },
        'join': _join_block(activity, contact, now),
    }
    if detail:
        data.update({
            'description': activity.description,
            'language': activity.language,
            'host': _host_json(activity),
            'questions': _questions_summary(activity, now),
            'attendance': _attendance_block(activity, contact, now),
            'recording': _recording_block(activity, contact, now),
            'live_status': stream.status(now) if stream else '',
            'rescheduled_note': activity.rescheduled_note,
        })
    else:
        data['question_count'] = getattr(activity, 'question_count', 0)
    return data


# --------------------------------------------------------------------------
# sessions
# --------------------------------------------------------------------------

class SessionListView(APIView):
    """GET sessions/ — upcoming (still running included) or past."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [AllowAny]

    def get(self, request):
        contact = _contact(request)
        now = timezone.now()
        when = request.query_params.get('when', 'upcoming')
        kind = request.query_params.get('type', '')
        qs = _base_queryset(contact).annotate(question_count=Count(
            'session_questions', distinct=True,
            filter=Q(session_questions__status__in=['approved', 'answered'])))
        if when == 'past':
            qs = qs.filter(ends_at__lte=now).order_by('-starts_at')
        else:
            qs = qs.filter(ends_at__gt=now).order_by('starts_at')
        rows = list(qs[:LIST_LIMIT * 2])
        if kind in SESSION_TYPES:
            rows = [a for a in rows if session_type(a) == kind]
        rows = rows[:LIST_LIMIT]

        ids = [a.id for a in rows]
        counts = {}
        for activity_id, status, n in (
                SessionRSVP.objects.filter(activity_id__in=ids)
                .values_list('activity_id', 'status')
                .annotate(n=Count('id'))):
            counts.setdefault(activity_id, {})[status] = n
        mine = {}
        if contact is not None:
            mine = dict(SessionRSVP.objects
                        .filter(activity_id__in=ids, contact=contact)
                        .values_list('activity_id', 'status'))
        return Response({
            'results': [
                session_json(a, contact, now, rsvp=mine.get(a.id),
                             counts=counts.get(a.id, {}))
                for a in rows],
        })


class SessionDetailView(APIView):
    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [AllowAny]

    def get(self, request, pk):
        contact = _contact(request)
        activity = _session(pk, contact)
        if activity is None:
            return Response({'detail': 'Session not found.'}, status=404)
        return Response(
            session_json(activity, contact, timezone.now(), detail=True))


class SessionRSVPView(APIView):
    """PUT/DELETE sessions/<id>/rsvp/ — no seat is held (10.3)."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsSignedIn]

    def _activity(self, request, pk):
        activity = _session(pk, request.member)
        if activity is None:
            return None, Response({'detail': 'Session not found.'}, status=404)
        if not _may_attend(activity, request.member):
            return None, Response({'detail': 'Access required.'}, status=403)
        return activity, None

    def put(self, request, pk):
        activity, error = self._activity(request, pk)
        if error:
            return error
        status = str(request.data.get('status') or '')
        if status not in SessionRSVP.Status.values:
            return Response({'detail': 'Unknown answer.'}, status=400)
        now = timezone.now()
        if activity.cancelled or now >= session_ends_at(activity):
            return Response({'detail': 'This session is over.'}, status=400)
        SessionRSVP.objects.update_or_create(
            activity=activity, contact=request.member,
            defaults={'status': status})
        return Response(session_json(activity, request.member, now))

    post = put

    def delete(self, request, pk):
        activity, error = self._activity(request, pk)
        if error:
            return error
        SessionRSVP.objects.filter(
            activity=activity, contact=request.member).delete()
        return Response(session_json(activity, request.member, timezone.now()))


class SessionJoinView(APIView):
    """POST sessions/<id>/join/ — the meeting link, ID and passcode, only
    for someone who may attend and only inside the join window (10.10).
    Notes when the member was handed over, for the attendance page."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [AllowAny]

    def post(self, request, pk):
        contact = _contact(request)
        activity = _session(pk, contact)
        if activity is None:
            return Response({'detail': 'Session not found.'}, status=404)
        now = timezone.now()
        join = _join_block(activity, contact, now)
        if not join['allowed']:
            return Response({'detail': 'You cannot join yet.',
                             'reason': join['reason'],
                             'join': join}, status=403)
        stream = in_app_stream(activity)
        if stream is not None:
            # The player fetches the stream itself (events/<id>/live/).
            return Response({'in_app': True, 'event_id': activity.id,
                             'url': '', 'platform': _platform_json(activity),
                             'meeting_id': '', 'passcode': ''})
        # Showing the ID and passcode is not opening the meeting; the app
        # says `opening: true` when it hands the member over.
        if contact is not None and request.data.get('opening') is True:
            record, _ = SessionAttendance.objects.get_or_create(
                activity=activity, contact=contact)
            if record.opened_at is None:
                record.opened_at = now
                record.save(update_fields=['opened_at', 'updated_at'])
        return Response({
            'in_app': False,
            'event_id': activity.id,
            'url': activity.online_url,
            'platform': _platform_json(activity),
            'meeting_id': activity.meeting_id,
            'passcode': activity.meeting_passcode,
        })


class SessionAttendanceView(APIView):
    """POST sessions/<id>/attendance/ — "Did you attend?" (10.12, D-19).
    The member's own answer; a host's mark stays the record."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsSignedIn]

    def post(self, request, pk):
        contact = request.member
        activity = _session(pk, contact)
        if activity is None:
            return Response({'detail': 'Session not found.'}, status=404)
        now = timezone.now()
        block = _attendance_block(activity, contact, now)
        if not block['can_confirm']:
            return Response({'detail': 'Attendance cannot be confirmed '
                             'for this session now.'}, status=400)
        record, _ = SessionAttendance.objects.get_or_create(
            activity=activity, contact=contact)
        fields = ['updated_at']
        attended = request.data.get('attended')
        if attended is not None:
            if not isinstance(attended, bool):
                return Response({'detail': 'attended must be true or false.'},
                                status=400)
            record.self_confirmed = attended
            record.self_confirmed_at = now
            fields += ['self_confirmed', 'self_confirmed_at']
        feedback = request.data.get('feedback')
        if feedback is not None:
            if feedback and feedback not in SessionAttendance.Feedback.values:
                return Response({'detail': 'Unknown feedback.'}, status=400)
            record.feedback = feedback
            fields.append('feedback')
        for name in ('opened_at', 'returned_at'):
            raw = request.data.get(name)
            if raw:
                value = parse_datetime(str(raw))
                # Only fill what the server did not already note itself.
                if value is not None and getattr(record, name) is None:
                    setattr(record, name, value)
                    fields.append(name)
        record.save(update_fields=fields)
        return Response(_attendance_block(activity, contact, now, record))


class SessionRecordingView(APIView):
    """GET sessions/<id>/recording/ — where the recording is and its
    chapters: each answered question with a time (10.13)."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [AllowAny]

    def get(self, request, pk):
        contact = _contact(request)
        activity = _session(pk, contact)
        if activity is None:
            return Response({'detail': 'Session not found.'}, status=404)
        now = timezone.now()
        block = _recording_block(activity, contact, now)
        if not block['available']:
            return Response({'detail': 'No recording yet.',
                             'locked': block['locked']}, status=404)
        answered = list(
            SessionQuestion.objects
            .filter(activity=activity, status=SessionQuestion.Status.ANSWERED,
                    answer_at_seconds__isnull=False)
            .order_by('answer_at_seconds'))
        voted = _voted_ids(contact, answered)
        return Response({
            'session': session_json(activity, contact, now),
            'kind': block['kind'],
            # An in-app replay plays through events/<id>/live/; only an
            # outside recording carries its link here.
            'url': (activity.recording_url
                    if block['kind'] == 'external' else ''),
            'event_id': activity.id,
            'duration_seconds': block['duration_seconds'],
            'answered_count': SessionQuestion.objects.filter(
                activity=activity,
                status=SessionQuestion.Status.ANSWERED).count(),
            'chapters': [
                {'question_id': q.id, 'at_seconds': q.answer_at_seconds,
                 'text': q.text, 'upvoted': q.id in voted,
                 'mine': contact is not None and q.contact_id == contact.id}
                for q in answered],
        })


# --------------------------------------------------------------------------
# questions
# --------------------------------------------------------------------------

class SessionQuestionsView(APIView):
    """GET/POST sessions/<id>/questions/."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [AllowAny]

    def get(self, request, pk):
        contact = _contact(request)
        activity = _session(pk, contact)
        if activity is None:
            return Response({'detail': 'Session not found.'}, status=404)
        if not _may_attend(activity, contact):
            return Response({'detail': 'Access required.'}, status=403)
        now = timezone.now()
        sort = request.query_params.get('sort', 'top')
        qs = _visible_questions(activity, contact)
        answering = qs.filter(answering_now=True,
                              status=SessionQuestion.Status.APPROVED).first()
        if sort == 'answered':
            qs = qs.filter(status=SessionQuestion.Status.ANSWERED).order_by(
                '-answered_at')
        else:
            qs = qs.exclude(status=SessionQuestion.Status.ANSWERED).exclude(
                answering_now=True, status=SessionQuestion.Status.APPROVED)
            if contact is not None:
                # Your own hidden questions live under My questions.
                qs = qs.exclude(status=SessionQuestion.Status.HIDDEN)
            qs = (qs.order_by('-created_at') if sort == 'new'
                  else qs.order_by('-upvote_count', 'created_at'))
        rows = list(qs[:200])
        host = _is_host(activity, contact)
        voted = _voted_ids(contact, rows + ([answering] if answering else []))
        queue = _queue_order(activity)
        summary = _questions_summary(activity, now)
        return Response({
            'session_id': activity.id,
            'open': summary['open'],
            'count': summary['count'],
            'answered_count': summary['answered_count'],
            'answering_now': (_question_json(answering, contact, host=host,
                                             voted_ids=voted, queue=queue)
                              if answering else None),
            'results': [_question_json(q, contact, host=host, voted_ids=voted,
                                       queue=queue) for q in rows],
        })

    def post(self, request, pk):
        contact = _contact(request)
        if contact is None:
            return Response({'detail': 'Sign in to ask a question.'},
                            status=401)
        activity = _session(pk, contact)
        if activity is None:
            return Response({'detail': 'Session not found.'}, status=404)
        if not _may_attend(activity, contact):
            return Response({'detail': 'Access required.'}, status=403)
        now = timezone.now()
        if not _questions_open(activity, now):
            return Response({'detail': 'Questions are closed.'}, status=400)
        text, error = _clean_text(request.data.get('text'))
        if error:
            return error
        topic = str(request.data.get('topic') or '')
        if topic and topic not in SessionQuestion.Topic.values:
            return Response({'detail': 'Unknown topic.'}, status=400)
        mine = SessionQuestion.objects.filter(activity=activity,
                                              contact=contact)
        if mine.filter(text__iexact=text).exists():
            return Response({'detail': 'You already asked this.'}, status=400)
        if mine.filter(status=SessionQuestion.Status.PENDING).count() >= \
                MAX_PENDING_PER_SESSION:
            return Response(
                {'detail': 'Please wait for your questions to be reviewed.'},
                status=429)
        question = SessionQuestion.objects.create(
            activity=activity, contact=contact, text=text, topic=topic,
            is_anonymous=bool(request.data.get('is_anonymous')))
        return Response(_question_json(question, contact, with_session=True),
                        status=201)


def _clean_text(raw):
    # Tags are stripped server-side; the app's counter is convenience.
    text = strip_tags(str(raw or '')).strip()
    if not text:
        return '', Response({'detail': 'Question is empty.'}, status=400)
    if len(text) > QUESTION_MAX_LENGTH:
        return '', Response({'detail': 'Question is too long.'}, status=400)
    return text, None


def _my_rows(contact, qs):
    rows = list(qs.select_related('activity', 'merged_into', 'contact')
                .annotate(upvote_count=Count('votes', distinct=True))[:200])
    voted = _voted_ids(contact, rows)
    queues = {}
    out = []
    for q in rows:
        if q.activity_id not in queues:
            queues[q.activity_id] = _queue_order(q.activity)
        host = _is_host(q.activity, contact)
        out.append(_question_json(q, contact, host=host, voted_ids=voted,
                                  queue=queues[q.activity_id],
                                  with_session=True))
    return out


class MyQuestionsView(APIView):
    """GET questions/mine/ — every question I sent, any state (10.8)."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsSignedIn]

    def get(self, request):
        qs = SessionQuestion.objects.filter(
            contact=request.member).order_by('-created_at')
        return Response({'results': _my_rows(request.member, qs)})


class UpvotedQuestionsView(APIView):
    """GET questions/upvoted/ — questions I upvoted that are still shown
    (10.7)."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsSignedIn]

    def get(self, request):
        qs = (SessionQuestion.objects
              .filter(votes__contact=request.member,
                      status__in=[SessionQuestion.Status.APPROVED,
                                  SessionQuestion.Status.ANSWERED],
                      activity__is_active=True)
              .order_by('-activity__starts_at', '-created_at'))
        return Response({'results': _my_rows(request.member, qs)})


class QuestionDetailView(APIView):
    """GET/PATCH/DELETE questions/<id>/ (10.6, edit and withdraw 10.8)."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [AllowAny]

    def _question(self, request, pk):
        contact = _contact(request)
        q = (SessionQuestion.objects
             .select_related('activity', 'contact', 'merged_into')
             .filter(pk=pk, activity__is_active=True).first())
        if q is None:
            return contact, None
        mine = contact is not None and q.contact_id == contact.id
        if not mine and not (q.is_visible_to_all
                             and _may_attend(q.activity, contact)):
            return contact, None
        return contact, q

    def get(self, request, pk):
        contact, q = self._question(request, pk)
        if q is None:
            return Response({'detail': 'Question not found.'}, status=404)
        return Response(_question_json(
            q, contact, host=_is_host(q.activity, contact),
            voted_ids=_voted_ids(contact, [q]),
            queue=_queue_order(q.activity), with_session=True))

    def _own_pending(self, request, pk):
        contact, q = self._question(request, pk)
        if contact is None:
            return None, Response({'detail': 'Sign in.'}, status=401)
        if q is None or q.contact_id != contact.id:
            return None, Response({'detail': 'Question not found.'},
                                  status=404)
        if q.status != SessionQuestion.Status.PENDING:
            return None, Response(
                {'detail': 'Only a question still in review can change.'},
                status=400)
        return q, None

    def patch(self, request, pk):
        q, error = self._own_pending(request, pk)
        if error:
            return error
        if 'text' in request.data:
            text, error = _clean_text(request.data.get('text'))
            if error:
                return error
            q.text = text
        if 'topic' in request.data:
            topic = str(request.data.get('topic') or '')
            if topic and topic not in SessionQuestion.Topic.values:
                return Response({'detail': 'Unknown topic.'}, status=400)
            q.topic = topic
        if 'is_anonymous' in request.data:
            q.is_anonymous = bool(request.data.get('is_anonymous'))
        q.save()
        return Response(_question_json(q, q.contact, with_session=True))

    def delete(self, request, pk):
        q, error = self._own_pending(request, pk)
        if error:
            return error
        q.delete()
        return Response(status=204)


class QuestionVoteView(APIView):
    """POST questions/<id>/vote/ — toggles this member's one upvote."""

    authentication_classes = [MobileTokenAuthentication]
    permission_classes = [IsSignedIn]

    def post(self, request, pk):
        contact = request.member
        q = (SessionQuestion.objects.select_related('activity')
             .filter(pk=pk, activity__is_active=True).first())
        if q is None or not q.is_visible_to_all \
                or not _may_attend(q.activity, contact):
            return Response({'detail': 'Question not found.'}, status=404)
        existing = SessionQuestionVote.objects.filter(
            question=q, contact=contact)
        if existing.exists():
            existing.delete()
            upvoted = False
        else:
            if q.contact_id == contact.id:
                return Response(
                    {'detail': 'You cannot upvote your own question.'},
                    status=400)
            if q.status != SessionQuestion.Status.APPROVED:
                return Response(
                    {'detail': 'This question has been answered.'},
                    status=400)
            SessionQuestionVote.objects.get_or_create(
                question=q, contact=contact)
            upvoted = True
        return Response({'upvoted': upvoted, 'upvotes': q.votes.count()})
