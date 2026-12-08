"""Membership numbers are issued when someone becomes a member (D-82).

Runs after the transaction commits, so a rolled-back save never takes a
number, and the counter's lock is never held inside someone else's save.
A new record gets its number quietly; a record that BECOMES a member (or
student, D-314) is also told in the app. The profile and card endpoints
issue a missing number lazily too, so bulk updates are covered.
"""
from django.db import transaction
from django.db.models.signals import post_save, pre_save
from django.dispatch import receiver

from members.models import Contact


@receiver(pre_save, sender=Contact)
def _remember_flags(sender, instance, **kwargs):
    if instance.pk:
        old = Contact.objects.filter(pk=instance.pk).values('is_member', 'is_student').first()
        instance._was_eligible = bool(old and (old['is_member'] or old['is_student']))
    else:
        instance._was_eligible = False


@receiver(post_save, sender=Contact)
def _issue_number(sender, instance, created, raw=False, **kwargs):
    if raw or not (instance.is_member or instance.is_student):
        return
    became = not created and not getattr(instance, '_was_eligible', True)
    if not created and not became:
        return
    contact_id = instance.pk

    def issue():
        from .services import issue_membership_number

        contact = Contact.objects.filter(pk=contact_id).first()
        if contact is not None:
            issue_membership_number(contact, notify_member=became)

    transaction.on_commit(issue)
