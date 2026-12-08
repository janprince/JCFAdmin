"""Design 14: the centre finder API (list with distance, search, filters),
a centre's page (service times, office hours, D-45 home circles, D-48
group links) and following (D-47).

Written for sections 13–14; not run in that build (owner instruction).
"""
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from django.test import TestCase
from django.utils import timezone

from activities.models import Activity
from centres.models import Centre, CentreFollow
from members.models import Contact
from mobile_api.centres_api import haversine_km, office_json
from mobile_api.models import MobileToken

API = '/api/mobile/v1'


def make_centre(name, lat=None, lng=None, **kwargs):
    defaults = dict(
        name=name, location='Accra', address='12 Lagos Avenue',
        description='A quiet hall.', leader_name='Brother Yaw Darko',
        leader_title='Centre Director', contact_email='accra@example.com',
        contact_phone='+233201234567', latitude=lat, longitude=lng,
        whatsapp_link='https://chat.whatsapp.com/abc')
    defaults.update(kwargs)
    return Centre.objects.create(**defaults)


class Base(TestCase):
    def setUp(self):
        self.accra = make_centre('Accra Centre', '5.636000', '-0.161000',
                                 area='East Legon', wheelchair_access=True)
        self.kumasi = make_centre('Kumasi Centre', '6.688000', '-1.624000',
                                  location='Kumasi', area='Adum',
                                  childrens_programme=True)
        self.london = make_centre('London Centre', '51.507000', '-0.127000',
                                  location='London', country='United Kingdom')
        self.circle = make_centre('Suame Circle', '6.720000', '-1.630000',
                                  location='Kumasi', kind='home_circle',
                                  address='House 4, private street',
                                  directions_note='Blue gate')
        make_centre('Closed', is_active=False)
        self.ama = Contact.objects.create(
            full_name='Ama', phone='+233200000201', email='ama@example.com',
            is_active=True, is_member=True, centre=self.accra)

    def auth(self, contact=None):
        token = MobileToken.issue(contact or self.ama)
        return {'HTTP_AUTHORIZATION': f'Bearer {token.access_token}'}

    def weekly(self, centre, weekday, hour, title='Sunday Sitting'):
        now = timezone.localtime()
        days = (weekday - now.isoweekday()) % 7 or 7
        day = (now + timedelta(days=days)).date()
        return Activity.objects.create(
            title=title, centre=centre, repeats_weekly=True,
            starts_at=timezone.make_aware(datetime.combine(day, time(hour))),
            duration_minutes=90, activity_format=Activity.Format.IN_PERSON,
            venue='Hall')


class ListTests(Base):
    def test_without_location_sorts_by_place_and_hides_inactive(self):
        res = self.client.get(f'{API}/centres/').json()
        self.assertEqual(res['sorted_by'], 'place')
        names = [r['name'] for r in res['results']]
        self.assertNotIn('Closed', names)
        self.assertEqual(names[-1], 'London Centre')  # United Kingdom after Ghana
        self.assertIn('United Kingdom', res['countries'])
        kumasi = next(c for c in res['cities'] if c['city'] == 'Kumasi')
        self.assertEqual(kumasi['count'], 2)

    def test_with_location_sorts_by_distance(self):
        res = self.client.get(f'{API}/centres/?lat=5.6&lng=-0.2').json()
        self.assertEqual(res['sorted_by'], 'distance')
        self.assertEqual(res['results'][0]['name'], 'Accra Centre')
        self.assertLess(res['results'][0]['distance_km'], 10)
        # Farthest pinned centre last; a home circle has no pin, so no
        # distance, and comes after every centre that has one.
        self.assertEqual(res['results'][-2]['name'], 'London Centre')
        self.assertEqual(res['results'][-1]['name'], 'Suame Circle')
        self.assertIsNone(res['results'][-1]['distance_km'])

    def test_bad_coordinates_are_ignored(self):
        res = self.client.get(f'{API}/centres/?lat=999&lng=abc').json()
        self.assertEqual(res['sorted_by'], 'place')

    def test_search_and_filters(self):
        def names(query):
            return [r['name'] for r in self.client.get(
                f'{API}/centres/{query}').json()['results']]
        self.assertEqual(names('?q=kum'), ['Kumasi Centre', 'Suame Circle'])
        self.assertEqual(names('?q=legon'), ['Accra Centre'])
        self.assertEqual(names('?country=United%20Kingdom'), ['London Centre'])
        self.assertEqual(names('?kind=home_circle'), ['Suame Circle'])
        self.assertEqual(names('?wheelchair=1'), ['Accra Centre'])
        self.assertEqual(names('?children=1'), ['Kumasi Centre'])
        self.weekly(self.accra, 7, 8)
        self.assertEqual(names('?meets=sunday'), ['Accra Centre'])
        self.assertEqual(names('?meets=saturday'), [])

    def test_home_circle_has_no_pin(self):
        res = self.client.get(f'{API}/centres/?lat=6.7&lng=-1.6').json()
        circle = next(r for r in res['results'] if r['name'] == 'Suame Circle')
        self.assertIsNone(circle['latitude'])
        self.assertIsNone(circle['distance_km'])

    def test_my_centre_and_following_flags(self):
        CentreFollow.objects.create(contact=self.ama, centre=self.kumasi)
        rows = self.client.get(f'{API}/centres/', **self.auth()).json()['results']
        by_name = {r['name']: r for r in rows}
        self.assertTrue(by_name['Accra Centre']['is_my_centre'])
        self.assertTrue(by_name['Kumasi Centre']['is_following'])


class DetailTests(Base):
    def test_detail_fields_and_service_times(self):
        self.weekly(self.accra, 7, 8)
        self.weekly(self.accra, 3, 17, title='Study Circle')
        res = self.client.get(f'{API}/centres/{self.accra.id}/').json()
        self.assertEqual(res['address'], '12 Lagos Avenue')
        self.assertEqual(res['leader']['name'], 'Brother Yaw Darko')
        self.assertEqual(res['phone'], '+233201234567')
        self.assertEqual([t['weekday'] for t in res['service_times']], [3, 7])
        self.assertIsNotNone(res['next_sitting'])
        self.assertEqual(res['upcoming_events_count'], 0)

    def test_group_links_only_for_signed_in(self):
        guest = self.client.get(f'{API}/centres/{self.accra.id}/').json()
        self.assertEqual(guest['whatsapp_link'], '')
        self.assertTrue(guest['has_group_links'])
        member = self.client.get(f'{API}/centres/{self.accra.id}/', **self.auth()).json()
        self.assertEqual(member['whatsapp_link'], 'https://chat.whatsapp.com/abc')

    def test_home_circle_hides_street_address(self):
        res = self.client.get(f'{API}/centres/{self.circle.id}/').json()
        self.assertEqual(res['address'], '')
        self.assertEqual(res['directions_note'], '')

    def test_unknown_or_inactive_is_404(self):
        self.assertEqual(self.client.get(f'{API}/centres/99999/').status_code, 404)

    def test_office_hours_open_and_next_open(self):
        self.accra.office_days = '2,3,4,5,6'
        self.accra.office_opens = time(9)
        self.accra.office_closes = time(16)
        zone = ZoneInfo('Africa/Accra')
        # A Sunday evening: closed; opens Tuesday 9:00.
        sunday = datetime(2026, 12, 6, 19, 12, tzinfo=zone)
        office = office_json(self.accra, sunday)
        self.assertFalse(office['open_now'])
        self.assertTrue(office['next_open'].startswith('2026-12-08T09:00'))
        tuesday = datetime(2026, 12, 8, 10, 0, tzinfo=zone)
        self.assertTrue(office_json(self.accra, tuesday)['open_now'])
        self.accra.office_days = ''
        self.assertIsNone(office_json(self.accra, sunday))


class FollowTests(Base):
    def test_follow_and_unfollow(self):
        url = f'{API}/centres/{self.kumasi.id}/follow/'
        self.assertEqual(self.client.post(url).status_code, 401)
        self.assertTrue(self.client.post(url, **self.auth()).json()['is_following'])
        self.assertTrue(self.client.post(url, **self.auth()).json()['is_following'])
        self.assertEqual(CentreFollow.objects.count(), 1)
        self.assertFalse(self.client.delete(url, **self.auth()).json()['is_following'])
        self.assertEqual(CentreFollow.objects.count(), 0)
        # Following never changes the home centre (D-47).
        self.ama.refresh_from_db()
        self.assertEqual(self.ama.centre_id, self.accra.id)


class DistanceTests(TestCase):
    def test_haversine(self):
        self.assertAlmostEqual(haversine_km(5.6037, -0.1870, 6.6885, -1.6244),
                               199.5, delta=3)
