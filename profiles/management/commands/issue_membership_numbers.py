"""Give every member and student on record a membership number (D-82).

New members get one automatically; run this once on each database for the
people already on record. Quiet: no notifications. Safe to run again.
"""
from django.core.management.base import BaseCommand
from django.db.models import Q

from members.models import Contact
from profiles.services import issue_membership_number


class Command(BaseCommand):
    help = 'Issue JCF-M-##### numbers to members and students who have none.'

    def handle(self, *args, **options):
        qs = (Contact.objects.filter(Q(is_member=True) | Q(is_student=True))
              .filter(Q(app_profile__isnull=True) | Q(app_profile__membership_number__isnull=True))
              .order_by('created_at', 'pk'))
        count = 0
        for contact in qs.iterator():
            if issue_membership_number(contact, notify_member=False):
                count += 1
        self.stdout.write(self.style.SUCCESS(f'Issued {count} membership numbers.'))
