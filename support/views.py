"""The office's side of designs 21–22: the problem-report queue (reply and
status), the data-rights queue (exports and account deletions, due in 30
days), the FAQ and the support settings.

Open to signed-in staff, like the Contacts pages.
"""
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse, reverse_lazy
from django.views import View
from django.views.generic import CreateView, DeleteView, ListView, UpdateView

from profiles.storage import private_photo_storage

from . import services
from .forms import FaqEntryForm, ProblemReplyForm, SupportSettingsForm
from .models import (AccountDeletionRequest, DataExportRequest, FaqEntry,
                     ProblemReport, SupportSettings)

OPEN = 'open'


# --- Problem reports --------------------------------------------------------------

class ProblemListView(LoginRequiredMixin, ListView):
    template_name = 'support/problem_list.html'
    context_object_name = 'reports'
    paginate_by = 30

    def status(self):
        value = self.request.GET.get('status', OPEN)
        return value if value in ProblemReport.Status.values or value == 'all' else OPEN

    def get_queryset(self):
        qs = ProblemReport.objects.select_related('contact')
        status = self.status()
        if status != 'all':
            qs = qs.filter(status=status)
        return qs.order_by('created_at' if status == OPEN else '-created_at')

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['status'] = self.status()
        ctx['statuses'] = [*ProblemReport.Status.choices, ('all', 'All')]
        return ctx


class ProblemDetailView(LoginRequiredMixin, View):
    template_name = 'support/problem_detail.html'

    def get(self, request, pk):
        report = get_object_or_404(ProblemReport.objects.select_related('contact', 'replied_by'), pk=pk)
        form = ProblemReplyForm(initial={'reply': report.staff_reply, 'status': report.status})
        return render(request, self.template_name, {'report': report, 'form': form})

    def post(self, request, pk):
        report = get_object_or_404(ProblemReport.objects.select_related('contact'), pk=pk)
        form = ProblemReplyForm(request.POST)
        if not form.is_valid():
            return render(request, self.template_name, {'report': report, 'form': form})
        replied = services.reply_to_report(
            report, form.cleaned_data['reply'], form.cleaned_data['status'], request.user)
        if replied and report.contact_id:
            messages.success(request, 'Saved. The member has been told in the app.')
        elif replied:
            messages.success(request, 'Saved. This report came from a guest, so no one is notified.')
        else:
            messages.success(request, 'Saved.')
        return redirect('support:problem_detail', pk=pk)


@login_required
def problem_screenshot(request, pk):
    report = get_object_or_404(ProblemReport, pk=pk)
    if not report.screenshot:
        raise Http404
    try:
        handle = private_photo_storage.open(report.screenshot.name, 'rb')
    except Exception:
        raise Http404
    response = FileResponse(handle, content_type='image/jpeg')
    response['Cache-Control'] = 'private, no-store'
    return response


# --- Data-rights requests ---------------------------------------------------------

KINDS = {
    'exports': (DataExportRequest, 'Data exports'),
    'deletions': (AccountDeletionRequest, 'Account deletions'),
}


def _kind(value):
    if value not in KINDS:
        raise Http404
    return KINDS[value][0]


class RequestListView(LoginRequiredMixin, ListView):
    template_name = 'support/request_list.html'
    context_object_name = 'rows'
    paginate_by = 30

    def tab(self):
        value = self.request.GET.get('tab', 'exports')
        return value if value in KINDS else 'exports'

    def status(self):
        value = self.request.GET.get('status', OPEN)
        model = KINDS[self.tab()][0]
        return value if value in model.Status.values or value == 'all' else OPEN

    def get_queryset(self):
        model = KINDS[self.tab()][0]
        qs = model.objects.select_related('contact', 'handled_by')
        status = self.status()
        if status == OPEN:
            return qs.filter(status__in=model.OPEN_STATUSES).order_by('created_at')
        if status != 'all':
            qs = qs.filter(status=status)
        return qs.order_by('-created_at')

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        model = KINDS[self.tab()][0]
        ctx.update({
            'tab': self.tab(),
            'tabs': [(key, label) for key, (_m, label) in KINDS.items()],
            'status': self.status(),
            'statuses': [(OPEN, 'Open'), *model.Status.choices, ('all', 'All')],
            'open_counts': {
                key: m.objects.filter(status__in=m.OPEN_STATUSES).count()
                for key, (m, _label) in KINDS.items()
            },
        })
        return ctx


class RequestDetailView(LoginRequiredMixin, View):
    template_name = 'support/request_detail.html'

    def get(self, request, kind, pk):
        model = _kind(kind)
        row = get_object_or_404(model.objects.select_related('contact', 'handled_by'), pk=pk)
        return render(request, self.template_name, {
            'row': row, 'kind': kind, 'kind_label': KINDS[kind][1],
            'is_deletion': model is AccountDeletionRequest,
        })

    def post(self, request, kind, pk):
        model = _kind(kind)
        row = get_object_or_404(model.objects.select_related('contact'), pk=pk)
        action = request.POST.get('action', '')
        note = request.POST.get('note', '')
        setter = (services.set_deletion_status if model is AccountDeletionRequest
                  else services.set_export_status)
        try:
            setter(row, action, request.user, note)
        except services.SupportRefused as error:
            messages.error(request, {
                'note_required': 'Give the member a reason for declining.',
                'not_open': 'This request is already closed.',
            }.get(error.code, 'That action is not available.'))
            return redirect('support:request_detail', kind=kind, pk=pk)
        if model is AccountDeletionRequest and action == 'completed':
            messages.success(request, 'App account closed: signed out everywhere and photo removed. '
                                      'Now archive or anonymise the contact record per policy.')
        else:
            messages.success(request, 'Saved.')
        return redirect(reverse('support:request_list') + f'?tab={kind}')


# --- FAQ --------------------------------------------------------------------------

class FaqListView(LoginRequiredMixin, ListView):
    template_name = 'support/faq_list.html'
    context_object_name = 'entries'
    paginate_by = 50

    def get_queryset(self):
        qs = FaqEntry.objects.all()
        language = self.request.GET.get('language', '').strip()
        category = self.request.GET.get('category', '').strip()
        if language:
            qs = qs.filter(language=language)
        if category in FaqEntry.Category.values:
            qs = qs.filter(category=category)
        return qs.order_by('language', 'category', 'order', 'id')

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['languages'] = (FaqEntry.objects.order_by('language')
                            .values_list('language', flat=True).distinct())
        ctx['categories'] = FaqEntry.Category.choices
        ctx['language'] = self.request.GET.get('language', '')
        ctx['category'] = self.request.GET.get('category', '')
        return ctx


class FaqCreateView(LoginRequiredMixin, CreateView):
    model = FaqEntry
    form_class = FaqEntryForm
    template_name = 'support/faq_form.html'
    success_url = reverse_lazy('support:faq_list')

    def form_valid(self, form):
        messages.success(self.request, 'Question added.')
        return super().form_valid(form)


class FaqUpdateView(LoginRequiredMixin, UpdateView):
    model = FaqEntry
    form_class = FaqEntryForm
    template_name = 'support/faq_form.html'
    success_url = reverse_lazy('support:faq_list')

    def form_valid(self, form):
        messages.success(self.request, 'Question saved.')
        return super().form_valid(form)


class FaqDeleteView(LoginRequiredMixin, DeleteView):
    model = FaqEntry
    template_name = 'support/faq_confirm_delete.html'
    success_url = reverse_lazy('support:faq_list')

    def form_valid(self, form):
        messages.success(self.request, 'Question deleted.')
        return super().form_valid(form)


# --- Settings ---------------------------------------------------------------------

class SettingsView(LoginRequiredMixin, View):
    template_name = 'support/settings_form.html'

    def get(self, request):
        return render(request, self.template_name,
                      {'form': SupportSettingsForm(instance=SupportSettings.load())})

    def post(self, request):
        form = SupportSettingsForm(request.POST, instance=SupportSettings.load())
        if not form.is_valid():
            return render(request, self.template_name, {'form': form})
        form.save()
        messages.success(request, 'Support settings saved. The app shows them at once.')
        return redirect('support:settings')
