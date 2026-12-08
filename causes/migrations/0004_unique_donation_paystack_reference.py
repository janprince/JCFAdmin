from django.db import migrations, models
from django.db.models import Count


def refuse_if_duplicates(apps, schema_editor):
    """Stop, rather than guess, if a Paystack payment was recorded twice.

    Which copy to keep is a finance decision (they may differ in cause or
    member), so this migration never deletes anything. Run
    `python manage.py audit_paystack_donations` to list them, resolve them in
    the admin, then migrate again.
    """
    Donation = apps.get_model('causes', 'Donation')
    duplicates = list(
        Donation.objects.using(schema_editor.connection.alias)
        .exclude(paystack_reference='')
        .values('paystack_reference')
        .annotate(n=Count('id'))
        .filter(n__gt=1)
        .values_list('paystack_reference', flat=True)[:20]
    )
    if duplicates:
        raise RuntimeError(
            'Cannot add the unique Paystack reference rule: these references are '
            'recorded on more than one donation: ' + ', '.join(duplicates) +
            '. Run `python manage.py audit_paystack_donations`, resolve them, '
            'then migrate again.'
        )


class Migration(migrations.Migration):

    dependencies = [
        ('causes', '0003_donation_contact'),
    ]

    operations = [
        migrations.RunPython(refuse_if_duplicates, migrations.RunPython.noop),
        migrations.AddConstraint(
            model_name='donation',
            constraint=models.UniqueConstraint(
                condition=models.Q(('paystack_reference', ''), _negated=True),
                fields=('paystack_reference',),
                name='unique_donation_paystack_reference',
            ),
        ),
    ]
