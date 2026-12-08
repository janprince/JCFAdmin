"""Staff pages for app volunteering (design 16) and testimony moderation
(design 17): shifts and sign-ups, hours confirmation, the testimony queue.
"""
from datetime import timedelta

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from . import testimonies, volunteering
from .forms import VolunteerShiftForm
from .models import (ServiceHours, Testimonial, VolunteerOpportunity,
                     VolunteerShift, VolunteerSignup)
from .testimonies import TestimonyError
from .volunteering import VolunteerError


# ---------------------------------------------------------------------------
# Volunteering
# ---------------------------------------------------------------------------

@login_required
def volunteer_shifts(request, pk):
    opportunity = get_object_or_404(VolunteerOpportunity, pk=pk)
    form = VolunteerShiftForm(request.POST or None)
    if request.method == 'POST':
        if form.is_valid():
            shift = form.save(commit=False)
            shift.opportunity = opportunity
            shift.save()
            messages.success(request, 'Shift added.')
            return redirect('website:volunteer_shifts', pk=pk)
        messages.warning(request, 'Please correct the shift details.')
    since = timezone.now() - timedelta(days=30)
    shifts = (opportunity.shifts.filter(starts_at__gte=since)
              .prefetch_related('signups__contact').order_by('starts_at'))
    return render(request, 'website/volunteer_shifts.html', {
        'opportunity': opportunity, 'shifts': shifts, 'form': form,
        'now': timezone.now(),
    })


@login_required
def volunteer_shift_edit(request, pk):
    shift = get_object_or_404(VolunteerShift.objects.select_related('opportunity'), pk=pk)
    form = VolunteerShiftForm(request.POST or None, instance=shift)
    if request.method == 'POST' and form.is_valid():
        changed = bool(set(form.changed_data) & {'starts_at', 'ends_at', 'meeting_point', 'transport_note'})
        form.save()
        if changed:
            volunteering.notify_shift_changed(shift)
        messages.success(request, 'Shift updated.' + (' Volunteers were told.' if changed else ''))
        return redirect('website:volunteer_shifts', pk=shift.opportunity_id)
    return render(request, 'website/volunteer_shift_form.html', {'shift': shift, 'form': form})


@login_required
@require_POST
def volunteer_shift_action(request, pk, action):
    shift = get_object_or_404(VolunteerShift, pk=pk)
    if action == 'cancel':
        volunteering.cancel_shift(shift, request.user)
        messages.success(request, 'Shift called off; volunteers were told.')
    elif action == 'complete':
        recorded = volunteering.complete_shift(shift, request.user, request.POST.getlist('absent'))
        messages.success(request, f'Shift marked done; hours recorded for {len(recorded)} volunteer(s).')
    return redirect('website:volunteer_shifts', pk=shift.opportunity_id)


@login_required
@require_POST
def volunteer_signup_action(request, pk, action):
    signup = get_object_or_404(VolunteerSignup.objects.select_related('shift', 'contact'), pk=pk)
    try:
        if action == 'confirm':
            volunteering.confirm(signup, request.user)
            messages.success(request, f'{signup.contact.full_name} confirmed.')
        elif action == 'decline':
            volunteering.decline(signup, request.user)
            messages.success(request, f'{signup.contact.full_name} declined.')
    except VolunteerError as err:
        messages.warning(request, err.message)
    return redirect('website:volunteer_shifts', pk=signup.shift.opportunity_id)


@login_required
def volunteer_hours_queue(request):
    pending = (ServiceHours.objects.filter(status=ServiceHours.Status.PENDING)
               .select_related('contact', 'opportunity').order_by('date'))
    recent = (ServiceHours.objects.exclude(status=ServiceHours.Status.PENDING)
              .select_related('contact', 'decided_by').order_by('-decided_at')[:30])
    return render(request, 'website/volunteer_hours.html', {'pending': pending, 'recent': recent})


@login_required
@require_POST
def volunteer_hours_action(request, pk, action):
    entry = get_object_or_404(ServiceHours, pk=pk)
    volunteering.decide_hours(entry, request.user, approve=(action == 'confirm'))
    messages.success(request, 'Hours confirmed.' if action == 'confirm' else 'Hours not confirmed.')
    return redirect('website:volunteer_hours')


# ---------------------------------------------------------------------------
# Testimonies
# ---------------------------------------------------------------------------

QUEUE_FILTERS = {
    'waiting': Q(status__in=[Testimonial.Status.SUBMITTED, Testimonial.Status.IN_REVIEW]),
    'writer': Q(status=Testimonial.Status.CHANGES_SUGGESTED),
    'published': Q(status=Testimonial.Status.PUBLISHED),
    'closed': Q(status__in=[Testimonial.Status.DECLINED, Testimonial.Status.WITHDRAWN]),
}


@login_required
def testimony_queue(request):
    app = Testimonial.objects.filter(source=Testimonial.Source.APP)
    tab = request.GET.get('tab', 'waiting')
    if tab not in QUEUE_FILTERS:
        tab = 'waiting'
    counts = app.aggregate(**{k: Count('id', filter=v) for k, v in QUEUE_FILTERS.items()})
    rows = app.filter(QUEUE_FILTERS[tab]).select_related('contact', 'centre').order_by('created_at')
    return render(request, 'website/testimony_queue.html', {
        'rows': rows, 'tab': tab, 'counts': counts,
    })


@login_required
def testimony_review(request, pk):
    t = get_object_or_404(Testimonial.objects.select_related('contact', 'centre'),
                          pk=pk, source=Testimonial.Source.APP)
    if request.method == 'GET':
        testimonies.start_review(t, request.user)
    else:
        action = request.POST.get('action')
        try:
            if action == 'suggest':
                testimonies.suggest_edit(t, request.user, request.POST.get('suggested', ''),
                                         request.POST.get('note', ''))
                messages.success(request, 'Suggestion sent; the writer decides before it goes live.')
            elif action == 'publish':
                testimonies.publish(t, request.user, health_note=bool(request.POST.get('health_note')))
                messages.success(request, 'Published in the app.')
            elif action == 'decline':
                testimonies.decline(t, request.user, request.POST.get('reason', ''))
                messages.success(request, 'Declined; the writer was told.')
            elif action == 'unpublish':
                testimonies.withdraw(t)
                messages.success(request, 'Taken down.')
            return redirect('website:testimony_queue')
        except TestimonyError as err:
            messages.warning(request, err.message)
    return render(request, 'website/testimony_review.html', {'t': t})
