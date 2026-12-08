from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied, ValidationError
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse_lazy
from django.views.decorators.http import require_POST
from django.views.generic import CreateView, DetailView, ListView, UpdateView

from . import services
from .forms import GroupForm, GroupNoteForm
from .models import Group, GroupMembership


class GroupListView(LoginRequiredMixin, ListView):
    model = Group
    template_name = 'groups/group_list.html'
    context_object_name = 'groups'
    paginate_by = 50

    def get_queryset(self):
        qs = Group.objects.select_related('centre').order_by('name')
        q = self.request.GET.get('q')
        if q:
            qs = qs.filter(name__icontains=q)
        return qs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['search_query'] = self.request.GET.get('q', '')
        context['pending_total'] = GroupMembership.objects.filter(
            status=GroupMembership.Status.PENDING
        ).count()
        return context


class GroupCreateView(LoginRequiredMixin, CreateView):
    model = Group
    form_class = GroupForm
    template_name = 'groups/group_form.html'
    success_url = reverse_lazy('groups:group_list')

    def form_valid(self, form):
        form.instance.created_by = self.request.user
        messages.success(self.request, 'Group created.')
        return super().form_valid(form)


class GroupUpdateView(LoginRequiredMixin, UpdateView):
    model = Group
    form_class = GroupForm
    template_name = 'groups/group_form.html'
    success_url = reverse_lazy('groups:group_list')

    def form_valid(self, form):
        messages.success(self.request, 'Group updated.')
        return super().form_valid(form)


class GroupDetailView(LoginRequiredMixin, DetailView):
    model = Group
    template_name = 'groups/group_detail.html'
    context_object_name = 'group'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        memberships = self.object.memberships.select_related('contact', 'decided_by')
        context['pending'] = memberships.filter(status=GroupMembership.Status.PENDING)
        context['members'] = memberships.filter(status=GroupMembership.Status.APPROVED)
        context['declined'] = memberships.filter(status=GroupMembership.Status.DECLINED)
        context['notes'] = self.object.notes.all()[:10]
        context['note_form'] = GroupNoteForm()
        context['can_decide'] = services.can_decide(self.request.user, self.object)
        context['watch_count'] = self.object.watches.count()
        return context


@login_required
@require_POST
def approve_membership(request, pk):
    membership = get_object_or_404(
        GroupMembership.objects.select_related('group', 'contact'), pk=pk
    )
    try:
        services.approve_request(membership, request.user, check_permission=True)
        messages.success(
            request, f'{membership.contact.full_name} added to {membership.group.name}.'
        )
    except PermissionDenied as e:
        messages.warning(request, str(e))
    except ValidationError as e:
        messages.warning(request, '; '.join(e.messages))
    return redirect('groups:group_detail', pk=membership.group_id)


@login_required
@require_POST
def decline_membership(request, pk):
    membership = get_object_or_404(
        GroupMembership.objects.select_related('group', 'contact'), pk=pk
    )
    try:
        services.decline_request(membership, request.user,
                                 request.POST.get('note', ''), check_permission=True)
        messages.success(request, f'Request from {membership.contact.full_name} declined.')
    except PermissionDenied as e:
        messages.warning(request, str(e))
    return redirect('groups:group_detail', pk=membership.group_id)


@login_required
@require_POST
def remove_membership(request, pk):
    """Remove an approved member (deletes the row so they may request again)."""
    membership = get_object_or_404(
        GroupMembership.objects.select_related('group', 'contact'), pk=pk
    )
    group_id = membership.group_id
    name = membership.contact.full_name
    if not services.can_decide(request.user, membership.group):
        messages.warning(request, 'Only this group’s leaders can remove members.')
        return redirect('groups:group_detail', pk=group_id)
    services.remove_member(membership)
    messages.success(request, f'{name} removed from the group.')
    return redirect('groups:group_detail', pk=group_id)


@login_required
@require_POST
def post_note(request, pk):
    """A leader's note to the group's members (15.9, D-53)."""
    group = get_object_or_404(Group, pk=pk)
    if not services.can_decide(request.user, group):
        messages.warning(request, 'Only this group’s leaders can post notes.')
        return redirect('groups:group_detail', pk=pk)
    form = GroupNoteForm(request.POST)
    if form.is_valid():
        services.post_note(group, form.cleaned_data['body'], request.user,
                           form.cleaned_data['author_name'])
        messages.success(request, 'Note posted to the members.')
    else:
        messages.warning(request, 'Write a note of up to 1,000 characters.')
    return redirect('groups:group_detail', pk=pk)
