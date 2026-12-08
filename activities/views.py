from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin
from django.db.models import Count
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse_lazy
from django.utils import timezone
from django.views.decorators.http import require_POST
from django.views.generic import CreateView, DetailView, ListView, UpdateView

from .forms import ActivityForm, SpecialDayForm
from .models import Activity
from .session_models import (SessionAttendance, SessionQuestion, SessionRSVP,
                             in_app_stream, meeting_platform)


class ActivityListView(LoginRequiredMixin, ListView):
    model = Activity
    template_name = 'activities/activity_list.html'
    context_object_name = 'activities'
    paginate_by = 50

    def get_queryset(self):
        return (Activity.objects
                .exclude(category=Activity.Category.SPECIAL_DAY)
                .select_related('centre', 'program')
                .order_by('-starts_at'))


class ActivityCreateView(LoginRequiredMixin, CreateView):
    model = Activity
    form_class = ActivityForm
    template_name = 'activities/activity_form.html'
    success_url = reverse_lazy('activities:activity_list')

    def form_valid(self, form):
        messages.success(self.request, 'Activity scheduled.')
        return super().form_valid(form)


class ActivityUpdateView(LoginRequiredMixin, UpdateView):
    model = Activity
    form_class = ActivityForm
    template_name = 'activities/activity_form.html'
    success_url = reverse_lazy('activities:activity_list')

    def get_queryset(self):
        return Activity.objects.exclude(
            category=Activity.Category.SPECIAL_DAY)

    def form_valid(self, form):
        messages.success(self.request, 'Activity updated.')
        return super().form_valid(form)


# --- special days (design 8.7, D-203, D-235) ------------------------------

class SpecialDayListView(LoginRequiredMixin, ListView):
    template_name = 'activities/special_day_list.html'
    context_object_name = 'special_days'
    paginate_by = 50

    def get_queryset(self):
        return Activity.objects.filter(
            category=Activity.Category.SPECIAL_DAY).order_by('starts_at')


class SpecialDayCreateView(LoginRequiredMixin, CreateView):
    model = Activity
    form_class = SpecialDayForm
    template_name = 'activities/special_day_form.html'
    success_url = reverse_lazy('activities:special_day_list')

    def form_valid(self, form):
        messages.success(self.request, 'Special day added.')
        return super().form_valid(form)


class SpecialDayUpdateView(LoginRequiredMixin, UpdateView):
    model = Activity
    form_class = SpecialDayForm
    template_name = 'activities/special_day_form.html'
    success_url = reverse_lazy('activities:special_day_list')

    def get_queryset(self):
        return Activity.objects.filter(
            category=Activity.Category.SPECIAL_DAY)

    def form_valid(self, form):
        messages.success(self.request, 'Special day updated.')
        return super().form_valid(form)


# --- online Q&A & meetings: host moderation (design 10, D-19, D-20) -------

class SessionModerationView(LoginRequiredMixin, DetailView):
    """One online session's questions (approve, hide, answer, answering
    now), RSVPs and attendance. Anonymous askers are named here: hosts
    always see who asked (D-20)."""

    model = Activity
    template_name = 'activities/session_moderation.html'
    context_object_name = 'activity'

    def get_queryset(self):
        return Activity.objects.filter(
            activity_format__in=[Activity.Format.ONLINE,
                                 Activity.Format.HYBRID])

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        activity = self.object
        questions = (SessionQuestion.objects.filter(activity=activity)
                     .select_related('contact', 'merged_into')
                     .annotate(upvotes=Count('votes'))
                     .order_by('-answering_now', '-upvotes', 'created_at'))
        by_status = {s: [] for s in SessionQuestion.Status.values}
        for q in questions:
            by_status[q.status].append(q)
        rsvps = (SessionRSVP.objects.filter(activity=activity)
                 .select_related('contact').order_by('status', 'created_at'))
        attendance = {a.contact_id: a for a in SessionAttendance.objects
                      .filter(activity=activity).select_related('contact')}
        # Everyone who said they would come or who opened the meeting.
        people = {r.contact_id: r.contact for r in rsvps}
        for a in attendance.values():
            people.setdefault(a.contact_id, a.contact)
        rows = [{'contact': c,
                 'rsvp': next((r.status for r in rsvps
                               if r.contact_id == cid), ''),
                 'record': attendance.get(cid)}
                for cid, c in sorted(people.items(),
                                     key=lambda kv: kv[1].full_name)]
        ctx.update({
            'pending': by_status['pending'],
            'approved': by_status['approved'],
            'answered': by_status['answered'],
            'hidden': by_status['hidden'],
            'hidden_reasons': SessionQuestion.HiddenReason.choices,
            'rsvp_counts': {s: sum(1 for r in rsvps if r.status == s)
                            for s in SessionRSVP.Status.values},
            'people': rows,
            'attended_count': sum(1 for a in attendance.values()
                                  if a.attended),
            'platform': meeting_platform(activity.online_url,
                                         activity.online_platform)[1],
            'in_app': in_app_stream(activity) is not None,
        })
        return ctx


def _notify_answered(question):
    """Tell the asker their question was answered: an inbox entry, and a
    push once FCM is configured."""
    from engagement.notify import deliver, notification_data

    title = 'Your question was answered'
    body = question.activity.title
    data = notification_data('session_question', id=question.id,
                             session_id=question.activity_id)
    deliver(question.contact, title, body, data)


@login_required
@require_POST
def session_question_action(request, pk, qid):
    """approve · hide (with a reason) · answering_now · answered · reopen."""
    question = get_object_or_404(
        SessionQuestion.objects.select_related('activity', 'contact'),
        pk=qid, activity_id=pk)
    action = request.POST.get('action', '')
    was_answered = question.status == SessionQuestion.Status.ANSWERED
    if action == 'approve':
        question.approve()
    elif action == 'hide':
        merged = None
        merged_id = request.POST.get('merged_into')
        if merged_id and merged_id.isdigit():
            merged = SessionQuestion.objects.filter(
                pk=int(merged_id), activity_id=pk).exclude(
                    pk=question.pk).first()
        reason = request.POST.get('reason', '')
        if reason not in SessionQuestion.HiddenReason.values:
            reason = SessionQuestion.HiddenReason.OTHER
        question.hide(reason, request.POST.get('note', ''), merged)
    elif action == 'answering_now':
        # One question at a time is "being answered".
        SessionQuestion.objects.filter(
            activity_id=pk, answering_now=True).exclude(
                pk=question.pk).update(answering_now=False)
        question.approve()
        question.answering_now = True
    elif action == 'answered':
        at = request.POST.get('at_seconds', '').strip()
        question.mark_answered(
            answer_text=request.POST.get('answer_text', '').strip(),
            at_seconds=_seconds(at))
    elif action == 'reopen':
        question.status = SessionQuestion.Status.PENDING
        question.answering_now = False
        question.answered_at = None
    else:
        messages.error(request, 'Unknown action.')
        return redirect('activities:session_moderation', pk=pk)
    question.save()
    if (question.status == SessionQuestion.Status.ANSWERED
            and not was_answered):
        _notify_answered(question)
    messages.success(request, 'Question updated.')
    return redirect('activities:session_moderation', pk=pk)


def _seconds(value):
    """"42:10", "1:02:03" or "2530" → seconds; None when blank or bad."""
    if not value:
        return None
    try:
        parts = [int(p) for p in value.split(':')]
    except ValueError:
        return None
    total = 0
    for p in parts:
        total = total * 60 + p
    return total if total >= 0 else None


@login_required
@require_POST
def session_mark_attendance(request, pk, contact_id):
    """The host's list (D-19): attended · absent · clear."""
    activity = get_object_or_404(Activity, pk=pk)
    record, _ = SessionAttendance.objects.get_or_create(
        activity=activity, contact_id=contact_id)
    mark = request.POST.get('mark')
    record.host_marked = {'attended': True, 'absent': False}.get(mark)
    record.host_marked_at = timezone.now() if mark in (
        'attended', 'absent') else None
    record.host_marked_by = request.user if mark in (
        'attended', 'absent') else None
    record.save()
    messages.success(request, 'Attendance updated.')
    return redirect('activities:session_moderation', pk=pk)
