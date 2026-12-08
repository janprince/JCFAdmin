"""The guidance inbox (design 12, staff side). Only the guidance team —
staff with ``guidance.view_guidancerequest`` (superusers too) — can open
it; replying needs ``guidance.change_guidancerequest`` (D-266)."""
from django.contrib import messages
from django.contrib.auth.decorators import login_required, permission_required
from django.contrib.auth.mixins import LoginRequiredMixin, PermissionRequiredMixin
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, redirect
from django.views.decorators.http import require_POST
from django.views.generic import DetailView, ListView

from . import services
from .forms import ReplyForm
from .models import GuidanceMessage, GuidanceRequest

VIEW_PERM = 'guidance.view_guidancerequest'
CHANGE_PERM = 'guidance.change_guidancerequest'

TABS = {
    'new': Q(status=GuidanceRequest.Status.SENT),
    'with_master': Q(status=GuidanceRequest.Status.WITH_MASTER),
    'answered': Q(status=GuidanceRequest.Status.ANSWERED),
    'closed': Q(status__in=[GuidanceRequest.Status.CLOSED, GuidanceRequest.Status.WITHDRAWN]),
}


class GuidanceInboxView(LoginRequiredMixin, PermissionRequiredMixin, ListView):
    permission_required = VIEW_PERM
    template_name = 'guidance/inbox.html'
    context_object_name = 'requests'
    paginate_by = 50

    def tab(self):
        tab = self.request.GET.get('tab', 'new')
        return tab if tab in TABS else 'new'

    def get_queryset(self):
        rows = GuidanceRequest.objects.filter(TABS[self.tab()]).select_related(
            'contact', 'category', 'assigned_to').annotate(
            unread=Count('messages', filter=Q(messages__author=GuidanceMessage.Author.MEMBER,
                                             messages__read_at__isnull=True)))
        q = self.request.GET.get('q', '').strip()
        if q:
            rows = rows.filter(Q(reference__icontains=q) | Q(contact__full_name__icontains=q))
        return rows.order_by('created_at' if self.tab() in ('new', 'with_master') else '-updated_at')

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['tab'] = self.tab()
        context['search_query'] = self.request.GET.get('q', '')
        context['tab_counts'] = {k: GuidanceRequest.objects.filter(q).count()
                                 for k, q in TABS.items() if k != 'closed'}
        context['reply_days'] = services.reply_days()
        return context


class GuidanceThreadView(LoginRequiredMixin, PermissionRequiredMixin, DetailView):
    permission_required = VIEW_PERM
    template_name = 'guidance/thread.html'
    context_object_name = 'r'

    def get_queryset(self):
        return GuidanceRequest.objects.select_related(
            'contact', 'category', 'assigned_to', 'follow_up_of')

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        services.mark_read_by_staff(self.object)
        context['thread'] = self.object.messages.select_related('staff_user', 'suggested_teaching')
        context['reply_form'] = ReplyForm()
        context['can_reply'] = (self.request.user.has_perm(CHANGE_PERM)
                                and self.object.status != GuidanceRequest.Status.WITHDRAWN)
        context['follow_ups'] = self.object.follow_ups.all()
        return context


@login_required
@permission_required(CHANGE_PERM, raise_exception=True)
@require_POST
def guidance_action(request, pk, action):
    """reply · with_master · close."""
    r = get_object_or_404(GuidanceRequest, pk=pk)
    try:
        if action == 'reply':
            form = ReplyForm(request.POST)
            if not form.is_valid():
                messages.error(request, 'Write a reply first.')
                return redirect('guidance:thread', pk=pk)
            services.staff_reply(r, request.user, form.cleaned_data['body'],
                                 form.cleaned_data['suggested_teaching'])
            messages.success(request, 'Reply sent. The member has been told a reply arrived.')
        elif action == 'with_master':
            services.mark_with_master(r, request.user)
            messages.success(request, 'Marked as with the master.')
        elif action == 'close':
            services.staff_close(r, request.user)
            messages.success(request, 'Closed.')
        else:
            messages.error(request, 'Unknown action.')
    except services.GuidanceError as err:
        messages.error(request, err.message)
    return redirect('guidance:thread', pk=pk)
