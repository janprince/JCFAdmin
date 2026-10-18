"""Give every is_student contact the approval flag before the app stops
reading is_student.

Ten contacts carry is_student; nine of them already carry is_member, so
this touches one — a contact who would otherwise have been silently
dropped from the approved set when the app stopped reading the second
flag. It is additive: no flag is cleared, and the is_student column stays
for JCFAdmin's own Students page and counts.
"""
from django.db import migrations


def students_become_members(apps, schema_editor):
    apps.get_model('members', 'Contact').objects.filter(
        is_student=True, is_member=False).update(is_member=True)


class Migration(migrations.Migration):

    dependencies = [
        ('members', '0003_contact_centre'),
    ]

    operations = [
        # No reverse: which contacts were member-by-promotion and which
        # were members already is not recoverable, and guessing would
        # strip approval from people who had it on their own.
        migrations.RunPython(students_become_members, migrations.RunPython.noop),
    ]
