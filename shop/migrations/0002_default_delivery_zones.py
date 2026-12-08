"""The delivery zones of D-26: Accra and Tema (Greater Accra) GHS 25, Kumasi
(Ashanti) GHS 40, 2–3 working days. Editable in the dashboard."""
from decimal import Decimal

from django.db import migrations

ZONES = [
    ('Accra and Tema', 'Greater Accra', Decimal('25.00'), 2, 3, 1),
    ('Kumasi', 'Ashanti', Decimal('40.00'), 2, 3, 2),
]


def add(apps, schema_editor):
    DeliveryZone = apps.get_model('shop', 'DeliveryZone')
    for name, region, fee, low, high, order in ZONES:
        DeliveryZone.objects.get_or_create(
            region=region, defaults={'name': name, 'fee': fee, 'min_days': low, 'max_days': high,
                                     'order': order})


def remove(apps, schema_editor):
    apps.get_model('shop', 'DeliveryZone').objects.filter(region__in=[z[1] for z in ZONES]).delete()


class Migration(migrations.Migration):
    dependencies = [('shop', '0001_initial')]
    operations = [migrations.RunPython(add, remove)]
