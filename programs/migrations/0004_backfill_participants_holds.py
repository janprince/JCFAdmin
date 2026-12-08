"""Bring registrations made before phase 1 into the new rules.

* Participants: one per person in `quantity`. Participant 1 is the booker
  (their contact's name, phone and email — the booker is participant 1 by
  default); the others are "Guest 2", "Guest 3"… until staff or the member
  correct them. Codes are `<reference>-<n>`.
* Rooms: the old code took exactly one room per confirmed registration, and
  `rooms_confirmed` holds that count, so each confirmed registration with a
  tier is recorded as having reserved 1 room (beds_per_room defaults to 1,
  keeping the old meaning). Pending registrations held nothing.
* Holds: a pending registration expires 24 hours after it was made (D-15);
  older ones are expired by the next `expire_registrations` run or the
  first API read. They held no rooms, so nothing is released.
* Receipts are not back-dated: older payments have no receipt number.
"""
from datetime import timedelta

from django.db import migrations


def forwards(apps, schema_editor):
    Registration = apps.get_model('programs', 'Registration')
    Participant = apps.get_model('programs', 'Participant')

    for registration in Registration.objects.select_related('contact', 'program').iterator():
        fields = []
        if registration.status == 'confirmed' and registration.accommodation_tier_id:
            registration.rooms_reserved = 1
            fields.append('rooms_reserved')
        if registration.status == 'pending' and registration.expires_at is None:
            registration.expires_at = registration.created_at + timedelta(hours=24)
            fields.append('expires_at')
        if fields:
            registration.save(update_fields=fields)

        if Participant.objects.filter(registration_id=registration.pk).exists():
            continue
        reference = registration.reference or f'JCF-{registration.program.year}-{registration.pk:05d}'
        contact = registration.contact
        rows = []
        for position in range(1, max(1, registration.quantity) + 1):
            booker = position == 1
            rows.append(Participant(
                registration_id=registration.pk,
                position=position,
                full_name=contact.full_name if booker else f'Guest {position}',
                age_group='adult',
                relationship='self' if booker else '',
                phone=str(contact.phone or '') if booker else '',
                email=(contact.email or '') if booker else '',
                answers={},
                addons=[],
                code=f'{reference}-{position}',
            ))
        Participant.objects.bulk_create(rows)


def backwards(apps, schema_editor):
    apps.get_model('programs', 'Participant').objects.all().delete()


class Migration(migrations.Migration):

    dependencies = [
        ('programs', '0003_integrity_participants_receipts'),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]
