"""Live streaming & replays (design 9): hub, upcoming, replay library,
replay progress and giving during a stream.

Written with the section 9 build; run with
`python manage.py test mobile_api.test_live_replays_giving`.
"""
from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.core.cache import cache
from django.utils import timezone
from rest_framework.test import APITestCase

from activities.live_models import (LiveChatMessage, LiveReplayProgress,
                                    LiveSession)
from activities.models import Activity
from causes import services
from causes.models import Cause, Donation
from members.models import Contact

from .models import MobileToken

BASE = '/api/mobile/v1/'
STREAM = 'https://stream.example.com/live/playlist.m3u8'
REPLAY = 'https://cdn.example.com/replay.m3u8'


def make_session(title, starts_in, *, duration=60, **fields):
    activity = Activity.objects.create(
        title=title, kind='live', audience='public',
        starts_at=timezone.now() + starts_in, duration_minutes=duration,
        description=f'{title} description.')
    fields.setdefault('playback_url', STREAM)
    return LiveSession.objects.create(activity=activity, **fields)


class LiveCatalogBase(APITestCase):
    def setUp(self):
        cache.clear()
        self.member = Contact.objects.create(
            full_name='Ama Member', phone='+233200000081',
            email='ama-catalog@example.com', is_active=True, is_member=True)
        self.student = Contact.objects.create(
            full_name='Kofi Student', phone='+233200000082',
            email='kofi-catalog@example.com', is_active=True, is_student=True)

    def auth(self, contact):
        token = MobileToken.issue(contact)
        return {'HTTP_AUTHORIZATION': f'Bearer {token.access_token}'}


class LiveHubTests(LiveCatalogBase):
    def setUp(self):
        super().setUp()
        self.live = make_session('Sunday Satsang', -timedelta(minutes=10))
        self.next = make_session('Community Circle', timedelta(hours=3))
        self.later = make_session('Live Q&A', timedelta(days=2),
                                  access_tier='members')
        self.replay = make_session(
            'Satsang 23 Nov', -timedelta(days=5), replay_url=REPLAY,
            replay_status='available', replay_duration_seconds=4360,
            replay_chapters=[{'at': 0, 'title': 'Opening'},
                             {'at': 965, 'title': 'Teaching'}])
        self.cancelled = make_session('Cancelled one', timedelta(hours=5),
                                      cancelled=True)

    def test_hub_has_live_now_upcoming_and_replays(self):
        res = self.client.get(BASE + 'live/')
        self.assertEqual(res.status_code, 200)
        self.assertEqual([c['title'] for c in res.data['live_now']],
                         ['Sunday Satsang'])
        self.assertEqual([c['title'] for c in res.data['upcoming']],
                         ['Community Circle', 'Live Q&A'])
        self.assertEqual(res.data['replays'][0]['title'], 'Satsang 23 Nov')
        self.assertEqual(res.data['replays'][0]['replay']['chapters_count'], 2)

    def test_cards_never_carry_a_playback_url(self):
        res = self.client.get(BASE + 'live/')
        self.assertNotIn(STREAM, str(res.data))
        self.assertNotIn(REPLAY, str(res.data))

    def test_locked_cards_show_their_tier(self):
        res = self.client.get(BASE + 'live/')
        later = next(c for c in res.data['upcoming'] if c['title'] == 'Live Q&A')
        self.assertFalse(later['access']['allowed'])
        self.assertEqual(later['access']['required_tier'], 'members')
        self.assertTrue(later['access']['sign_in_required'])
        res = self.client.get(BASE + 'live/', **self.auth(self.member))
        later = next(c for c in res.data['upcoming'] if c['title'] == 'Live Q&A')
        self.assertTrue(later['access']['allowed'])

    def test_unpublished_replay_stays_out(self):
        self.replay.replay_published = False
        self.replay.save()
        res = self.client.get(BASE + 'live/')
        self.assertEqual(res.data['replays'], [])
        detail = self.client.get(BASE + f'events/{self.replay.activity_id}/live/')
        self.assertEqual(detail.data['status'], 'ended')

    def test_upcoming_filters_by_category(self):
        self.next.category = 'Satsang'
        self.next.save()
        res = self.client.get(BASE + 'live/upcoming/', {'category': 'Satsang'})
        self.assertEqual([c['title'] for c in res.data['results']],
                         ['Community Circle'])
        self.assertIn('Satsang', res.data['categories'])


class ReplayLibraryTests(LiveCatalogBase):
    def setUp(self):
        super().setUp()
        self.replay = make_session(
            'Satsang 23 Nov', -timedelta(days=5), replay_url=REPLAY,
            replay_status='available', replay_duration_seconds=4360,
            replay_chapters=[{'at': 965, 'title': 'Teaching'},
                             {'at': 0, 'title': 'Opening'},
                             {'at': 99999, 'title': 'Past the end'},
                             {'title': 'No time'}])
        self.students = make_session(
            'Level 2 class', -timedelta(days=3), replay_url=REPLAY,
            replay_status='available', access_tier='students',
            category='Classes')
        self.expired = make_session(
            'Old retreat', -timedelta(days=90), replay_url=REPLAY,
            replay_status='available',
            replay_available_until=timezone.now() - timedelta(days=1))

    def test_library_lists_available_replays_newest_first(self):
        res = self.client.get(BASE + 'live/replays/')
        self.assertEqual([c['title'] for c in res.data['results']],
                         ['Level 2 class', 'Satsang 23 Nov'])
        self.assertIsNone(res.data['next_page'])

    def test_library_filters_by_category(self):
        res = self.client.get(BASE + 'live/replays/', {'category': 'Classes'})
        self.assertEqual([c['title'] for c in res.data['results']],
                         ['Level 2 class'])

    def test_chapters_are_cleaned_and_ordered(self):
        res = self.client.get(BASE + f'events/{self.replay.activity_id}/live/')
        self.assertEqual(res.data['replay']['chapters'], [
            {'at_seconds': 0, 'title': 'Opening'},
            {'at_seconds': 965, 'title': 'Teaching'},
        ])

    def test_progress_is_saved_and_returned(self):
        headers = self.auth(self.member)
        path = BASE + f'events/{self.replay.activity_id}/replay-progress/'
        res = self.client.post(path, {'position_seconds': 2230}, **headers)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data['position_seconds'], 2230)
        res = self.client.post(path, {'position_seconds': 99999}, **headers)
        self.assertEqual(res.data['position_seconds'], 4360)  # clamped
        self.assertEqual(LiveReplayProgress.objects.count(), 1)

        lib = self.client.get(BASE + 'live/replays/', **headers)
        row = next(c for c in lib.data['results'] if c['title'] == 'Satsang 23 Nov')
        self.assertEqual(row['replay']['progress_seconds'], 4360)
        detail = self.client.get(
            BASE + f'events/{self.replay.activity_id}/live/', **headers)
        self.assertEqual(detail.data['replay']['progress_seconds'], 4360)

    def test_progress_needs_sign_in_and_access(self):
        path = BASE + f'events/{self.students.activity_id}/replay-progress/'
        self.assertEqual(self.client.post(path, {'position_seconds': 5}).status_code, 401)
        res = self.client.post(path, {'position_seconds': 5}, **self.auth(self.member))
        self.assertEqual(res.status_code, 403)
        res = self.client.post(path, {'position_seconds': 5}, **self.auth(self.student))
        self.assertEqual(res.status_code, 200)


@mock.patch('mobile_api.live_catalog_api.initialize_transaction')
class LiveGiveTests(LiveCatalogBase):
    def setUp(self):
        super().setUp()
        self.cause = Cause.objects.create(
            title='Aburi Retreat House', description='d', content='c',
            goal_amount=Decimal('100000'))
        self.session = make_session('Sunday Satsang', -timedelta(minutes=10),
                                    cause=self.cause)
        self.path = BASE + f'events/{self.session.activity_id}/give/'

    def test_detail_carries_the_give_sheet(self, init):
        res = self.client.get(BASE + f'events/{self.session.activity_id}/live/')
        giving = res.data['giving']
        self.assertTrue(giving['enabled'])
        self.assertEqual(giving['cause']['title'], 'Aburi Retreat House')
        self.assertEqual(giving['suggested_amounts'], [20, 50, 100])
        self.assertEqual(giving['session_gift_count'], 0)

    def test_initialize_puts_stream_cause_and_member_in_metadata(self, init):
        init.return_value = {'authorization_url': 'https://pay', 'reference': 'R1'}
        res = self.client.post(self.path, {'amount': '50', 'channel': 'card',
                                           'is_anonymous': True},
                               **self.auth(self.member))
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data['reference'], 'R1')
        self.assertTrue(res.data['callback_url'])
        args, kwargs = init.call_args
        self.assertEqual(args[0], 'ama-catalog@example.com')
        self.assertEqual(args[1], 5000)
        metadata = kwargs['metadata']
        self.assertEqual(metadata['live_event_id'], self.session.activity_id)
        self.assertEqual(metadata['cause_id'], self.cause.id)
        self.assertEqual(metadata['contact_id'], self.member.id)
        self.assertTrue(metadata['is_anonymous'])
        self.assertEqual(kwargs['channels'], ['card'])

    def test_general_giving_without_a_cause(self, init):
        self.session.cause = None
        self.session.save()
        init.return_value = {'authorization_url': 'https://pay', 'reference': 'R2'}
        self.client.post(self.path, {'amount': '20', 'email': 'guest@example.com'})
        self.assertNotIn('cause_id', init.call_args.kwargs['metadata'])

    def test_guest_needs_an_email_and_a_sane_amount(self, init):
        self.assertEqual(self.client.post(self.path, {'amount': '20'}).status_code, 400)
        self.assertEqual(self.client.post(
            self.path, {'amount': '0', 'email': 'g@example.com'}).status_code, 400)
        self.assertEqual(self.client.post(
            self.path, {'amount': '200000', 'email': 'g@example.com'}).status_code, 400)
        self.assertEqual(self.client.post(
            self.path, {'amount': '20', 'email': 'g@example.com',
                        'channel': 'bitcoin'}).status_code, 400)
        init.assert_not_called()

    def test_giving_off_refuses(self, init):
        self.session.giving_enabled = False
        self.session.save()
        res = self.client.post(self.path, {'amount': '20', 'email': 'g@example.com'})
        self.assertEqual(res.status_code, 409)
        self.assertEqual(res.data['code'], 'giving_off')


class LiveGiftStatusTests(LiveCatalogBase):
    def setUp(self):
        super().setUp()
        self.cause = Cause.objects.create(
            title='Aburi Retreat House', description='d', content='c')
        self.session = make_session('Sunday Satsang', -timedelta(minutes=10),
                                    cause=self.cause)
        self.path = BASE + f'events/{self.session.activity_id}/give/R9/status/'

    def tx(self, **extra):
        data = {
            'reference': 'R9', 'amount': 5000, 'currency': 'GHS',
            'channel': 'card', 'paid_at': timezone.now().isoformat(),
            'customer': {'email': 'ama-catalog@example.com'},
            'authorization': {'last4': '4081'},
            'metadata': {'kind': 'donation', 'cause_id': self.cause.id,
                         'live_event_id': self.session.activity_id,
                         'contact_id': self.member.id, 'is_anonymous': True},
        }
        data.update(extra)
        return data

    @mock.patch('mobile_api.live_catalog_api.verify_transaction')
    def test_success_records_the_gift_against_the_stream(self, verify):
        verify.return_value = self.tx()
        res = self.client.get(self.path)
        self.assertEqual(res.data['state'], 'confirmed')
        self.assertEqual(res.data['payment']['last4'], '4081')
        donation = Donation.objects.get(paystack_reference='R9')
        self.assertEqual(donation.live_session, self.session)
        self.assertEqual(donation.cause, self.cause)
        self.assertEqual(donation.contact, self.member)
        self.assertTrue(donation.is_anonymous)
        # Asked again: answered from the database, recorded once.
        res = self.client.get(self.path)
        self.assertEqual(res.data['state'], 'confirmed')
        self.assertEqual(Donation.objects.filter(paystack_reference='R9').count(), 1)
        self.assertEqual(verify.call_count, 1)

    @mock.patch('mobile_api.live_catalog_api.verify_transaction')
    def test_pending_then_rate_limited(self, verify):
        verify.return_value = None
        self.assertEqual(self.client.get(self.path).data['state'], 'pending')
        self.assertEqual(self.client.get(self.path).data['state'], 'pending')
        self.assertEqual(verify.call_count, 1)

    @mock.patch('mobile_api.live_catalog_api.verify_transaction')
    def test_declined_card_is_failed_with_no_money_taken(self, verify):
        def declined(reference, failure=None):
            failure.update({'status': 'failed', 'gateway_response': 'Declined',
                            'channel': 'card'})
            return None
        verify.side_effect = declined
        res = self.client.get(self.path)
        self.assertEqual(res.data['state'], 'failed')
        self.assertEqual(res.data['failure_message'], 'Declined')
        self.assertTrue(res.data['no_money_taken'])
        # The cached failure answers the next poll without Paystack.
        self.assertEqual(self.client.get(self.path).data['state'], 'failed')

    @mock.patch('mobile_api.live_catalog_api.verify_transaction')
    def test_a_payment_for_another_stream_is_not_found(self, verify):
        verify.return_value = self.tx(metadata={'live_event_id': 999999})
        self.assertEqual(self.client.get(self.path).status_code, 404)
        self.assertFalse(Donation.objects.exists())

    def test_webhook_path_records_the_stream_too(self):
        donation, created = services.record_paystack_donation(self.tx(), 'R9')
        self.assertTrue(created)
        self.assertEqual(donation.live_session, self.session)
        self.assertTrue(donation.is_anonymous)

    def test_thank_you_in_chat_names_nobody_and_is_rate_limited(self):
        services.record_paystack_donation(self.tx(), 'R9')
        services.record_paystack_donation(self.tx(reference='R10'), 'R10')
        messages = LiveChatMessage.objects.filter(session=self.session,
                                                  role='system')
        self.assertEqual(messages.count(), 1)
        text = messages.first().text
        self.assertIn('Aburi Retreat House', text)
        self.assertNotIn('Ama', text)
        self.assertNotIn('50', text)

    def test_no_thank_you_after_the_stream(self):
        self.session.activity.starts_at = timezone.now() - timedelta(hours=5)
        self.session.activity.save()
        services.record_paystack_donation(self.tx(), 'R9')
        self.assertFalse(LiveChatMessage.objects.filter(role='system').exists())

    @mock.patch('mobile_api.live_catalog_api.verify_transaction')
    def test_detail_counts_gifts_during_the_session(self, verify):
        verify.return_value = self.tx()
        self.client.get(self.path)
        res = self.client.get(BASE + f'events/{self.session.activity_id}/live/')
        self.assertEqual(res.data['giving']['session_gift_count'], 1)
        self.assertEqual(Decimal(res.data['giving']['session_total']), Decimal('50'))
