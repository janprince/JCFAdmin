from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.db.models import Sum
from django.urls import reverse_lazy
from django.views.generic import ListView, CreateView, UpdateView, DetailView, DeleteView

from django.shortcuts import get_object_or_404, redirect
from django.utils import timezone
from django.views.decorators.http import require_POST
from django.contrib.auth.decorators import login_required

from . import receipts
from .forms import CauseForm, CauseUpdateForm, DonationForm, GivingPlanForm
from .models import Cause, CauseUpdate, Donation, CauseCategory, GivingPlan, MonthlyGift


# ---------------------------------------------------------------------------
# Cause views
# ---------------------------------------------------------------------------

class CauseListView(LoginRequiredMixin, ListView):
    model = Cause
    template_name = 'causes/cause_list.html'
    context_object_name = 'causes'
    paginate_by = 20

    def get_queryset(self):
        qs = Cause.objects.select_related('category').order_by('-id')
        q = self.request.GET.get('q')
        if q:
            qs = qs.filter(title__icontains=q)
        category = self.request.GET.get('category')
        if category:
            qs = qs.filter(category_id=category)
        cause_type = self.request.GET.get('type')
        if cause_type in ('specific', 'ongoing'):
            qs = qs.filter(type=cause_type)
        status = self.request.GET.get('status')
        if status == 'active':
            qs = qs.filter(is_active=True)
        elif status == 'inactive':
            qs = qs.filter(is_active=False)
        return qs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['search_query'] = self.request.GET.get('q', '')
        context['selected_category'] = self.request.GET.get('category', '')
        context['selected_type'] = self.request.GET.get('type', '')
        context['selected_status'] = self.request.GET.get('status', '')
        context['categories'] = CauseCategory.objects.all()
        return context


class CauseCreateView(LoginRequiredMixin, CreateView):
    model = Cause
    form_class = CauseForm
    template_name = 'causes/cause_form.html'
    success_url = reverse_lazy('causes:cause_list')

    def form_valid(self, form):
        messages.success(self.request, 'Cause created successfully.')
        return super().form_valid(form)

    def form_invalid(self, form):
        messages.warning(self.request, 'Please correct the errors below.')
        return super().form_invalid(form)


class CauseUpdateView(LoginRequiredMixin, UpdateView):
    model = Cause
    form_class = CauseForm
    template_name = 'causes/cause_form.html'
    success_url = reverse_lazy('causes:cause_list')

    def form_valid(self, form):
        messages.success(self.request, 'Cause updated successfully.')
        return super().form_valid(form)


class CauseDetailView(LoginRequiredMixin, DetailView):
    model = Cause
    template_name = 'causes/cause_detail.html'
    context_object_name = 'cause'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['donations'] = self.object.donations.all().order_by('-donated_at')
        context['updates'] = self.object.updates.all()
        context['update_form'] = CauseUpdateForm(initial={'posted_at': timezone.localtime().strftime('%Y-%m-%dT%H:%M')})
        context['monthly_partners'] = self.object.monthly_gifts.filter(
            status__in=[MonthlyGift.Status.ACTIVE, MonthlyGift.Status.PAUSED]).count()
        return context


@login_required
@require_POST
def cause_update_add(request, pk):
    """Post a progress note shown as the cause's "Latest update" (18.3)."""
    cause = get_object_or_404(Cause, pk=pk)
    form = CauseUpdateForm(request.POST)
    if form.is_valid():
        update = form.save(commit=False)
        update.cause = cause
        update.save()
        messages.success(request, 'Update posted.')
    else:
        messages.warning(request, 'The update needs some text and a date.')
    return redirect('causes:cause_detail', pk=pk)


@login_required
@require_POST
def cause_update_delete(request, pk, update_pk):
    update = get_object_or_404(CauseUpdate, pk=update_pk, cause_id=pk)
    update.delete()
    messages.success(request, 'Update removed.')
    return redirect('causes:cause_detail', pk=pk)


class CauseDeleteView(LoginRequiredMixin, DeleteView):
    model = Cause
    success_url = reverse_lazy('causes:cause_list')

    def form_valid(self, form):
        messages.success(self.request, f'Cause "{self.object.title}" deleted.')
        return super().form_valid(form)


# ---------------------------------------------------------------------------
# Donation views
# ---------------------------------------------------------------------------

class DonationListView(LoginRequiredMixin, ListView):
    model = Donation
    template_name = 'causes/donation_list.html'
    context_object_name = 'donations'
    paginate_by = 50

    def get_queryset(self):
        qs = Donation.objects.select_related('cause').order_by('-donated_at')
        q = self.request.GET.get('q')
        if q:
            qs = qs.filter(donor_name__icontains=q)
        method = self.request.GET.get('method')
        if method:
            qs = qs.filter(method=method)
        status = self.request.GET.get('status')
        if status:
            qs = qs.filter(status=status)
        cause = self.request.GET.get('cause')
        if cause:
            qs = qs.filter(cause_id=cause)
        return qs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['search_query'] = self.request.GET.get('q', '')
        context['selected_method'] = self.request.GET.get('method', '')
        context['selected_status'] = self.request.GET.get('status', '')
        context['selected_cause'] = self.request.GET.get('cause', '')
        context['causes'] = Cause.objects.all()
        context['method_choices'] = Donation.Method.choices
        context['status_choices'] = Donation.Status.choices

        # Summary stats
        all_donations = Donation.objects.all()
        context['total_donations'] = all_donations.count()
        context['total_amount'] = all_donations.filter(status='completed').aggregate(
            total=Sum('amount'))['total'] or 0
        context['pending_count'] = all_donations.filter(status='pending').count()
        context['completed_count'] = all_donations.filter(status='completed').count()
        return context


class DonationCreateView(LoginRequiredMixin, CreateView):
    model = Donation
    form_class = DonationForm
    template_name = 'causes/donation_form.html'
    success_url = reverse_lazy('causes:donation_list')

    def get_initial(self):
        initial = super().get_initial()
        cause_id = self.request.GET.get('cause')
        if cause_id:
            initial['cause'] = cause_id
        return initial

    def form_valid(self, form):
        messages.success(self.request, 'Donation recorded successfully.')
        response = super().form_valid(form)
        receipts.issue_number(self.object)
        return response

    def form_invalid(self, form):
        messages.warning(self.request, 'Please correct the errors below.')
        return super().form_invalid(form)


class DonationUpdateView(LoginRequiredMixin, UpdateView):
    model = Donation
    form_class = DonationForm
    template_name = 'causes/donation_form.html'
    success_url = reverse_lazy('causes:donation_list')

    def form_valid(self, form):
        messages.success(self.request, 'Donation updated successfully.')
        response = super().form_valid(form)
        receipts.issue_number(self.object)
        return response


class DonationDeleteView(LoginRequiredMixin, DeleteView):
    model = Donation
    success_url = reverse_lazy('causes:donation_list')

    def form_valid(self, form):
        messages.success(self.request, 'Donation deleted.')
        return super().form_valid(form)


# ---------------------------------------------------------------------------
# Monthly partnerships and plans (section 18)
# ---------------------------------------------------------------------------

class MonthlyGiftListView(LoginRequiredMixin, ListView):
    """Every monthly partnership: who, how much, where, the next gift and
    failures to follow up. Members change or stop their own in the app;
    Paystack holds the cards."""

    model = MonthlyGift
    template_name = 'causes/monthly_list.html'
    context_object_name = 'gifts'
    paginate_by = 50

    def get_queryset(self):
        qs = MonthlyGift.objects.select_related('contact', 'cause', 'plan').order_by('-created_at')
        status = self.request.GET.get('status')
        if status in MonthlyGift.Status.values:
            qs = qs.filter(status=status)
        elif status != 'all':
            qs = qs.exclude(status=MonthlyGift.Status.CANCELLED, cancel_reason='not_started')
        q = self.request.GET.get('q')
        if q:
            qs = qs.filter(contact__full_name__icontains=q)
        if self.request.GET.get('failed'):
            qs = qs.filter(failed_count__gt=0)
        return qs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        running = MonthlyGift.objects.filter(status__in=[MonthlyGift.Status.ACTIVE, MonthlyGift.Status.PAUSED])
        context.update({
            'selected_status': self.request.GET.get('status', ''),
            'search_query': self.request.GET.get('q', ''),
            'status_choices': MonthlyGift.Status.choices,
            'active_count': running.filter(status=MonthlyGift.Status.ACTIVE).count(),
            'paused_count': running.filter(status=MonthlyGift.Status.PAUSED).count(),
            'monthly_total': running.filter(status=MonthlyGift.Status.ACTIVE).aggregate(t=Sum('amount'))['t'] or 0,
            'failing_count': running.filter(failed_count__gt=0).count(),
        })
        return context


class GivingPlanListView(LoginRequiredMixin, ListView):
    model = GivingPlan
    template_name = 'causes/plan_list.html'
    context_object_name = 'plans'


class GivingPlanCreateView(LoginRequiredMixin, CreateView):
    model = GivingPlan
    form_class = GivingPlanForm
    template_name = 'causes/plan_form.html'
    success_url = reverse_lazy('causes:plan_list')

    def form_valid(self, form):
        messages.success(self.request, 'Plan saved. The app shows it at once.')
        return super().form_valid(form)


class GivingPlanUpdateView(LoginRequiredMixin, UpdateView):
    model = GivingPlan
    form_class = GivingPlanForm
    template_name = 'causes/plan_form.html'
    success_url = reverse_lazy('causes:plan_list')

    def form_valid(self, form):
        messages.success(self.request, 'Plan saved. Existing partners keep the amount they chose.')
        return super().form_valid(form)
