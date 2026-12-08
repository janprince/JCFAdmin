"""Programs phase 2 — discover (designs 7.1–7.6): types, centres, online,
from-price, the caller's state badge, places left, the list filters, the
facets, the detail's eligibility and joining link, and global search."""
from datetime import timedelta
from decimal import Decimal

from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APITestCase

from centres.models import Centre
from members.models import Contact
from programs.forms import ProgramForm
from programs.models import AccommodationTier, CostLineItem, Program, Registration

from .models import MobileToken

LIST = reverse('mobile_api:program_list')
FACETS = reverse('mobile_api:program_facets')


_refs = iter(range(1, 10_000))


def _reg(**fields):
    """A registration with its own reference (the column is unique)."""
    fields.setdefault('reference', f'JCF-TEST-{next(_refs):05d}')
    return Registration.objects.create(**fields)


def _centre(name, city):
    return Centre.objects.create(
        name=name, location=city, address='1 Cosmic Way', description='',
        leader_name='Ama', leader_title='Director',
        contact_email=f'{city.lower()}@jcf.org', contact_phone='+233200000000')


class DiscoverTests(APITestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.member = Contact.objects.create(
            full_name='Ama Member', phone='+233200000201', email='ama-d@example.com',
            is_active=True, is_member=True)
        self.student = Contact.objects.create(
            full_name='Kofi Student', phone='+233200000202', email='kofi-d@example.com',
            is_active=True, is_member=True, is_student=True)
        self.accra = _centre('Accra Centre', 'Accra')
        self.kumasi = _centre('Kumasi Centre', 'Kumasi')

        self.retreat = Program.objects.create(
            title='Harmattan Silent Retreat', year=2026, is_published=True,
            program_type=Program.Type.RETREAT, centre=self.accra, venue='Aburi Retreat House',
            summary='Two days of guided silence.', requires_payment=True, capacity=40,
            starts_on=self.today + timedelta(days=10), ends_on=self.today + timedelta(days=11),
            whats_included=['Meals', 'Materials'], is_featured=True)
        CostLineItem.objects.create(program=self.retreat, label='Fee', amount=200,
                                    unit=CostLineItem.Unit.PER_PERSON)
        CostLineItem.objects.create(program=self.retreat, label='Booking', amount=50,
                                    unit=CostLineItem.Unit.FLAT)
        AccommodationTier.objects.create(program=self.retreat, name='Dorm', price_per_person=700,
                                         total_rooms=10)
        AccommodationTier.objects.create(program=self.retreat, name='Private', price_per_person=1500,
                                         total_rooms=2)
        self.workshop = Program.objects.create(
            title='Conscious Parenting Workshop', year=2026, is_published=True,
            program_type=Program.Type.WORKSHOP, centre=self.kumasi,
            starts_on=self.today + timedelta(days=20))
        self.online = Program.objects.create(
            title='Awareness in 30 Days', year=2027, is_published=True,
            program_type=Program.Type.COURSE, is_online=True,
            online_link='https://meet.example.com/jcf',
            starts_on=self.today + timedelta(days=40), ends_on=self.today + timedelta(days=70))
        self.students_only = Program.objects.create(
            title='Weekend Retreat for Students', year=2027, is_published=True,
            audience=Program.Audience.STUDENTS, program_type=Program.Type.RETREAT,
            centre=self.accra, starts_on=self.today + timedelta(days=60))
        self.soon = Program.objects.create(
            title='2027 Annual Retreat', year=2027, is_published=True,
            audience=Program.Audience.MEMBERS, program_type=Program.Type.RETREAT,
            registration_opens_at=timezone.now() + timedelta(days=30),
            starts_on=self.today + timedelta(days=120))
        self.ended = Program.objects.create(
            title='Old Gathering', year=2025, is_published=True,
            program_type=Program.Type.GATHERING,
            starts_on=self.today - timedelta(days=30), ends_on=self.today - timedelta(days=29))

    def _auth(self, contact):
        token = MobileToken.issue(contact)
        return {'HTTP_AUTHORIZATION': f'Bearer {token.access_token}'}

    def _list(self, params=None, contact=None):
        headers = self._auth(contact) if contact else {}
        res = self.client.get(LIST, params or {}, **headers)
        self.assertEqual(res.status_code, 200)
        return res.data

    def _titles(self, data):
        return [p['title'] for p in data['results']]

    # --- the card --------------------------------------------------------

    def test_card_carries_type_centre_price_state_and_places(self):
        row = next(p for p in self._list()['results'] if p['slug'] == self.retreat.slug)
        self.assertEqual(row['type'], 'retreat')
        self.assertEqual(row['centre']['name'], 'Accra Centre')
        self.assertEqual(row['centre']['city'], 'Accra')
        self.assertFalse(row['is_online'])
        self.assertTrue(row['is_featured'])
        # One person: per-person fee + flat fee + cheapest tier.
        self.assertEqual(Decimal(row['from_price']), Decimal('950'))
        self.assertTrue(row['price_varies'])
        self.assertEqual(row['state'], 'open')
        self.assertEqual(row['places_left'], 40)
        self.assertEqual(row['summary'], 'Two days of guided silence.')

    def test_from_price_skips_a_sold_out_tier(self):
        AccommodationTier.objects.filter(name='Dorm').update(rooms_confirmed=10)
        row = next(p for p in self._list()['results'] if p['slug'] == self.retreat.slug)
        self.assertEqual(Decimal(row['from_price']), Decimal('1750'))

    def test_free_programme_has_zero_from_price_and_unlimited_places(self):
        row = next(p for p in self._list()['results'] if p['slug'] == self.workshop.slug)
        self.assertEqual(Decimal(row['from_price']), Decimal('0'))
        self.assertFalse(row['price_varies'])
        self.assertIsNone(row['places_left'])

    def test_places_left_count_live_holds_not_expired_ones(self):
        _reg(program=self.retreat, contact=self.member, quantity=3,
                                    status=Registration.Status.CONFIRMED)
        _reg(program=self.retreat, contact=self.student, quantity=2,
                                    status=Registration.Status.PENDING,
                                    expires_at=timezone.now() + timedelta(hours=3))
        _reg(program=self.retreat, contact=self.student, quantity=5,
                                    status=Registration.Status.PENDING,
                                    expires_at=timezone.now() - timedelta(hours=1))
        row = next(p for p in self._list()['results'] if p['slug'] == self.retreat.slug)
        self.assertEqual(row['places_left'], 35)

    def test_states_full_opening_soon_closed_and_registered(self):
        self.workshop.capacity = 2
        self.workshop.save()
        _reg(program=self.workshop, contact=self.student, quantity=2,
                                    status=Registration.Status.CONFIRMED)
        self.online.registration_closes_at = timezone.now() - timedelta(days=1)
        self.online.save()
        _reg(program=self.retreat, contact=self.member, quantity=1,
                                    status=Registration.Status.CONFIRMED)
        rows = {p['slug']: p for p in self._list(contact=self.member)['results']}
        self.assertEqual(rows[self.workshop.slug]['state'], 'full')
        self.assertEqual(rows[self.online.slug]['state'], 'closed')
        self.assertEqual(rows[self.soon.slug]['state'], 'opening_soon')
        self.assertEqual(rows[self.retreat.slug]['state'], 'registered')

    def test_a_cancelled_registration_is_not_registered(self):
        _reg(program=self.retreat, contact=self.member, quantity=1,
                                    status=Registration.Status.CANCELLED)
        rows = {p['slug']: p for p in self._list(contact=self.member)['results']}
        self.assertEqual(rows[self.retreat.slug]['state'], 'open')

    # --- visibility and ordering ----------------------------------------

    def test_soonest_first_and_ended_programmes_left_out(self):
        titles = self._titles(self._list(contact=self.student))
        self.assertEqual(titles[0], 'Harmattan Silent Retreat')
        self.assertNotIn('Old Gathering', titles)
        self.assertIn('Old Gathering', self._titles(self._list({'include_past': 'true'})))

    def test_guest_sees_public_only(self):
        titles = self._titles(self._list())
        self.assertNotIn('Weekend Retreat for Students', titles)
        self.assertNotIn('2027 Annual Retreat', titles)

    def test_member_sees_students_programme_marked_not_eligible(self):
        rows = {p['slug']: p for p in self._list(contact=self.member)['results']}
        self.assertFalse(rows[self.students_only.slug]['eligible'])
        self.assertTrue(rows[self.soon.slug]['eligible'])

    def test_eligible_only_hides_what_the_caller_cannot_join(self):
        self.online.registration_closes_at = timezone.now() - timedelta(days=1)
        self.online.save()
        titles = self._titles(self._list({'eligible_only': 'true'}, contact=self.member))
        self.assertNotIn('Weekend Retreat for Students', titles)
        self.assertNotIn('Awareness in 30 Days', titles)
        self.assertIn('2027 Annual Retreat', titles)

    # --- filters ---------------------------------------------------------

    def test_type_filter(self):
        data = self._list({'type': 'retreat'}, contact=self.student)
        self.assertEqual(set(self._titles(data)), {
            'Harmattan Silent Retreat', 'Weekend Retreat for Students', '2027 Annual Retreat'})
        self.assertEqual(data['count'], 3)
        data = self._list({'type': 'workshop,course'})
        self.assertEqual(set(self._titles(data)), {'Conscious Parenting Workshop', 'Awareness in 30 Days'})

    def test_unknown_type_is_ignored(self):
        self.assertEqual(len(self._titles(self._list({'type': 'banquet'}))),
                         len(self._titles(self._list())))

    def test_centre_and_city_filters(self):
        self.assertEqual(self._titles(self._list({'centre': str(self.kumasi.id)})),
                         ['Conscious Parenting Workshop'])
        self.assertEqual(self._titles(self._list({'centre': self.kumasi.slug})),
                         ['Conscious Parenting Workshop'])
        self.assertEqual(self._titles(self._list({'city': 'accra'})), ['Harmattan Silent Retreat'])

    def test_city_with_online_included(self):
        titles = self._titles(self._list({'city': 'Accra', 'include_online': 'true'}))
        self.assertEqual(set(titles), {'Harmattan Silent Retreat', 'Awareness in 30 Days'})

    def test_online_filter(self):
        self.assertEqual(self._titles(self._list({'online': 'true'})), ['Awareness in 30 Days'])
        self.assertNotIn('Awareness in 30 Days', self._titles(self._list({'online': 'false'})))

    def test_date_range_takes_programmes_running_in_it(self):
        start = (self.today + timedelta(days=50)).isoformat()
        end = (self.today + timedelta(days=55)).isoformat()
        self.assertEqual(self._titles(self._list({'from': start, 'to': end})), ['Awareness in 30 Days'])

    def test_bad_date_is_ignored(self):
        self.assertEqual(self._list({'from': '2026-02-30'})['count'], self._list()['count'])

    def test_cost_filter(self):
        self.assertEqual(self._titles(self._list({'cost': 'paid'})), ['Harmattan Silent Retreat'])
        self.assertNotIn('Harmattan Silent Retreat', self._titles(self._list({'cost': 'free'})))

    def test_search_q_matches_title_summary_venue_and_centre(self):
        self.assertEqual(self._titles(self._list({'q': 'silence'})), ['Harmattan Silent Retreat'])
        self.assertEqual(self._titles(self._list({'q': 'aburi'})), ['Harmattan Silent Retreat'])
        self.assertEqual(self._titles(self._list({'q': 'kumasi'})), ['Conscious Parenting Workshop'])
        self.assertEqual(self._list({'q': 'nothing like this'})['count'], 0)

    def test_featured_filter(self):
        self.assertEqual(self._titles(self._list({'featured': 'true'})), ['Harmattan Silent Retreat'])

    # --- facets ----------------------------------------------------------

    def test_facets_count_types_cities_and_online(self):
        res = self.client.get(FACETS)
        self.assertEqual(res.status_code, 200)
        types = {t['value']: t['count'] for t in res.data['types']}
        self.assertEqual(types, {'retreat': 1, 'course': 1, 'workshop': 1, 'gathering': 0})
        cities = {c['value']: c['count'] for c in res.data['cities']}
        self.assertEqual(cities, {'Accra': 1, 'Kumasi': 1})
        self.assertEqual(res.data['online_count'], 1)
        self.assertEqual(res.data['total'], 3)

    # --- detail ----------------------------------------------------------

    def _detail(self, program, contact=None):
        headers = self._auth(contact) if contact else {}
        return self.client.get(reverse('mobile_api:program_detail', args=[program.slug]), **headers)

    def test_detail_has_whats_included_state_and_price(self):
        res = self._detail(self.retreat)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data['whats_included'], ['Meals', 'Materials'])
        self.assertEqual(res.data['state'], 'open')
        self.assertEqual(Decimal(res.data['from_price']), Decimal('950'))
        self.assertTrue(res.data['eligible'])

    def test_member_opens_students_programme_as_not_eligible(self):
        res = self._detail(self.students_only, self.member)
        self.assertEqual(res.status_code, 200)
        self.assertFalse(res.data['eligible'])

    def test_guest_still_blocked_from_gated_detail(self):
        self.assertEqual(self._detail(self.students_only).status_code, 403)
        self.assertEqual(self._detail(self.soon).status_code, 403)

    def test_online_link_only_with_a_confirmed_place(self):
        self.assertEqual(self._detail(self.online, self.member).data['online_link'], '')
        _reg(program=self.online, contact=self.member, quantity=1,
                                    status=Registration.Status.PENDING,
                                    expires_at=timezone.now() + timedelta(hours=2), reference='JCF-T-1')
        res = self._detail(self.online, self.member)
        self.assertEqual(res.data['online_link'], '')
        self.assertEqual(res.data['state'], 'registered')
        Registration.objects.filter(reference='JCF-T-1').update(status=Registration.Status.CONFIRMED)
        self.assertEqual(self._detail(self.online, self.member).data['online_link'],
                         'https://meet.example.com/jcf')

    def test_list_never_sends_the_online_link(self):
        row = next(p for p in self._list()['results'] if p['slug'] == self.online.slug)
        self.assertNotIn('online_link', row)

    # --- global search ---------------------------------------------------

    def test_global_search_finds_programmes_by_summary_with_type(self):
        res = self.client.get(reverse('mobile_api:search'), {'q': 'guided silence'})
        rows = [r for r in res.data['results'] if r['kind'] == 'programme']
        self.assertEqual([r['title'] for r in rows], ['Harmattan Silent Retreat'])
        self.assertEqual(rows[0]['program_type'], 'retreat')
        self.assertEqual(rows[0]['subtitle'], 'Accra')

    def test_global_search_leaves_out_ended_programmes(self):
        res = self.client.get(reverse('mobile_api:search'), {'q': 'old gathering'})
        self.assertFalse([r for r in res.data['results'] if r['kind'] == 'programme'])


class ProgramFormDiscoverTests(APITestCase):
    def test_whats_included_lines_and_online_link_rule(self):
        data = {
            'title': 'Online Silent Morning', 'year': 2026, 'program_type': 'gathering',
            'audience': 'public', 'max_people_per_registration': 6, 'currency': 'GHS',
            'whats_included_text': 'Guided sitting\n\n  Q&A  \n',
            'online_link': 'https://meet.example.com/x', 'is_online': '',
        }
        form = ProgramForm(data=data)
        self.assertFalse(form.is_valid())
        self.assertIn('online_link', form.errors)
        data['is_online'] = 'on'
        form = ProgramForm(data=data)
        self.assertTrue(form.is_valid(), form.errors)
        program = form.save()
        self.assertEqual(program.whats_included, ['Guided sitting', 'Q&A'])
        self.assertIsNone(program.centre)
