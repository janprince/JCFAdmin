"""The office's side of design 20: the profile change queue (approve or
decline each change, with a reason), photo review, membership numbers and
the card's QR (revoke / reissue), and the page a staff phone opens when it
scans a membership QR (D-83).

Open to signed-in staff, like the Contacts pages.
"""
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views import View
from django.views.decorators.http import require_POST
from django.views.generic import ListView

from members.models import Contact

from . import services
from .models import MemberProfile, ProfileChangeRequest
from .storage import private_photo_storage

FIELD_LABELS = {
    'full_name': 'Full name', 'gender': 'Gender', 'date_of_birth': 'Date of birth',
    'profession': 'Profession', 'residence': 'Where they live', 'hometown': 'Hometown',
    'country': 'Country', 'phone': 'Phone', 'telephone': 'Other phone',
    'email': 'Sign-in email (code confirmed)', 'centre': 'Preferred centre',
    'photo': 'Profile photo',
}


class ChangeQueueView(LoginRequiredMixin, ListView):
    template_name = 'profiles/change_queue.html'
    context_object_name = 'requests'
    paginate_by = 30

    def get_queryset(self):
        status = self.request.GET.get('status', 'pending')
        qs = ProfileChangeRequest.objects.select_related('contact', 'reviewed_by')
        if status in ProfileChangeRequest.Status.values:
            qs = qs.filter(status=status)
        return qs.order_by('created_at' if status == 'pending' else '-created_at')

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['status'] = self.request.GET.get('status', 'pending')
        ctx['statuses'] = ProfileChangeRequest.Status.choices
        ctx['field_labels'] = FIELD_LABELS
        return ctx


def _rows(change_request):
    contact = change_request.contact
    rows = []
    for item in change_request.changes:
        field = item['field']
        now = services.current_value(contact, field)
        rows.append({
            **item,
            'label': FIELD_LABELS.get(field, field),
            'before_text': item.get('before_label', item.get('before')) or '—',
            'after_text': item.get('after_label', item.get('after')) or '—',
            # The record moved since the member asked: worth a look.
            'stale': item.get('status') == 'pending' and now != item.get('before'),
        })
    return rows


class ChangeReviewView(LoginRequiredMixin, View):
    template_name = 'profiles/change_review.html'

    def get(self, request, pk):
        row = get_object_or_404(ProfileChangeRequest.objects.select_related('contact'), pk=pk)
        return render(request, self.template_name, {'req': row, 'rows': _rows(row)})

    def post(self, request, pk):
        row = get_object_or_404(ProfileChangeRequest, pk=pk)
        decisions = {}
        for item in row.changes:
            field = item['field']
            action = request.POST.get(f'action_{field}')
            if action in ('approve', 'decline'):
                reason = request.POST.get(f'reason_{field}', '')
                if action == 'decline' and not reason.strip():
                    messages.error(request, f'Give the member a reason for declining "{FIELD_LABELS.get(field, field)}".')
                    return redirect('profiles:change_review', pk=pk)
                decisions[field] = (action, reason)
        try:
            services.review(row, decisions, request.user)
        except services.ReviewError as error:
            messages.error(request, str(error))
            return redirect('profiles:change_review', pk=pk)
        messages.success(request, 'Saved. The member has been told in the app.')
        return redirect('profiles:change_queue')


def _stream(file_field):
    if not file_field:
        raise Http404
    try:
        handle = private_photo_storage.open(file_field.name, 'rb')
    except Exception:
        raise Http404
    response = FileResponse(handle, content_type='image/jpeg')
    response['Cache-Control'] = 'private, no-store'
    return response


@login_required
def request_photo(request, pk):
    return _stream(get_object_or_404(ProfileChangeRequest, pk=pk).photo)


@login_required
def contact_photo(request, contact_pk):
    return _stream(get_object_or_404(MemberProfile, contact_id=contact_pk).photo)


@login_required
@require_POST
def card_action(request, contact_pk):
    contact = get_object_or_404(Contact, pk=contact_pk)
    action = request.POST.get('action')
    profile = services.profile_of(contact)
    if action == 'issue_number':
        number = services.issue_membership_number(contact)
        if number:
            messages.success(request, f'Membership number {number}.')
        else:
            messages.error(request, 'Only members and students get a membership number.')
    elif action == 'revoke_card':
        profile.card_revoked = True
        profile.save(update_fields=['card_revoked', 'updated_at'])
        messages.success(request, 'The card QR no longer works. Reissue to give a new one.')
    elif action == 'reissue_card':
        profile.rotate_card_key()
        messages.success(request, 'New card QR issued; the old one no longer works.')
    elif action == 'remove_photo':
        services.remove_photo(contact)
        messages.success(request, 'Photo removed.')
    return redirect(reverse('members:contact_detail', args=[contact.pk]))


@login_required
def card_verify(request, code):
    """What a staff phone sees after scanning a membership QR (D-83).

    Name, photo and the status as it is NOW (checked at scan time). No
    phone, email or other details. Not signed in → the login page.
    """
    profile, reason = services.verify_card_code(code)
    ctx = {'reason': reason}
    if profile is not None:
        contact = profile.contact
        ctx.update({
            'profile': profile,
            'contact': contact,
            'active': bool(contact.is_active and (contact.is_member or contact.is_student)),
        })
    return render(request, 'profiles/card_verify.html', ctx)
