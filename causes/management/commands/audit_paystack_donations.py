"""List Paystack donations that need a finance decision. Read-only."""
from django.core.management.base import BaseCommand
from django.db.models import Count

from causes.models import Donation
from programs.models import Registration


class Command(BaseCommand):
    help = (
        'List Paystack references recorded on more than one donation, and '
        'donations whose reference belongs to a programme registration. '
        'Changes nothing.'
    )

    def handle(self, *args, **options):
        duplicates = (
            Donation.objects.exclude(paystack_reference='')
            .values('paystack_reference')
            .annotate(n=Count('id'))
            .filter(n__gt=1)
            .order_by('paystack_reference')
        )
        self.stdout.write(self.style.MIGRATE_HEADING('Recorded more than once'))
        if not duplicates:
            self.stdout.write('  none')
        for row in duplicates:
            self.stdout.write(f"  {row['paystack_reference']} ({row['n']} donations)")
            for d in Donation.objects.filter(paystack_reference=row['paystack_reference']).order_by('id'):
                self.stdout.write(
                    f'    #{d.id} {d.currency} {d.amount} · {d.donor_name} · '
                    f'cause={d.cause_id or "general"} · contact={d.contact_id or "-"} · {d.donated_at:%Y-%m-%d %H:%M}'
                )

        registration_refs = dict(
            Registration.objects.exclude(paystack_reference='')
            .values_list('paystack_reference', 'reference')
        )
        misfiled = Donation.objects.filter(paystack_reference__in=registration_refs).order_by('id')
        self.stdout.write(self.style.MIGRATE_HEADING('Registration payments recorded as donations'))
        if not misfiled:
            self.stdout.write('  none')
        for d in misfiled:
            self.stdout.write(
                f'  #{d.id} {d.currency} {d.amount} · {d.paystack_reference} '
                f'is registration {registration_refs[d.paystack_reference]}'
            )
        self.stdout.write(
            'Registrations paid through the webhook before this fix may not have their '
            'Paystack reference stored, so check webhook donations with no cause against '
            'pending registrations of the same amount.'
        )
