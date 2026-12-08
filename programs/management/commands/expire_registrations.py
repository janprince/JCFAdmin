"""Expire unpaid registrations whose 24-hour hold has run out (D-15).

Releases their seats and rooms. Safe to run often (e.g. every 15 minutes
from a cron job); the API also expires holds lazily wherever seats or rooms
are read or taken, so a missed run never overbooks.
"""
from django.core.management.base import BaseCommand

from programs.services import expire_due_registrations


class Command(BaseCommand):
    help = 'Expire unpaid programme registrations whose hold has run out.'

    def handle(self, *args, **options):
        count = expire_due_registrations()
        self.stdout.write(self.style.SUCCESS(f'Expired {count} registration(s).'))
