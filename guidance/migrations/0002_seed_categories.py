"""The six categories the design shows (12.3, D-36). Editable afterwards."""
from django.db import migrations

CATEGORIES = [
    ('My practice', 'Meditation, focus, the path'),
    ('Daily life & work', 'Work, money, decisions'),
    ('Family & relationships', 'Home, marriage, children'),
    ('Health & wellbeing', 'Body, mind, rest'),
    ('Grief & loss', 'Someone or something lost'),
    ('Something else', 'Anything not listed'),
]


def seed(apps, schema_editor):
    Category = apps.get_model('guidance', 'GuidanceCategory')
    if Category.objects.exists():
        return
    for order, (name, description) in enumerate(CATEGORIES):
        Category.objects.create(name=name, description=description, sort_order=order)


def unseed(apps, schema_editor):
    Category = apps.get_model('guidance', 'GuidanceCategory')
    Category.objects.filter(name__in=[n for n, _ in CATEGORIES]).delete()


class Migration(migrations.Migration):
    dependencies = [('guidance', '0001_initial')]
    operations = [migrations.RunPython(seed, unseed)]
