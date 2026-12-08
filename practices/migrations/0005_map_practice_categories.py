"""Moves practices onto the design's four categories (D-162).

    breathing  -> breath
    morning    -> meditation
    reflection -> meditation
    general    -> meditation

Body and sleep are new, so nothing old maps to them; staff re-file any
practice that belongs there. The reverse is best effort: breath goes back
to breathing and everything else to general.
"""
from django.db import migrations

FORWARD = {
    'breathing': 'breath',
    'morning': 'meditation',
    'reflection': 'meditation',
    'general': 'meditation',
}

BACKWARD = {
    'breath': 'breathing',
    'meditation': 'general',
    'body': 'general',
    'sleep': 'general',
}


def _remap(mapping):
    def run(apps, schema_editor):
        Practice = apps.get_model('practices', 'Practice')
        for old, new in mapping.items():
            Practice.objects.filter(category=old).update(category=new)
    return run


class Migration(migrations.Migration):

    dependencies = [
        ('practices', '0004_practice_guide_practice_languages_practice_level_and_more'),
    ]

    operations = [
        migrations.RunPython(_remap(FORWARD), _remap(BACKWARD)),
    ]
