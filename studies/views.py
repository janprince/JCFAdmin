from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin
from django.db.models import Q
from django.http import FileResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse_lazy
from django.views.decorators.http import require_POST
from django.views.generic import CreateView, ListView, UpdateView
from rest_framework.throttling import AnonRateThrottle

from . import certificates
from .forms import (EnrolmentForm, MentorshipForm, MilestoneForm,
                    PracticeAssignmentForm)
from .models import (Certificate, Enrolment, Mentorship, Milestone,
                     PracticeAssignment)


class StudiesListView(LoginRequiredMixin, ListView):
    """One dashboard page for the whole student domain."""

    model = Enrolment
    template_name = 'studies/studies_list.html'
    context_object_name = 'enrolments'

    def get_queryset(self):
        return Enrolment.objects.select_related(
            'contact', 'program', 'series')

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['assignments'] = PracticeAssignment.objects.select_related(
            'contact', 'practice')[:50]
        ctx['milestones'] = Milestone.objects.select_related('program')
        ctx['mentorships'] = Mentorship.objects.select_related(
            'student', 'mentor__contact')
        return ctx


class _Create(LoginRequiredMixin, CreateView):
    template_name = 'studies/studies_form.html'
    success_url = reverse_lazy('studies:studies_list')

    def form_valid(self, form):
        messages.success(self.request, 'Saved.')
        return super().form_valid(form)


class _Update(LoginRequiredMixin, UpdateView):
    template_name = 'studies/studies_form.html'
    success_url = reverse_lazy('studies:studies_list')

    def form_valid(self, form):
        messages.success(self.request, 'Updated.')
        return super().form_valid(form)


class EnrolmentCreateView(_Create):
    model = Enrolment
    form_class = EnrolmentForm


class EnrolmentUpdateView(_Update):
    model = Enrolment
    form_class = EnrolmentForm


class AssignmentCreateView(_Create):
    model = PracticeAssignment
    form_class = PracticeAssignmentForm


class AssignmentUpdateView(_Update):
    model = PracticeAssignment
    form_class = PracticeAssignmentForm


class MilestoneCreateView(_Create):
    model = Milestone
    form_class = MilestoneForm


class MilestoneUpdateView(_Update):
    model = Milestone
    form_class = MilestoneForm


class MentorshipCreateView(_Create):
    model = Mentorship
    form_class = MentorshipForm


class MentorshipUpdateView(_Update):
    model = Mentorship
    form_class = MentorshipForm


# ---------------------------------------------------------------------------
# Certificates (Practice 6.19–6.22, D-168, D-192)
# ---------------------------------------------------------------------------

class CertificateListView(LoginRequiredMixin, ListView):
    """Every certificate issued, newest first; search by ID, name or
    title; filter valid / revoked. Revoke and restore from the row."""

    model = Certificate
    template_name = 'studies/certificate_list.html'
    context_object_name = 'certificates'
    paginate_by = 30

    def get_queryset(self):
        qs = Certificate.objects.select_related('contact', 'revoked_by')
        q = (self.request.GET.get('q') or '').strip()
        if q:
            qs = qs.filter(Q(code__icontains=q) | Q(holder_name__icontains=q)
                           | Q(contact__full_name__icontains=q)
                           | Q(title__icontains=q))
        status = self.request.GET.get('status')
        if status == 'valid':
            qs = qs.filter(revoked_at__isnull=True)
        elif status == 'revoked':
            qs = qs.filter(revoked_at__isnull=False)
        kind = self.request.GET.get('kind')
        if kind in Certificate.Kind.values:
            qs = qs.filter(kind=kind)
        return qs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['search_query'] = self.request.GET.get('q', '')
        ctx['status_filter'] = self.request.GET.get('status', '')
        ctx['kind_filter'] = self.request.GET.get('kind', '')
        ctx['verify_base'] = settings.CERTIFICATE_VERIFY_BASE_URL
        return ctx


def _back_to_certificates(request):
    target = request.POST.get('next') or ''
    if target.startswith('/students/certificates/'):
        return redirect(target)
    return redirect('studies:certificate_list')


@login_required
@require_POST
def certificate_revoke(request, pk):
    certificate = get_object_or_404(Certificate, pk=pk)
    certificates.revoke(certificate, request.POST.get('reason', ''),
                        request.user)
    messages.success(request, f'Certificate {certificate.code} revoked.')
    return _back_to_certificates(request)


@login_required
@require_POST
def certificate_restore(request, pk):
    certificate = get_object_or_404(Certificate, pk=pk)
    certificates.restore(certificate)
    messages.success(request, f'Certificate {certificate.code} restored.')
    return _back_to_certificates(request)


@login_required
@require_POST
def certificate_refresh_name(request, pk):
    """Takes the holder's name from the contact record again (after a
    correction) and makes a new PDF revision."""
    certificate = get_object_or_404(Certificate, pk=pk)
    certificates.reissue_snapshot(certificate)
    messages.success(
        request, f'Certificate {certificate.code} now reads '
                 f'"{certificate.holder_name}".')
    return _back_to_certificates(request)


@login_required
def certificate_pdf(request, pk):
    """Staff can download any certificate's PDF, revoked or not."""
    certificate = get_object_or_404(Certificate, pk=pk)
    stored = certificates.pdf_file(certificate)
    return FileResponse(
        stored.storage.open(stored.name, 'rb'),
        content_type='application/pdf', as_attachment=True,
        filename=f'Certificate-{certificate.code}.pdf')


# ---------------------------------------------------------------------------
# Public verification page (D-169) — no sign-in
# ---------------------------------------------------------------------------

class _VerifyThrottle(AnonRateThrottle):
    # Shares the JSON endpoint's rate (D-193).
    scope = 'certificate_verify'


def verify_page(request, code=None):
    """/verify/ and /verify/<code>/: name, title, date and valid/revoked
    only. An unknown ID shows "We couldn't find this certificate" and
    nothing else."""
    if code is not None and not _VerifyThrottle().allow_request(request, None):
        return render(request, 'studies/verify.html',
                      {'state': 'throttled'}, status=429)
    if code is None:
        typed = (request.GET.get('code') or '').strip()
        if typed:
            found = certificates.find_code(typed)
            if found:
                return redirect('certificate_verify_page', code=found)
            return render(request, 'studies/verify.html',
                          {'state': 'not_found', 'typed': typed},
                          status=404)
        return render(request, 'studies/verify.html', {'state': 'form'})
    found = certificates.find_code(code)
    certificate = (Certificate.objects.filter(code=found).first()
                   if found else None)
    if certificate is None:
        return render(request, 'studies/verify.html',
                      {'state': 'not_found', 'typed': code}, status=404)
    if found != code:
        return redirect('certificate_verify_page', code=found)
    return render(request, 'studies/verify.html', {
        'state': 'revoked' if certificate.is_revoked else 'valid',
        'certificate': certificates.public_json(certificate),
        'issued_at': certificate.issued_at,
    })
