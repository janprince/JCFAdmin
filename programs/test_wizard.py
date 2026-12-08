"""Programs phase 3: the registration wizard (designs 7.7–7.16).

The shared price computation (quote = register), per-participant add-ons,
rooms for a group, tier waitlists and their one-time notice, consent, the
form schema's types, prefill and the schedule.

Written with the phase; run with `python manage.py test programs.test_wizard`.
"""
from datetime import date, time, timedelta
from decimal import Decimal

from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from engagement.models import Notification
from members.models import Contact
from mobile_api.models import MobileToken

from . import form_schema, services
from .models import (
    AccommodationTier, CostLineItem, Program, ProgramSession, Registration, TierWaitlist,
)

_INMEM_STORAGE = {
    'default': {'BACKEND': 'django.core.files.storage.InMemoryStorage'},
    'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
}
CONSENT = {'guidelines': True, 'cancellation_policy': True}

SCHEMA = [
    {'name': 'emergency_name', 'label': 'Emergency contact name', 'type': 'text', 'required': True},
    {'name': 'emergency_phone', 'label': 'Emergency contact phone', 'type': 'phone',
     'required': True, 'prefill': 'phone'},
    {'name': 'been_before', 'label': 'Attended before?', 'type': 'yes_no', 'required': True},
    {'name': 'diet', 'label': 'Dietary needs', 'type': 'choice', 'options': ['None', 'Vegetarian'],
     'per_person': True},
]


@override_settings(STORAGES=_INMEM_STORAGE)
class WizardTests(TestCase):
    def setUp(self):
        self.ama = Contact.objects.create(
            full_name='Ama Mensah', phone='+233200000090', email='ama@example.com',
            is_active=True, is_member=True)
        self.kofi = Contact.objects.create(
            full_name='Kofi Mensah', phone='+233200000091', email='kofi@example.com',
            is_active=True, is_member=True)
        self.program = Program.objects.create(
            title='Harmattan Silent Retreat', year=2026, audience=Program.Audience.MEMBERS,
            requires_payment=True, is_published=True, capacity=40, max_people_per_registration=6,
            starts_on=timezone.localdate() + timedelta(days=30),
            ends_on=timezone.localdate() + timedelta(days=31),
            form_schema=SCHEMA, guidelines_text='Keep silence.')
        self.fee = CostLineItem.objects.create(
            program=self.program, label='Programme fee', amount=Decimal('500'),
            unit=CostLineItem.Unit.PER_PERSON)
        self.shuttle = CostLineItem.objects.create(
            program=self.program, label='Shuttle from Accra', amount=Decimal('120'),
            unit=CostLineItem.Unit.PER_PERSON, is_optional=True, description='Sat 6:00 AM')
        self.journal = CostLineItem.objects.create(
            program=self.program, label='Retreat journal', amount=Decimal('45'),
            unit=CostLineItem.Unit.PER_PERSON, is_optional=True)
        self.twin = AccommodationTier.objects.create(
            program=self.program, name='Twin room', price_per_person=Decimal('750'),
            total_rooms=3, beds_per_room=2)
        self.private = AccommodationTier.objects.create(
            program=self.program, name='Private room', price_per_person=Decimal('1100'),
            total_rooms=1, beds_per_room=1)

    # --- helpers ---

    def auth(self, contact):
        token = MobileToken.issue(contact)
        return {'HTTP_AUTHORIZATION': f'Bearer {token.access_token}'}

    def people(self):
        return [
            {'full_name': 'Ama Mensah', 'age_group': 'adult', 'relationship': 'self',
             'options': [self.shuttle.id], 'answers': {'diet': 'Vegetarian'}},
            {'full_name': 'Kofi Mensah', 'age_group': 'adult', 'relationship': 'spouse',
             'options': [self.shuttle.id, self.journal.id], 'answers': {'diet': 'None'}},
            {'full_name': 'Esi Mensah', 'age_group': 'teen', 'relationship': 'child',
             'email': 'esi@example.com', 'options': [], 'answers': {}},
        ]

    def answers(self):
        return {'emergency_name': 'Kwame', 'emergency_phone': '+233 20 555 0142', 'been_before': 'yes'}

    def post_register(self, contact=None, **overrides):
        payload = {
            'answers': self.answers(), 'participants': self.people(),
            'accommodation_tier_id': self.twin.id, 'consent': CONSENT,
        }
        payload.update(overrides)
        return self.client.post(
            reverse('mobile_api:program_register', args=[self.program.slug]),
            payload, content_type='application/json', **self.auth(contact or self.ama))

    def post_quote(self, participants, tier_id=None):
        return self.client.post(
            reverse('mobile_api:program_quote', args=[self.program.slug]),
            {'participants': participants, 'tier_id': tier_id},
            content_type='application/json', **self.auth(self.ama))

    # --- quote = register ---

    def test_quote_matches_register_amount_and_lines(self):
        quote = self.post_quote(
            [{'age_group': p['age_group'], 'options': p['options']} for p in self.people()],
            self.twin.id).json()
        # fee 500 × 3 + shuttle 120 × 2 + journal 45 × 1 + twin 750 × 3
        self.assertEqual(Decimal(quote['total']), Decimal('1500') + 240 + 45 + 2250)
        resp = self.post_register()
        self.assertEqual(resp.status_code, 201, resp.content)
        self.assertEqual(Decimal(resp.json()['amount']), Decimal(quote['total']))
        registration = Registration.objects.get()
        self.assertEqual(registration.price_lines, quote['lines'])

    def test_quote_and_register_share_one_computation(self):
        participants = [{'age_group': 'adult', 'options': [self.shuttle.id]}] * 2
        quote = services.price_quote(self.program, 2, self.private, participants)
        self.assertEqual(quote['total'], self.program.compute_amount(2, self.private, participants))

    def test_quote_breakdown_lines(self):
        quote = self.post_quote([{'age_group': 'adult', 'options': [self.shuttle.id]}], self.twin.id).json()
        kinds = [(line['kind'], line['label'], line['quantity']) for line in quote['lines']]
        self.assertEqual(kinds, [
            ('fee', 'Programme fee', 1), ('option', 'Shuttle from Accra', 1), ('room', 'Twin room', 1)])
        self.assertEqual(quote['currency'], 'GHS')
        self.assertEqual(quote['rooms'], 1)

    def test_quote_refuses_too_many_people(self):
        resp = self.post_quote([{'age_group': 'adult'}] * 7)
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()['code'], 'too_many_people')

    def test_quote_refuses_unknown_option(self):
        other = Program.objects.create(title='Other', year=2026, is_published=True)
        foreign = CostLineItem.objects.create(program=other, label='X', amount=1, is_optional=True)
        resp = self.post_quote([{'age_group': 'adult', 'options': [foreign.id]}])
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()['code'], 'invalid_options')

    def test_required_fee_is_never_an_option(self):
        resp = self.post_register(participants=[
            {'full_name': 'Ama', 'age_group': 'adult', 'options': [self.fee.id], 'answers': {}}])
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()['code'], 'invalid_options')

    # --- options per participant (D-204, D-220) ---

    def test_options_are_stored_per_participant(self):
        self.post_register()
        registration = Registration.objects.get()
        rows = {p.position: p for p in registration.participants.all()}
        self.assertEqual(rows[1].option_ids, [self.shuttle.id])
        self.assertEqual(rows[1].addons, ['Shuttle from Accra'])
        self.assertEqual(sorted(rows[2].addons), ['Retreat journal', 'Shuttle from Accra'])
        self.assertEqual(rows[3].addons, [])
        self.assertEqual(rows[3].email, 'esi@example.com')
        self.assertEqual(rows[3].age_group, 'teen')
        self.assertEqual(rows[2].answers, {'diet': 'None'})

    def test_flat_option_is_charged_once(self):
        self.journal.unit = CostLineItem.Unit.FLAT
        self.journal.save()
        lines = self.program.price_lines(2, None, [
            {'age_group': 'adult', 'options': [self.journal.id]},
            {'age_group': 'adult', 'options': [self.journal.id]}])
        journal = next(line for line in lines if line['id'] == self.journal.id)
        self.assertEqual(journal['quantity'], 1)
        self.assertEqual(Decimal(journal['amount']), Decimal('45'))

    def test_age_group_limited_fee(self):
        """D-13 / D-221: same price for everyone unless a line names age groups."""
        self.fee.age_groups = ['adult', 'teen']
        self.fee.save()
        CostLineItem.objects.create(program=self.program, label='Child fee', amount=Decimal('200'),
                                    unit=CostLineItem.Unit.PER_PERSON, age_groups=['child'])
        lines = self.program.price_lines(2, None, [{'age_group': 'adult'}, {'age_group': 'child'}])
        by_label = {line['label']: (line['quantity'], Decimal(line['amount'])) for line in lines}
        self.assertEqual(by_label['Programme fee'], (1, Decimal('500')))
        self.assertEqual(by_label['Child fee'], (1, Decimal('200')))

    def test_from_price_ignores_options(self):
        self.assertEqual(self.program.from_price(), Decimal('500') + Decimal('750'))

    # --- rooms (D-200) ---

    def test_rooms_are_ceil_people_over_beds(self):
        self.post_register()
        registration = Registration.objects.get()
        self.assertEqual(registration.rooms_reserved, 2)  # 3 people, 2 beds a room
        self.twin.refresh_from_db()
        self.assertEqual(self.twin.rooms_held, 2)
        room = next(line for line in registration.price_lines if line['kind'] == 'room')
        self.assertEqual(room['rooms'], 2)

    def test_not_enough_rooms_for_the_group(self):
        self.twin.total_rooms = 1
        self.twin.save()
        resp = self.post_register()
        self.assertEqual(resp.status_code, 409)
        self.assertEqual(resp.json()['code'], 'rooms_sold_out')
        self.assertFalse(Registration.objects.exists())

    def test_too_many_people(self):
        resp = self.post_register(participants=self.people() * 3)
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()['code'], 'too_many_people')

    # --- consent (D-225) ---

    def test_consent_is_required(self):
        for consent in (None, {}, {'guidelines': True}, {'guidelines': True, 'cancellation_policy': False}):
            resp = self.post_register(consent=consent)
            self.assertEqual(resp.status_code, 400)
            self.assertEqual(resp.json()['code'], 'consent_required')
        self.assertFalse(Registration.objects.exists())

    def test_consent_is_recorded(self):
        self.post_register()
        self.assertIsNotNone(Registration.objects.get().consented_at)

    # --- form schema (D-226) ---

    def test_answers_are_validated_by_type(self):
        resp = self.post_register(answers={
            'emergency_name': '', 'emergency_phone': 'not a phone', 'been_before': 'maybe'})
        self.assertEqual(resp.status_code, 400)
        body = resp.json()
        self.assertEqual(body['code'], 'invalid')
        self.assertEqual(body['fields'], {
            'emergency_name': 'required', 'emergency_phone': 'invalid', 'been_before': 'invalid'})

    def test_choice_and_per_person_answers(self):
        people = self.people()
        people[1]['answers'] = {'diet': 'Fish only'}
        resp = self.post_register(participants=people)
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()['participants'], {'1': {'diet': 'choice'}})

    def test_participant_needs_a_name(self):
        people = self.people()
        people[2]['full_name'] = ''
        resp = self.post_register(participants=people)
        self.assertEqual(resp.json()['participants'], {'2': {'full_name': 'required'}})

    def test_yes_no_is_stored_as_a_boolean(self):
        self.post_register()
        self.assertIs(Registration.objects.get().answers['been_before'], True)

    def test_unknown_answers_are_dropped(self):
        cleaned, errors = form_schema.validate_answers(SCHEMA, {**self.answers(), 'sneaky': 'x'})
        self.assertEqual(errors, {})
        self.assertNotIn('sneaky', cleaned)

    def test_prefill_from_the_contact_and_last_registration(self):
        self.post_register()
        detail = self.client.get(
            reverse('mobile_api:program_detail', args=[self.program.slug]), **self.auth(self.ama)).json()
        prefill = detail['prefill']
        self.assertEqual(prefill['full_name'], 'Ama Mensah')
        self.assertEqual(prefill['answers']['emergency_name'], 'Kwame')
        self.assertEqual(prefill['answers']['emergency_phone'], '+233200000090')  # contact wins
        self.assertEqual(prefill['answers']['diet'], 'Vegetarian')

    # --- window ---

    def test_closed_registration_has_a_code(self):
        self.program.registration_closes_at = timezone.now() - timedelta(hours=1)
        self.program.save()
        resp = self.post_register()
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()['code'], 'closed')

    def test_not_open_registration_has_a_code(self):
        self.program.registration_opens_at = timezone.now() + timedelta(days=1)
        self.program.save()
        self.assertEqual(self.post_register().json()['code'], 'not_open')

    # --- waitlist (D-224) ---

    def _waitlist_url(self, tier):
        return reverse('mobile_api:program_tier_waitlist', args=[self.program.slug, tier.id])

    def test_waitlist_join_and_leave(self):
        resp = self.client.post(self._waitlist_url(self.private), {'people': 2},
                                content_type='application/json', **self.auth(self.ama))
        self.assertEqual(resp.status_code, 201)
        self.assertTrue(resp.json()['on_waitlist'])
        entry = TierWaitlist.objects.get()
        self.assertEqual((entry.contact, entry.people), (self.ama, 2))
        detail = self.client.get(
            reverse('mobile_api:program_detail', args=[self.program.slug]), **self.auth(self.ama)).json()
        flags = {t['id']: t['on_waitlist'] for t in detail['accommodation_tiers']}
        self.assertEqual(flags, {self.twin.id: False, self.private.id: True})

        resp = self.client.delete(self._waitlist_url(self.private), **self.auth(self.ama))
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(TierWaitlist.objects.exists())

    def test_waitlist_needs_sign_in(self):
        resp = self.client.post(self._waitlist_url(self.private), {}, content_type='application/json')
        self.assertEqual(resp.status_code, 401)

    def test_cancel_notifies_waitlisters_once(self):
        registration = services.create_registration(self.program, self.kofi, tier=self.private)
        services.join_waitlist(self.private, self.ama)
        with self.captureOnCommitCallbacks(execute=True):
            services.cancel_registration(registration, by_staff=True)
        notices = Notification.objects.filter(contact=self.ama, data__type='program_waitlist')
        self.assertEqual(notices.count(), 1)
        self.assertIsNotNone(TierWaitlist.objects.get().notified_at)

        # Another release does not tell them again.
        again = services.create_registration(self.program, self.kofi, tier=self.private)
        with self.captureOnCommitCallbacks(execute=True):
            services.cancel_registration(again, by_staff=True)
        self.assertEqual(notices.count(), 1)

    def test_expiry_notifies_waitlisters(self):
        registration = services.create_registration(self.program, self.kofi, tier=self.private)
        services.join_waitlist(self.private, self.ama)
        Registration.objects.filter(pk=registration.pk).update(
            expires_at=timezone.now() - timedelta(minutes=1))
        with self.captureOnCommitCallbacks(execute=True):
            services.expire_due_registrations()
        self.assertEqual(Notification.objects.filter(contact=self.ama).count(), 1)

    def test_no_notice_while_still_sold_out(self):
        services.create_registration(self.program, self.kofi, tier=self.private)
        services.join_waitlist(self.private, self.ama)
        self.assertEqual(services.notify_waitlist(self.private.id), 0)
        self.assertIsNone(TierWaitlist.objects.get().notified_at)

    def test_joining_again_waits_for_the_next_release(self):
        entry = services.join_waitlist(self.private, self.ama)
        TierWaitlist.objects.filter(pk=entry.pk).update(notified_at=timezone.now())
        services.join_waitlist(self.private, self.ama)
        self.assertIsNone(TierWaitlist.objects.get().notified_at)

    # --- schedule (D-227) ---

    def test_schedule_is_grouped_by_day(self):
        sat, sun = date(2026, 12, 6), date(2026, 12, 7)
        ProgramSession.objects.create(program=self.program, date=sun, start_time=time(8, 0), title='Morning')
        ProgramSession.objects.create(program=self.program, date=sat, start_time=time(10, 0),
                                      title='Teaching', leader='Dr. Baffour Jan', location='Main hall')
        ProgramSession.objects.create(program=self.program, date=sat, start_time=time(7, 0),
                                      end_time=time(8, 0), title='Arrival')
        resp = self.client.get(
            reverse('mobile_api:program_schedule', args=[self.program.slug]), **self.auth(self.ama))
        days = resp.json()['days']
        self.assertEqual([d['date'] for d in days], ['2026-12-06', '2026-12-07'])
        self.assertEqual([s['title'] for s in days[0]['sessions']], ['Arrival', 'Teaching'])
        self.assertEqual(days[0]['sessions'][0]['end_time'], '08:00')
        self.assertEqual(days[0]['sessions'][1]['leader'], 'Dr. Baffour Jan')
        detail = self.client.get(
            reverse('mobile_api:program_detail', args=[self.program.slug]), **self.auth(self.ama)).json()
        self.assertEqual(detail['session_count'], 3)
        self.assertEqual(detail['guidelines_text'], 'Keep silence.')

    # --- integrity unchanged ---

    def test_capacity_still_counts_people(self):
        self.program.capacity = 4
        self.program.save()
        self.assertEqual(self.post_register().status_code, 201)  # 3 people
        resp = self.post_register(contact=self.kofi, participants=self.people()[:2],
                                  accommodation_tier_id=None)
        self.assertEqual(resp.status_code, 409)
        self.assertEqual(resp.json()['code'], 'full')
