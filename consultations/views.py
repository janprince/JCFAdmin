from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse, reverse_lazy
from django.views.decorators.http import require_POST
from django.views.generic import CreateView, DetailView, ListView, UpdateView

from members.models import Contact

from . import services
from .forms import (CancelForm, ConfirmForm, ConsultationForm, ProposeForm,
                    StaffDetailsForm)
from .models import Consultation, ConsultationEvent

TABS = {
    # Waiting on the office: new requests and moves to confirm.
    'action': Q(status=Consultation.Status.REQUESTED)
    | Q(status=Consultation.Status.CONFIRMED, starts_at__isnull=False,
        requested_start__isnull=False),
    'proposed': Q(status=Consultation.Status.PROPOSED),
    'upcoming': Q(status=Consultation.Status.CONFIRMED, done=False),
    'past': Q(status__in=[Consultation.Status.COMPLETED, Consultation.Status.CANCELLED]) | Q(done=True),
}


class ConsultationListView(LoginRequiredMixin, ListView):
    model = Consultation
    template_name = 'consultations/consultation_list.html'
    context_object_name = 'consultations'
    paginate_by = 50

    def tab(self):
        tab = self.request.GET.get('tab', 'action')
        return tab if tab in TABS else 'action'

    def get_queryset(self):
        services.release_stale()
        tab = self.tab()
        qs = Consultation.objects.filter(TABS[tab]).select_related('contact', 'centre')
        qs = qs.order_by('-updated_at') if tab == 'past' else qs.order_by(
            'scheduled_date', 'starts_at', 'requested_start')
        q = self.request.GET.get('q')
        if q:
            qs = qs.filter(contact__full_name__icontains=q)
        return qs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['search_query'] = self.request.GET.get('q', '')
        context['tab'] = self.tab()
        context['tab_counts'] = {
            key: Consultation.objects.filter(q).count() for key, q in TABS.items() if key != 'past'}
        return context


class ConsultationDetailView(LoginRequiredMixin, DetailView):
    """One consultation: what the member asked for, its history, and the
    office's actions — confirm, propose another time, decline a move,
    cancel, complete."""

    model = Consultation
    template_name = 'consultations/consultation_detail.html'
    context_object_name = 'c'

    def get_queryset(self):
        return Consultation.objects.select_related('contact', 'centre').prefetch_related(
            'events__staff_user')

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        c = self.object
        context.update({
            'confirm_form': ConfirmForm(initial={'meeting_url': c.meeting_url,
                                                 'location_note': c.location_note}),
            'propose_form': ProposeForm(),
            'cancel_form': CancelForm(),
            'details_form': StaffDetailsForm(instance=c),
            'can_confirm': bool(c.requested_start) and c.status in (
                Consultation.Status.REQUESTED, Consultation.Status.CONFIRMED),
            'is_active': c.status in Consultation.ACTIVE,
            'events': c.events.all(),
        })
        return context


class ConsultationCreateView(LoginRequiredMixin, CreateView):
    model = Consultation
    form_class = ConsultationForm
    template_name = 'consultations/consultation_form.html'
    success_url = reverse_lazy('consultations:consultation_list')

    def get_initial(self):
        initial = super().get_initial()
        contact_pk = self.request.GET.get('contact')
        if contact_pk:
            initial['contact'] = contact_pk
        return initial

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        contact_pk = self.request.GET.get('contact')
        if contact_pk:
            context['selected_contact'] = get_object_or_404(Contact, pk=contact_pk)
        return context

    def form_valid(self, form):
        response = super().form_valid(form)
        ConsultationEvent.objects.create(
            consultation=self.object, kind=ConsultationEvent.Kind.CONFIRMED,
            actor=Consultation.Actor.OFFICE, staff_user=self.request.user,
            starts_at=self.object.starts_at)
        messages.success(self.request, 'Consultation booked successfully.')
        return response


class ConsultationUpdateView(LoginRequiredMixin, UpdateView):
    model = Consultation
    form_class = ConsultationForm
    template_name = 'consultations/consultation_form.html'

    def get_success_url(self):
        return reverse('consultations:consultation_detail', args=[self.object.pk])

    def form_valid(self, form):
        messages.success(self.request, 'Consultation updated successfully.')
        return super().form_valid(form)


def _back(pk):
    return redirect('consultations:consultation_detail', pk=pk)


@login_required
@require_POST
def consultation_action(request, pk, action):
    """confirm · propose · decline · cancel · complete · details."""
    consultation = get_object_or_404(Consultation, pk=pk)
    try:
        if action == 'confirm':
            form = ConfirmForm(request.POST)
            if not form.is_valid():
                messages.error(request, 'Check the video link.')
                return _back(pk)
            services.office_confirm(
                consultation, request.user,
                meeting_url=form.cleaned_data['meeting_url'],
                location_note=form.cleaned_data['location_note'])
            messages.success(request, 'Confirmed. The member has been told.')
        elif action == 'propose':
            form = ProposeForm(request.POST)
            if not form.is_valid():
                messages.error(request, 'Pick the new time.')
                return _back(pk)
            services.office_propose(
                consultation, request.user, form.cleaned_data['starts_at'],
                note=form.cleaned_data['note'], answer_by=form.cleaned_data['answer_by'])
            messages.success(request, 'New time suggested. The member will be asked to accept it.')
        elif action == 'decline':
            services.office_decline_change(consultation, request.user)
            messages.success(request, 'The current time stands. The member has been told.')
        elif action == 'cancel':
            form = CancelForm(request.POST)
            form.is_valid()
            services.office_cancel(consultation, request.user, form.cleaned_data.get('note', ''))
            messages.success(request, 'Cancelled. The member has been told.')
        elif action == 'complete':
            services.office_complete(consultation, request.user)
            messages.success(request, f'Consultation #{pk} marked complete.')
        elif action == 'details':
            form = StaffDetailsForm(request.POST, instance=consultation)
            if form.is_valid():
                form.save()
                messages.success(request, 'Saved.')
            else:
                messages.error(request, 'Check the details.')
        else:
            messages.error(request, 'Unknown action.')
    except services.ConsultationError as err:
        messages.error(request, err.message)
    return _back(pk)


@login_required
def mark_complete(request, pk):
    consultation = get_object_or_404(Consultation, pk=pk)
    services.office_complete(consultation, request.user)
    messages.success(request, f'Consultation #{pk} marked complete.')
    return redirect('consultations:consultation_list')


@login_required
def delete_consultation(request, pk):
    consultation = get_object_or_404(Consultation, pk=pk)
    name = consultation.contact.full_name
    consultation.delete()
    messages.success(request, f'Consultation with {name} deleted.')
    return redirect('consultations:consultation_list')

