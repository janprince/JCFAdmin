"""Online Q&A & meetings (design 10): sessions, RSVP, questions, upvotes,
anonymity (D-20), join window, attendance (D-19), recording and the staff
moderation page."""
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APITestCase

from activities.live_models import LiveSession, LiveViewerSession
from activities.models import Activity, ActivityRegistration
from activities.session_models import (SessionAttendance, SessionQuestion,
                                       SessionQuestionVote, SessionRSVP,
                                       meeting_platform)
from engagement.models import Notification
from members.models import Contact
from staff_mgmt.models import Worker

from .models import MobileToken

ZOOM = 'https://us02web.zoom.us/j/81244710932?pwd=abc'


def api(path):
    return f'/api/mobile/v1/{path}'


class SessionTestBase(APITestCase):
    def setUp(self):
        self.now = timezone.now()
        self.meeting = Activity.objects.create(
            title="Members' monthly meeting", activity_format='online',
            audience='members', starts_at=self.now + timedelta(days=2),
            duration_minutes=60, online_url=ZOOM, meeting_id='812 4471 0932',
            meeting_passcode='jcf1213', session_type='meeting')
        self.qa = Activity.objects.create(
            title='Open Q&A with Dr. Jan', activity_format='online',
            audience='public', starts_at=self.now + timedelta(days=1),
            duration_minutes=90, questions_enabled=True,
            online_url='https://meet.google.com/abc-defg-hij')
        self.ama = Contact.objects.create(
            full_name='Ama Mensah', phone='+233200001001',
            email='ama-qa@example.com', is_active=True, is_member=True)
        self.kwame = Contact.objects.create(
            full_name='Kwame Owusu', phone='+233200001002',
            email='kwame-qa@example.com', is_active=True, is_member=True)

    def auth(self, contact):
        token = MobileToken.issue(contact)
        return {'HTTP_AUTHORIZATION': f'Bearer {token.access_token}'}

    def ask(self, contact, activity=None, **data):
        payload = {'text': 'How do I keep my practice steady?', **data}
        return self.client.post(
            api(f'sessions/{(activity or self.qa).id}/questions/'),
            payload, format='json', **self.auth(contact))


class PlatformTests(TestCase):
    def test_platform_label_comes_from_the_link_host(self):
        self.assertEqual(meeting_platform(ZOOM), ('zoom', 'Zoom'))
        self.assertEqual(meeting_platform('https://meet.google.com/x'),
                         ('meet', 'Google Meet'))
        self.assertEqual(meeting_platform('https://meet.jit.si/jcf'),
                         ('jitsi', 'Jitsi Meet'))
        self.assertEqual(meeting_platform('https://teams.microsoft.com/l/x'),
                         ('teams', 'Microsoft Teams'))
        self.assertEqual(meeting_platform('https://calls.example.org/r/1'),
                         ('other', 'calls.example.org'))
        self.assertEqual(
            meeting_platform('https://calls.example.org/r/1', 'Our room'),
            ('other', 'Our room'))


class SessionListTests(SessionTestBase):
    def test_lists_online_activities_with_type_and_platform(self):
        Activity.objects.create(
            title='Centre sitting', activity_format='in_person',
            starts_at=self.now + timedelta(days=1))
        res = self.client.get(api('sessions/'), **self.auth(self.ama))
        self.assertEqual(res.status_code, 200)
        titles = [r['title'] for r in res.data['results']]
        self.assertEqual(titles, ['Open Q&A with Dr. Jan',
                                  "Members' monthly meeting"])
        qa, meeting = res.data['results']
        self.assertEqual(qa['session_type'], 'qa')
        self.assertEqual(qa['platform'], {'key': 'meet',
                                          'label': 'Google Meet'})
        self.assertEqual(meeting['session_type'], 'meeting')
        self.assertEqual(meeting['platform']['label'], 'Zoom')
        # The list never carries the link.
        self.assertNotIn('url', meeting['join'])

    def test_guest_does_not_see_members_sessions(self):
        res = self.client.get(api('sessions/'))
        self.assertEqual([r['title'] for r in res.data['results']],
                         ['Open Q&A with Dr. Jan'])

    def test_type_filter_and_past(self):
        res = self.client.get(api('sessions/?type=meeting'),
                              **self.auth(self.ama))
        self.assertEqual(len(res.data['results']), 1)
        self.qa.starts_at = self.now - timedelta(days=3)
        self.qa.save()
        res = self.client.get(api('sessions/?when=past'),
                              **self.auth(self.ama))
        self.assertEqual([r['id'] for r in res.data['results']], [self.qa.id])

    def test_in_app_stream_is_jcf_live(self):
        LiveSession.objects.create(
            activity=self.qa, playback_url='https://s.example.com/a.m3u8')
        res = self.client.get(api(f'sessions/{self.qa.id}/'))
        self.assertEqual(res.data['venue'], 'in_app')
        self.assertEqual(res.data['platform']['key'], 'jcf_live')


class RSVPTests(SessionTestBase):
    def test_set_change_and_clear(self):
        url = api(f'sessions/{self.meeting.id}/rsvp/')
        res = self.client.put(url, {'status': 'going'}, format='json',
                              **self.auth(self.ama))
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data['rsvp'], {'status': 'going',
                                            'going_count': 1,
                                            'maybe_count': 0})
        self.client.put(url, {'status': 'maybe'}, format='json',
                        **self.auth(self.ama))
        self.assertEqual(SessionRSVP.objects.get().status, 'maybe')
        res = self.client.delete(url, **self.auth(self.ama))
        self.assertIsNone(res.data['rsvp']['status'])
        self.assertFalse(SessionRSVP.objects.exists())

    def test_rejects_guests_unknown_and_ended(self):
        url = api(f'sessions/{self.meeting.id}/rsvp/')
        self.assertEqual(self.client.put(url, {'status': 'going'}).status_code,
                         401)
        res = self.client.put(url, {'status': 'perhaps'}, format='json',
                              **self.auth(self.ama))
        self.assertEqual(res.status_code, 400)
        self.meeting.starts_at = self.now - timedelta(hours=3)
        self.meeting.save()
        res = self.client.put(url, {'status': 'going'}, format='json',
                              **self.auth(self.ama))
        self.assertEqual(res.status_code, 400)


class QuestionTests(SessionTestBase):
    def test_submit_goes_to_review_and_only_the_asker_sees_it(self):
        res = self.ask(self.ama)
        self.assertEqual(res.status_code, 201)
        self.assertEqual(res.data['status'], 'pending')
        url = api(f'sessions/{self.qa.id}/questions/')
        mine = self.client.get(url, **self.auth(self.ama))
        self.assertEqual(len(mine.data['results']), 1)
        self.assertTrue(mine.data['results'][0]['mine'])
        other = self.client.get(url, **self.auth(self.kwame))
        self.assertEqual(other.data['results'], [])

    def test_validation(self):
        self.assertEqual(self.ask(self.ama, text='  ').status_code, 400)
        self.assertEqual(self.ask(self.ama, text='x' * 501).status_code, 400)
        self.assertEqual(self.ask(self.ama, topic='gossip').status_code, 400)
        self.assertEqual(self.ask(self.ama, self.meeting).status_code, 400)
        self.assertEqual(self.ask(self.ama).status_code, 201)
        # Same text twice is a double submission.
        self.assertEqual(self.ask(self.ama).status_code, 400)

    def test_anonymous_is_hidden_from_others_but_not_hosts(self):
        self.ask(self.ama, is_anonymous=True)
        q = SessionQuestion.objects.get()
        q.approve()
        q.save()
        url = api(f'sessions/{self.qa.id}/questions/')
        other = self.client.get(url, **self.auth(self.kwame))
        row = other.data['results'][0]
        self.assertTrue(row['is_anonymous'])
        self.assertEqual(row['author_name'], '')
        self.assertNotIn('Ama', str(other.data))
        own = self.client.get(url, **self.auth(self.ama))
        self.assertEqual(own.data['results'][0]['author_name'], 'Ama M.')
        host = Contact.objects.create(
            full_name='Host Staff', phone='+233200001003',
            email='host-qa@example.com', is_active=True, is_member=True)
        Worker.objects.create(contact=host)
        res = self.client.get(url, **self.auth(host))
        self.assertEqual(res.data['results'][0]['author_name'], 'Ama M.')

    def test_upvote_toggles_and_orders_top(self):
        first = SessionQuestion.objects.create(
            activity=self.qa, contact=self.ama, text='First',
            status='approved')
        second = SessionQuestion.objects.create(
            activity=self.qa, contact=self.ama, text='Second',
            status='approved')
        vote = api(f'questions/{second.id}/vote/')
        res = self.client.post(vote, **self.auth(self.kwame))
        self.assertEqual(res.data, {'upvoted': True, 'upvotes': 1})
        url = api(f'sessions/{self.qa.id}/questions/?sort=top')
        res = self.client.get(url, **self.auth(self.kwame))
        self.assertEqual([r['id'] for r in res.data['results']],
                         [second.id, first.id])
        self.assertTrue(res.data['results'][0]['upvoted'])
        self.assertEqual(res.data['results'][0]['queue_position'], 1)
        res = self.client.post(vote, **self.auth(self.kwame))
        self.assertEqual(res.data, {'upvoted': False, 'upvotes': 0})
        self.assertFalse(SessionQuestionVote.objects.exists())

    def test_cannot_upvote_pending_or_own(self):
        pending = SessionQuestion.objects.create(
            activity=self.qa, contact=self.ama, text='Pending')
        res = self.client.post(api(f'questions/{pending.id}/vote/'),
                               **self.auth(self.kwame))
        self.assertEqual(res.status_code, 404)
        pending.approve()
        pending.save()
        res = self.client.post(api(f'questions/{pending.id}/vote/'),
                               **self.auth(self.ama))
        self.assertEqual(res.status_code, 400)

    def test_answering_now_and_answered_sorting(self):
        live = SessionQuestion.objects.create(
            activity=self.qa, contact=self.ama, text='Now',
            status='approved', answering_now=True)
        done = SessionQuestion.objects.create(
            activity=self.qa, contact=self.ama, text='Done')
        done.mark_answered(answer_text='Sit anyway.', at_seconds=2530)
        done.save()
        url = api(f'sessions/{self.qa.id}/questions/')
        res = self.client.get(url, **self.auth(self.kwame))
        self.assertEqual(res.data['answering_now']['id'], live.id)
        self.assertEqual(res.data['results'], [])
        self.assertEqual(res.data['answered_count'], 1)
        res = self.client.get(url + '?sort=answered', **self.auth(self.kwame))
        self.assertEqual(res.data['results'][0]['answer_at_seconds'], 2530)

    def test_my_and_upvoted_lists_and_hidden_reason(self):
        mine = SessionQuestion.objects.create(
            activity=self.qa, contact=self.ama, text='Mine')
        target = SessionQuestion.objects.create(
            activity=self.qa, contact=self.kwame, text='Target',
            status='approved')
        mine.hide('merged', merged_into=target)
        mine.save()
        res = self.client.get(api('questions/mine/'), **self.auth(self.ama))
        row = res.data['results'][0]
        self.assertEqual(row['hidden_reason'], 'merged')
        self.assertEqual(row['merged_into']['id'], target.id)
        self.assertEqual(row['session']['title'], 'Open Q&A with Dr. Jan')
        self.client.post(api(f'questions/{target.id}/vote/'),
                         **self.auth(self.ama))
        res = self.client.get(api('questions/upvoted/'), **self.auth(self.ama))
        self.assertEqual([r['id'] for r in res.data['results']], [target.id])
        # Another member never learns why someone else's was hidden.
        res = self.client.get(api(f'questions/{mine.id}/'),
                              **self.auth(self.kwame))
        self.assertEqual(res.status_code, 404)

    def test_edit_and_withdraw_only_while_in_review(self):
        q = SessionQuestion.objects.create(
            activity=self.qa, contact=self.ama, text='Draft')
        url = api(f'questions/{q.id}/')
        res = self.client.patch(url, {'text': 'Better'}, format='json',
                                **self.auth(self.ama))
        self.assertEqual(res.data['text'], 'Better')
        self.assertEqual(self.client.delete(url, **self.auth(self.kwame))
                         .status_code, 404)
        q.approve()
        q.save()
        self.assertEqual(self.client.delete(url, **self.auth(self.ama))
                         .status_code, 400)


class JoinTests(SessionTestBase):
    def join(self, contact=None, opening=False):
        headers = self.auth(contact) if contact else {}
        return self.client.post(api(f'sessions/{self.meeting.id}/join/'),
                                {'opening': opening}, format='json',
                                **headers)

    def test_link_withheld_before_the_window(self):
        res = self.join(self.ama)
        self.assertEqual(res.status_code, 403)
        self.assertEqual(res.data['reason'], 'not_open_yet')
        self.assertNotIn('url', res.data)
        detail = self.client.get(api(f'sessions/{self.meeting.id}/'),
                                 **self.auth(self.ama))
        self.assertNotIn(ZOOM, str(detail.data))

    def test_inside_the_window_gives_link_id_passcode_and_notes_open(self):
        self.meeting.starts_at = self.now + timedelta(minutes=6)
        self.meeting.save()
        res = self.join(self.ama)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data['url'], ZOOM)
        self.assertEqual(res.data['platform']['label'], 'Zoom')
        self.assertEqual(res.data['passcode'], 'jcf1213')
        # Looking at the details is not opening the meeting.
        self.assertFalse(SessionAttendance.objects.exists())
        self.join(self.ama, opening=True)
        self.assertIsNotNone(SessionAttendance.objects.get().opened_at)

    def test_guest_and_unregistered_are_refused(self):
        self.meeting.starts_at = self.now + timedelta(minutes=6)
        self.meeting.registration_required = True
        self.meeting.save()
        # A guest is not told a members' session exists (tiers.visible_audiences).
        self.assertEqual(self.join().status_code, 404)
        self.assertEqual(self.join(self.ama).data['reason'], 'register')
        ActivityRegistration.objects.create(activity=self.meeting,
                                            contact=self.ama)
        self.assertEqual(self.join(self.ama).status_code, 200)

    def test_after_the_end_is_refused(self):
        self.meeting.starts_at = self.now - timedelta(hours=2)
        self.meeting.save()
        self.assertEqual(self.join(self.ama).data['reason'], 'ended')


class AttendanceTests(SessionTestBase):
    def confirm(self, **data):
        return self.client.post(
            api(f'sessions/{self.meeting.id}/attendance/'), data,
            format='json', **self.auth(self.ama))

    def test_self_confirm_after_the_session(self):
        self.assertEqual(self.confirm(attended=True).status_code, 400)
        self.meeting.starts_at = self.now - timedelta(hours=2)
        self.meeting.save()
        res = self.confirm(attended=True, feedback='very_helpful')
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data['attended'], True)
        self.assertEqual(res.data['source'], 'self')
        res = self.confirm(attended=False)
        self.assertEqual(res.data['attended'], False)

    def test_host_list_wins(self):
        self.meeting.starts_at = self.now - timedelta(hours=2)
        self.meeting.save()
        SessionAttendance.objects.create(
            activity=self.meeting, contact=self.ama, host_marked=False)
        res = self.confirm(attended=True)
        self.assertEqual(res.data['attended'], False)
        self.assertEqual(res.data['source'], 'host')

    def test_too_late_and_bad_feedback(self):
        self.meeting.starts_at = self.now - timedelta(days=30)
        self.meeting.save()
        self.assertEqual(self.confirm(attended=True).status_code, 400)
        self.meeting.starts_at = self.now - timedelta(hours=2)
        self.meeting.save()
        self.assertEqual(self.confirm(feedback='meh').status_code, 400)

    def test_in_app_stream_records_itself(self):
        live = LiveSession.objects.create(
            activity=self.qa, playback_url='https://s.example.com/a.m3u8')
        self.qa.starts_at = self.now - timedelta(hours=3)
        self.qa.save()
        LiveViewerSession.objects.create(session=live, key='k',
                                         contact=self.ama)
        res = self.client.get(api(f'sessions/{self.qa.id}/'),
                              **self.auth(self.ama))
        self.assertEqual(res.data['attendance']['source'], 'stream')
        self.assertFalse(res.data['attendance']['can_confirm'])


class RecordingTests(SessionTestBase):
    def test_external_recording_with_question_chapters(self):
        self.meeting.starts_at = self.now - timedelta(hours=3)
        self.meeting.recording_url = 'https://video.example.com/rec.mp4'
        self.meeting.recording_duration_seconds = 5380
        self.meeting.save()
        q = SessionQuestion.objects.create(
            activity=self.meeting, contact=self.kwame, text='Steady?')
        q.mark_answered(at_seconds=2530)
        q.save()
        res = self.client.get(api(f'sessions/{self.meeting.id}/recording/'),
                              **self.auth(self.ama))
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data['kind'], 'external')
        self.assertEqual(res.data['url'], 'https://video.example.com/rec.mp4')
        self.assertEqual(res.data['chapters'][0]['at_seconds'], 2530)

    def test_gated_for_guests(self):
        self.meeting.starts_at = self.now - timedelta(hours=3)
        self.meeting.recording_url = 'https://video.example.com/rec.mp4'
        self.meeting.save()
        res = self.client.get(api(f'sessions/{self.meeting.id}/recording/'))
        self.assertEqual(res.status_code, 404)


class LiveDetailQuestionsFlagTests(SessionTestBase):
    def test_live_detail_says_whether_questions_are_open(self):
        LiveSession.objects.create(
            activity=self.qa, playback_url='https://s.example.com/a.m3u8')
        res = self.client.get(api(f'events/{self.qa.id}/live/'))
        self.assertEqual(res.data['questions'], {'enabled': True,
                                                 'open': True})


class ModerationDashboardTests(SessionTestBase):
    def setUp(self):
        super().setUp()
        self.staff = get_user_model().objects.create_user(
            username='staff-qa', email='staff-qa@example.com', password='pw-123456')
        self.client.force_login(self.staff)
        self.q = SessionQuestion.objects.create(
            activity=self.qa, contact=self.ama, text='Steady?',
            is_anonymous=True)

    def action(self, **data):
        return self.client.post(
            f'/activities/{self.qa.id}/session/questions/{self.q.id}/', data)

    def test_page_names_anonymous_askers_for_hosts(self):
        res = self.client.get(f'/activities/{self.qa.id}/session/')
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, 'Ama Mensah')
        self.assertContains(res, 'Anonymous to others')

    def test_approve_hide_and_answer_notifies_once(self):
        self.action(action='approve')
        self.q.refresh_from_db()
        self.assertEqual(self.q.status, 'approved')
        self.action(action='answered', at_seconds='42:10',
                    answer_text='Sit anyway.')
        self.q.refresh_from_db()
        self.assertEqual(self.q.status, 'answered')
        self.assertEqual(self.q.answer_at_seconds, 2530)
        self.action(action='answered', at_seconds='42:15')
        self.assertEqual(Notification.objects.filter(
            contact=self.ama).count(), 1)
        self.action(action='hide', reason='off_topic', note='Ask in groups')
        self.q.refresh_from_db()
        self.assertEqual(self.q.hidden_reason, 'off_topic')

    def test_only_one_answering_now(self):
        other = SessionQuestion.objects.create(
            activity=self.qa, contact=self.kwame, text='Other',
            status='approved', answering_now=True)
        self.action(action='answering_now')
        other.refresh_from_db()
        self.q.refresh_from_db()
        self.assertFalse(other.answering_now)
        self.assertTrue(self.q.answering_now)

    def test_host_marks_attendance(self):
        self.client.post(
            f'/activities/{self.qa.id}/session/attendance/{self.ama.id}/',
            {'mark': 'absent'})
        record = SessionAttendance.objects.get()
        self.assertFalse(record.attended)
        self.assertEqual(record.host_marked_by, self.staff)
