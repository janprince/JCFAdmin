"""The working-assumption monthly plans (D-67: Friend 50, Partner 200,
Pillar 500), editable in the dashboard under Giving plans."""
from django.db import migrations

PLANS = [
    ('Friend', '50.00', 'Keeps one centre’s lights and water on for a week', 1, False),
    ('Partner', '200.00', 'Feeds the retreat kitchen for a day', 2, True),
    ('Pillar', '500.00', 'Supports a full month of live streaming', 3, False),
]


def add_plans(apps, schema_editor):
    GivingPlan = apps.get_model('causes', 'GivingPlan')
    if GivingPlan.objects.exists():
        return
    for name, amount, description, order, highlighted in PLANS:
        GivingPlan.objects.create(name=name, amount=amount, description=description,
                                  order=order, is_highlighted=highlighted)


class Migration(migrations.Migration):

    dependencies = [
        ('causes', '0006_giving_section_18'),
    ]

    operations = [
        migrations.RunPython(add_plans, migrations.RunPython.noop),
    ]
