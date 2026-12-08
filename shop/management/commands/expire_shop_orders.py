"""Release the stock of unpaid shop orders whose 30-minute hold ran out
(D-75). Run every 15 minutes from a cron job (e.g. Render cron:
`python manage.py expire_shop_orders`). The API also expires holds lazily
wherever stock is quoted or taken, so a missed run never oversells.
"""
from django.core.management.base import BaseCommand

from shop.services import expire_due_orders


class Command(BaseCommand):
    help = 'Release stock held by unpaid shop orders whose 30-minute hold ran out.'

    def handle(self, *args, **options):
        count = expire_due_orders()
        self.stdout.write(self.style.SUCCESS(f'Expired {count} shop order(s).'))
