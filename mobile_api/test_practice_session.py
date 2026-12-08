"""Practice phase 1 (designs 6.1–6.6): categories and lengths (D-162),
detail with steps, level badges and the lock (D-167), and session logs with
kind, mood and a private, deletable note (D-163)."""
from datetime import timedelta
from importlib import import_module

from django.apps import apps as django_apps
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APITestCase

from members.models import Contact
from practices.forms import steps_to_text, text_to_steps
from practices.models import Practice, PracticeLog, validate_steps
from programs.models import Program
from studies.models import Enrolment
from teachings.models import (Teaching, TeachingModule, TeachingProgress,
                              TeachingSeries)

from .models import MobileToken

API = '/api/mobile/v1/'


class PracticeSessionTests(APITestCase):
    def setUp(self):
        self.student = Contact.objects.create(
            full_name='Kwame Asante', phone='+233200000071',
            email='kwame-practice@example.com', is_active=True,
            is_member=True, is_student=True)
        self.other = Contact.objects.create(
            full_name='Esi Other', phone='+233200000072',
            email='esi-practice@example.com', is_active=True,
            is_member=True, is_student=True)
        self.series = TeachingSeries.objects.create(
            title='InnerSpace Journey', slug='innerspace-journey',
            is_published=True)
        self.level1 = TeachingModule.objects.create(
            series=self.series, title='Foundations', order=1)
        self.level2 = TeachingModule.objects.create(
            series=self.series, title='Awareness & Balance', order=2)
        self.level3 = TeachingModule.objects.create(
            series=self.series, title='Inner Stillness', order=3)
        self.lessons = []
        for i, module in enumerate(
                [self.level1, self.level2, self.level3], 1):
            self.lessons.append(Teaching.objects.create(
                topic=f'Lesson {i}', slug=f'ps-lesson-{i}',
                series=self.series, module=module, order=i,
                status='published', duration_seconds=600))
        program = Program.objects.create(
            title='InnerSpace', year=2026, audience='students',
            is_published=True)
        Enrolment.objects.create(
            contact=self.student, program=program, series=self.series,
            is_primary=True)
        # The student is in level 2: lesson 1 done, lesson 2 next.
        TeachingProgress.objects.create(
            contact=self.student, teaching=self.lessons[0], completed=True)

        self.free = Practice.objects.create(
            title='Morning Stillness', category='meditation', minutes=10,
            audience='public')
        self.balanced = Practice.objects.create(
            title='Balanced-State Practice', category='breath', minutes=20,
            audience='students', level=self.level2, guide='Dr. Baffour Jan',
            languages=['english', 'twi'],
            audio_url='https://cdn.example.com/balanced.mp3',
            steps=[
                {'title': 'Settle', 'detail': 'posture and arrival',
                 'start_seconds': 0},
                {'title': 'Even breath', 'detail': 'guided counting',
                 'start_seconds': 180},
                {'title': 'Rest in balance', 'start_seconds': 900},
            ])
        self.sitting = Practice.objects.create(
            title='Inner Stillness Sitting', category='meditation',
            minutes=30, audience='students', level=self.level3,
            audio_url='https://cdn.example.com/sitting.mp3')
        self.body = Practice.objects.create(
            title='Body Awareness Scan', category='body', minutes=15,
            audience='members', level=self.level3)

    def _auth(self, contact=None):
        token = MobileToken.issue(contact or self.student)
        return {'HTTP_AUTHORIZATION': f'Bearer {token.access_token}'}

    def _rows(self, query='', contact=None):
        res = self.client.get(f'{API}practices/{query}',
                              **self._auth(contact))
        self.assertEqual(res.status_code, 200)
        return {p['title']: p for p in res.data['results']}

    # --- library (6.2) ---

    def test_list_carries_level_badges_and_the_lock(self):
        rows = self._rows()
        balanced = rows['Balanced-State Practice']
        self.assertEqual(balanced['level'], {
            'number': 2, 'title': 'Awareness & Balance',
            'series_slug': 'innerspace-journey'})
        self.assertFalse(balanced['locked'])
        sitting = rows['Inner Stillness Sitting']
        self.assertEqual(sitting['level']['number'], 3)
        self.assertTrue(sitting['locked'])
        # A locked practice does not hand out its audio.
        self.assertEqual(sitting['audio_url'], '')
        # A members' practice is never locked, whatever its level (D-167).
        self.assertFalse(rows['Body Awareness Scan']['locked'])
        self.assertFalse(rows['Morning Stillness']['locked'])

    def test_reaching_the_level_opens_the_practice(self):
        TeachingProgress.objects.create(
            contact=self.student, teaching=self.lessons[1], completed=True)
        self.assertFalse(self._rows()['Inner Stillness Sitting']['locked'])

    def test_a_student_not_on_the_journey_waits_for_levelled_practices(self):
        rows = self._rows(contact=self.other)
        self.assertTrue(rows['Balanced-State Practice']['locked'])
        self.assertIsNone(rows['Morning Stillness']['level'])

    def test_category_and_length_filters(self):
        self.assertEqual(set(self._rows('?category=breath')),
                         {'Balanced-State Practice'})
        self.assertEqual(set(self._rows('?length=short')),
                         {'Morning Stillness'})
        self.assertEqual(set(self._rows('?length=medium')),
                         {'Balanced-State Practice', 'Body Awareness Scan'})
        self.assertEqual(set(self._rows('?length=long')),
                         {'Inner Stillness Sitting'})
        # Unknown values are ignored rather than emptying the list.
        self.assertEqual(len(self._rows('?category=morning&length=x')), 4)

    def test_length_band_on_the_model(self):
        self.assertEqual(self.free.length_band, 'short')
        self.assertEqual(self.balanced.length_band, 'medium')
        self.assertEqual(self.sitting.length_band, 'long')

    # --- detail (6.3) ---

    def test_detail_has_steps_guide_and_languages(self):
        res = self.client.get(f'{API}practices/{self.balanced.slug}/',
                              **self._auth())
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data['guide'], 'Dr. Baffour Jan')
        self.assertEqual(res.data['languages'], ['english', 'twi'])
        self.assertEqual([s['title'] for s in res.data['steps']],
                         ['Settle', 'Even breath', 'Rest in balance'])
        self.assertEqual(res.data['steps'][1]['start_seconds'], 180)
        self.assertEqual(res.data['category'], 'breath')
        self.assertEqual(res.data['length'], 'medium')

    def test_detail_hides_what_the_caller_may_not_open(self):
        res = self.client.get(f'{API}practices/{self.balanced.slug}/')
        self.assertEqual(res.status_code, 404)
        res = self.client.get(f'{API}practices/{self.free.slug}/')
        self.assertEqual(res.status_code, 200)

    # --- summary ---

    def test_todays_practice_is_never_a_locked_one(self):
        res = self.client.get(f'{API}practice/summary/', **self._auth())
        self.assertFalse(res.data['todays_practice']['locked'])
        self.assertIn('level', res.data['practices'][0])

    # --- logging (6.4–6.6) ---

    def test_guided_log_records_kind_and_streak(self):
        started = timezone.now() - timedelta(minutes=21)
        res = self.client.post(f'{API}practice/log/', {
            'practice_id': self.balanced.pk, 'kind': 'guided',
            'minutes': 20, 'started_at': started.isoformat(),
        }, format='json', **self._auth())
        self.assertEqual(res.status_code, 201)
        self.assertEqual(res.data['streak_days'], 1)
        log = PracticeLog.objects.get(pk=res.data['id'])
        self.assertEqual(log.kind, 'guided')
        self.assertEqual(log.minutes, 20)
        self.assertEqual(log.date, timezone.localdate(started))
        self.assertEqual(res.data['log']['practice_title'],
                         'Balanced-State Practice')

    def test_timer_and_hand_logs_need_no_practice(self):
        for kind in ('timer', 'logged'):
            res = self.client.post(f'{API}practice/log/', {
                'kind': kind, 'minutes': 15, 'mood': 'calm',
                'note': 'Mind wandered less after the counting.',
            }, format='json', **self._auth())
            self.assertEqual(res.status_code, 201, res.data)
            log = PracticeLog.objects.get(pk=res.data['id'])
            self.assertIsNone(log.practice)
            self.assertEqual(log.kind, kind)
            self.assertEqual(log.mood, 'calm')

    def test_log_validation(self):
        auth = self._auth()
        url = f'{API}practice/log/'
        # A guided session needs its practice.
        self.assertEqual(self.client.post(
            url, {'kind': 'guided', 'minutes': 5}, format='json',
            **auth).status_code, 400)
        # A sitting needs a length.
        self.assertEqual(self.client.post(
            url, {'kind': 'timer'}, format='json', **auth).status_code, 400)
        # Only the five moods.
        self.assertEqual(self.client.post(
            url, {'kind': 'timer', 'minutes': 5, 'mood': 'ecstatic'},
            format='json', **auth).status_code, 400)
        # Not in the future.
        future = timezone.now() + timedelta(hours=2)
        self.assertEqual(self.client.post(
            url, {'kind': 'timer', 'minutes': 5,
                  'started_at': future.isoformat()},
            format='json', **auth).status_code, 400)
        # Not a locked practice (D-167).
        self.assertEqual(self.client.post(
            url, {'kind': 'guided', 'practice_id': self.sitting.pk},
            format='json', **auth).status_code, 403)

    def test_old_app_mark_done_is_a_hand_log(self):
        res = self.client.post(f'{API}practice/log/',
                               {'practice_id': self.free.pk},
                               format='json', **self._auth())
        self.assertEqual(res.status_code, 201)
        log = PracticeLog.objects.get(pk=res.data['id'])
        self.assertEqual(log.kind, 'logged')
        self.assertEqual(log.minutes, 10)

    def test_mood_and_note_are_added_cleared_and_deleted(self):
        log = PracticeLog.objects.create(
            contact=self.student, practice=self.free, kind='guided',
            date=timezone.localdate(), minutes=10)
        url = f'{API}practice/logs/{log.pk}/'
        res = self.client.patch(url, {'mood': 'steady', 'note': 'Calmer.'},
                                format='json', **self._auth())
        self.assertEqual(res.status_code, 200)
        log.refresh_from_db()
        self.assertEqual((log.mood, log.note), ('steady', 'Calmer.'))
        # An empty note deletes the note.
        self.client.patch(url, {'note': ''}, format='json', **self._auth())
        log.refresh_from_db()
        self.assertEqual(log.note, '')
        self.assertEqual(log.mood, 'steady')
        res = self.client.delete(url, **self._auth())
        self.assertEqual(res.status_code, 204)
        self.assertFalse(PracticeLog.objects.filter(pk=log.pk).exists())

    def test_logs_are_private_to_their_member(self):
        log = PracticeLog.objects.create(
            contact=self.student, kind='timer', date=timezone.localdate(),
            minutes=10, note='Mine.')
        url = f'{API}practice/logs/{log.pk}/'
        other = self._auth(self.other)
        self.assertEqual(self.client.patch(
            url, {'note': 'x'}, format='json', **other).status_code, 404)
        self.assertEqual(self.client.delete(url, **other).status_code, 404)
        self.assertEqual(self.client.delete(url).status_code, 401)
        log.refresh_from_db()
        self.assertEqual(log.note, 'Mine.')


class StepsAndFormTests(APITestCase):
    def setUp(self):
        self.staff = get_user_model().objects.create_user(
            username='staff-steps', email='staff-steps@jcf.org', password='x')
        self.client.force_login(self.staff)

    def test_step_validation(self):
        validate_steps([{'title': 'Settle'}, {'title': 'Breathe',
                                              'start_seconds': 60}])
        for bad in (
            'Settle',
            [{'detail': 'no title'}],
            [{'title': 'A', 'start_seconds': 60},
             {'title': 'B', 'start_seconds': 30}],
            [{'title': 'A', 'start_seconds': -1}],
            [{'title': 'A', 'colour': 'blue'}],
        ):
            with self.assertRaises(ValidationError):
                validate_steps(bad)

    def test_steps_text_round_trip(self):
        steps = text_to_steps(
            '0:00 | Settle | posture and arrival\n'
            '3:00 | Even breath\n\n'
            'Rest in balance')
        self.assertEqual(steps, [
            {'title': 'Settle', 'detail': 'posture and arrival',
             'start_seconds': 0},
            {'title': 'Even breath', 'start_seconds': 180},
            {'title': 'Rest in balance'},
        ])
        self.assertEqual(text_to_steps(steps_to_text(steps)), steps)
        with self.assertRaises(ValidationError):
            text_to_steps('3 minutes | Settle')

    def test_dashboard_form_saves_the_new_fields(self):
        series = TeachingSeries.objects.create(
            title='Journey', slug='journey-form', is_published=True)
        level = TeachingModule.objects.create(
            series=series, title='Awareness', order=1)
        res = self.client.post(reverse('practices:practice_create'), {
            'title': 'Even Breath', 'category': 'breath', 'minutes': 12,
            'audience': 'students', 'order': 0, 'is_active': 'on',
            'guide': 'Dr. Baffour Jan', 'languages': ['english', 'twi'],
            'level': level.pk,
            'steps_text': '0:00 | Settle\n2:00 | Count | in fours',
        })
        self.assertEqual(res.status_code, 302)
        practice = Practice.objects.get(title='Even Breath')
        self.assertEqual(practice.guide, 'Dr. Baffour Jan')
        self.assertEqual(practice.languages, ['english', 'twi'])
        self.assertEqual(practice.level, level)
        self.assertEqual(practice.steps[1], {
            'title': 'Count', 'detail': 'in fours', 'start_seconds': 120})

        page = self.client.get(
            reverse('practices:practice_update', args=[practice.pk]))
        self.assertContains(page, 'name="steps_text"')
        self.assertContains(page, '2:00 | Count | in fours')
        self.assertContains(page, 'name="guide"')
        self.assertContains(page, 'name="level"')

    def test_dashboard_form_rejects_a_bad_step_line(self):
        res = self.client.post(reverse('practices:practice_create'), {
            'title': 'Bad Steps', 'category': 'breath', 'minutes': 12,
            'audience': 'members', 'order': 0,
            'steps_text': 'soon | Settle',
        })
        self.assertEqual(res.status_code, 200)
        self.assertFalse(Practice.objects.filter(title='Bad Steps').exists())


class CategoryMigrationTests(APITestCase):
    def test_old_categories_map_to_the_design_four(self):
        migration = import_module(
            'practices.migrations.0005_map_practice_categories')
        self.assertEqual(migration.FORWARD, {
            'breathing': 'breath', 'morning': 'meditation',
            'reflection': 'meditation', 'general': 'meditation'})
        practice = Practice.objects.create(title='Old Breathing')
        Practice.objects.filter(pk=practice.pk).update(category='breathing')
        migration._remap(migration.FORWARD)(django_apps, None)
        practice.refresh_from_db()
        self.assertEqual(practice.category, 'breath')
