"""Practice phase 3 — the journey & levels (designs 6.11–6.15, 6.18).

Levels are the enrolment series' modules (D-06 proposal); a level is
complete when its lessons, practice days and reflection are done (D-07
working rule, D-187); opening is the lesson prerequisite (D-142, D-188).
See journey.py and journey_api.py.
"""
from datetime import timedelta

from django.utils import timezone
from rest_framework.test import APITestCase

from engagement.models import Notification
from members.models import Contact
from practices.models import Practice, PracticeLog
from programs.models import Program
from staff_mgmt.models import Worker
from studies.models import (Enrolment, LevelCompletion,
                            LevelOpenSubscription, Mentorship,
                            PracticeAssignment)
from teachings.forms import ModuleFormSet
from teachings.models import (Teaching, TeachingModule, TeachingProgress,
                              TeachingSeries)

from .models import MobileToken

API = '/api/mobile/v1'


class JourneyFixture(APITestCase):
    def setUp(self):
        self.student = Contact.objects.create(
            full_name='Kwame Boateng', phone='+233200000801',
            email='kwame-journey@example.com', is_active=True,
            is_member=True, is_student=True)
        self.program = Program.objects.create(
            title='InnerSpace Programme', year=2026, audience='students',
            is_published=True)
        self.series = TeachingSeries.objects.create(
            title='InnerSpace Journey', slug='innerspace-journey')
        self.m1 = TeachingModule.objects.create(
            series=self.series, title='Grounding', order=1,
            summary='Arrive in the body.')
        self.m2 = TeachingModule.objects.create(
            series=self.series, title='Awareness & Balance', order=2,
            required_practice_days=3, icon='lotus')
        self.m3 = TeachingModule.objects.create(
            series=self.series, title='Emotional Resilience', order=3)
        self.a1 = self.lesson('What is grounding?', self.m1, 1)
        self.a2 = self.lesson('Feet on the earth', self.m1, 2)
        self.b1 = self.lesson('Noticing inner states', self.m2, 1,
                              prerequisite=self.a2)
        self.b2 = self.lesson('Reflection: my patterns', self.m2, 2,
                              lesson_type=Teaching.LessonType.REFLECTION)
        self.m2.reflection_lesson = self.b2
        self.m2.save()
        self.c1 = self.lesson('Meeting strong feelings', self.m3, 1,
                              prerequisite=self.b2)
        self.enrolment = Enrolment.objects.create(
            contact=self.student, program=self.program, series=self.series,
            cohort='Accra Centre', is_primary=True)

    def lesson(self, topic, module, order, **kwargs):
        kwargs.setdefault('status', Teaching.Status.PUBLISHED)
        return Teaching.objects.create(
            topic=topic, series=self.series, module=module, order=order,
            duration_seconds=600, **kwargs)

    def auth(self, contact=None):
        token = MobileToken.issue(contact or self.student)
        return {'HTTP_AUTHORIZATION': f'Bearer {token.access_token}'}

    def done(self, *lessons):
        for lesson in lessons:
            TeachingProgress.objects.update_or_create(
                contact=self.student, teaching=lesson,
                defaults={'percent': 100, 'completed': True})

    def practise(self, days_ago_list):
        today = timezone.localdate()
        for days_ago in days_ago_list:
            PracticeLog.objects.create(
                contact=self.student, date=today - timedelta(days=days_ago),
                minutes=10)


class JourneyMapTests(JourneyFixture):
    def test_fresh_student_is_on_level_one_with_the_rest_locked(self):
        res = self.client.get(f'{API}/journey/', **self.auth()).json()
        self.assertTrue(res['has_journey'])
        self.assertEqual(res['level_number'], 1)
        self.assertEqual(res['level_count'], 3)
        self.assertEqual(
            [lv['state'] for lv in res['levels']],
            ['current', 'locked', 'locked'])
        self.assertEqual(res['levels'][0]['summary'], 'Arrive in the body.')
        self.assertEqual(res['levels'][1]['icon'], 'lotus')

    def test_completing_lessons_completes_level_one_and_opens_two(self):
        self.done(self.a1, self.a2)
        res = self.client.get(f'{API}/journey/', **self.auth()).json()
        self.assertEqual(
            [lv['state'] for lv in res['levels']],
            ['done', 'current', 'locked'])
        self.assertEqual(res['level_number'], 2)
        self.assertIsNotNone(res['levels'][0]['completed_at'])
        completion = LevelCompletion.objects.get(
            contact=self.student, module=self.m1)
        self.assertEqual(completion.lessons_done, 2)
        self.assertEqual(completion.enrolment, self.enrolment)

    def test_completion_is_written_once(self):
        self.done(self.a1, self.a2)
        self.client.get(f'{API}/journey/', **self.auth())
        first = LevelCompletion.objects.get(module=self.m1).completed_at
        self.client.get(f'{API}/journey/', **self.auth())
        self.assertEqual(LevelCompletion.objects.filter(
            module=self.m1).count(), 1)
        self.assertEqual(
            LevelCompletion.objects.get(module=self.m1).completed_at, first)

    def test_level_needs_practice_days_and_reflection_too(self):
        self.done(self.a1, self.a2, self.b1, self.b2)
        self.practise([0, 1])  # two of three days
        res = self.client.get(f'{API}/journey/', **self.auth()).json()
        level2 = res['levels'][1]
        self.assertEqual(level2['state'], 'current')
        self.assertLess(level2['percent'], 100)
        self.assertFalse(LevelCompletion.objects.filter(
            module=self.m2).exists())

    def test_practice_days_count_from_the_level_start(self):
        self.done(self.a1, self.a2, self.b1, self.b2)
        # Started level 2 (its lessons) today; earlier practice is not in
        # the window.
        self.practise([5, 6, 7, 0])
        res = self.client.get(
            f'{API}/journey/levels/{self.m2.id}/', **self.auth()).json()
        days = next(r for r in res['requirements']
                    if r['kind'] == 'practice_days')
        self.assertEqual(days['done'], 1)
        self.assertEqual(days['required'], 3)

    def test_all_requirements_complete_level_two(self):
        self.done(self.a1, self.a2, self.b1, self.b2)
        self.practise([0])
        TeachingProgress.objects.filter(
            contact=self.student, teaching__module=self.m2).update(
                created_at=timezone.now() - timedelta(days=3))
        self.practise([1, 2])
        res = self.client.get(f'{API}/journey/', **self.auth()).json()
        self.assertEqual(
            [lv['state'] for lv in res['levels']],
            ['done', 'done', 'current'])
        completion = LevelCompletion.objects.get(module=self.m2)
        self.assertEqual(completion.practice_days, 3)
        self.assertEqual(completion.reflections_done, 1)

    def test_open_course_marks_later_levels_open(self):
        Teaching.objects.filter(pk__in=[self.b1.pk, self.c1.pk]).update(
            prerequisite=None)
        res = self.client.get(f'{API}/journey/', **self.auth()).json()
        self.assertEqual(
            [lv['state'] for lv in res['levels']],
            ['current', 'open', 'open'])

    def test_no_enrolment_is_an_empty_state(self):
        member = Contact.objects.create(
            full_name='Ama Member', phone='+233200000802',
            email='ama-journey@example.com', is_active=True, is_member=True)
        res = self.client.get(f'{API}/journey/', **self.auth(member))
        self.assertEqual(res.status_code, 200)
        self.assertFalse(res.json()['has_journey'])
        self.assertEqual(res.json()['reason'], 'no_enrolment')
        self.assertEqual(res.json()['levels'], [])

    def test_series_without_modules_has_no_levels(self):
        TeachingModule.objects.filter(series=self.series).update(
            is_published=False)
        res = self.client.get(f'{API}/journey/', **self.auth()).json()
        self.assertFalse(res['has_journey'])
        self.assertEqual(res['reason'], 'no_levels')

    def test_guest_is_refused(self):
        res = self.client.get(f'{API}/journey/')
        self.assertIn(res.status_code, (401, 403))


class LevelDetailTests(JourneyFixture):
    def test_requirements_checklist_and_lessons(self):
        self.done(self.a1, self.a2, self.b1)
        Practice.objects.create(
            title='Balanced-State Practice', level=self.m2, minutes=10)
        res = self.client.get(
            f'{API}/journey/levels/{self.m2.id}/', **self.auth()).json()
        self.assertEqual(res['number'], 2)
        self.assertEqual(res['state'], 'current')
        kinds = [r['kind'] for r in res['requirements']]
        self.assertEqual(kinds, ['lessons', 'practice_days', 'reflection'])
        lessons = res['requirements'][0]
        self.assertEqual((lessons['done'], lessons['required']), (1, 2))
        reflection = res['requirements'][2]
        self.assertFalse(reflection['met'])
        self.assertEqual(reflection['title'], 'Reflection: my patterns')
        self.assertEqual(
            [r['slug'] for r in res['lessons']],
            [self.b1.slug, self.b2.slug])
        self.assertEqual(res['lessons'][0]['status'], 'completed')
        self.assertTrue(res['lessons'][1]['is_next'])
        self.assertEqual(res['primary_action'], 'continue')
        self.assertEqual(res['series_slug'], 'innerspace-journey')
        self.assertEqual(
            [p['title'] for p in res['practices']],
            ['Balanced-State Practice'])

    def test_locked_level_says_what_is_left(self):
        self.done(self.a1)
        res = self.client.get(
            f'{API}/journey/levels/{self.m2.id}/', **self.auth()).json()
        self.assertEqual(res['state'], 'locked')
        self.assertIsNone(res['primary_action'])
        unlock = res['unlock']
        self.assertEqual(unlock['after_level'], 1)
        self.assertEqual(unlock['after_title'], 'Grounding')
        self.assertEqual(unlock['lessons_left'], 1)
        self.assertEqual(unlock['prerequisite_title'], 'Feet on the earth')

    def test_level_three_lists_level_two_requirements(self):
        self.done(self.a1, self.a2, self.b1)
        res = self.client.get(
            f'{API}/journey/levels/{self.m3.id}/', **self.auth()).json()
        unlock = res['unlock']
        self.assertEqual(unlock['after_level'], 2)
        self.assertEqual(unlock['lessons_left'], 1)
        self.assertEqual(unlock['practice_days_left'], 3)
        self.assertEqual(unlock['reflection'],
                         {'title': 'Reflection: my patterns', 'done': False})

    def test_level_of_another_series_is_not_found(self):
        other = TeachingSeries.objects.create(title='Elsewhere')
        module = TeachingModule.objects.create(series=other, title='X')
        res = self.client.get(
            f'{API}/journey/levels/{module.id}/', **self.auth())
        self.assertEqual(res.status_code, 404)

    def test_done_level_offers_review(self):
        self.done(self.a1, self.a2)
        res = self.client.get(
            f'{API}/journey/levels/{self.m1.id}/', **self.auth()).json()
        self.assertEqual(res['state'], 'done')
        self.assertEqual(res['primary_action'], 'review')
        self.assertEqual(res['percent'], 100)
        self.assertIsNotNone(res['completion_id'])


class NotifyTests(JourneyFixture):
    def test_subscribe_and_unsubscribe_a_locked_level(self):
        url = f'{API}/journey/levels/{self.m2.id}/notify/'
        res = self.client.post(url, **self.auth())
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.json()['notify'])
        level = self.client.get(
            f'{API}/journey/levels/{self.m2.id}/', **self.auth()).json()
        self.assertTrue(level['notify'])
        res = self.client.delete(url, **self.auth())
        self.assertFalse(res.json()['notify'])
        self.assertFalse(LevelOpenSubscription.objects.exists())

    def test_cannot_wait_for_an_open_level(self):
        res = self.client.post(
            f'{API}/journey/levels/{self.m1.id}/notify/', **self.auth())
        self.assertEqual(res.status_code, 409)

    def test_opening_the_level_sends_one_inbox_notification(self):
        self.client.post(
            f'{API}/journey/levels/{self.m2.id}/notify/', **self.auth())
        self.done(self.a1)
        # Completing the prerequisite through the API syncs the journey.
        res = self.client.post(
            f'{API}/learning/lessons/{self.a2.id}/progress/',
            {'percent': 100}, format='json', **self.auth())
        self.assertEqual(res.status_code, 200)
        notes = Notification.objects.filter(
            contact=self.student, data__type='level_open')
        self.assertEqual(notes.count(), 1)
        self.assertEqual(notes[0].data['type'], 'level_open')
        self.assertEqual(notes[0].data['module_id'], self.m2.id)
        self.assertIsNotNone(
            LevelOpenSubscription.objects.get(module=self.m2).notified_at)
        self.client.get(f'{API}/journey/', **self.auth())
        self.assertEqual(notes.count(), 1)


class CompletedLevelsTests(JourneyFixture):
    def test_completed_levels_with_dates_and_counts(self):
        self.done(self.a1, self.a2)
        res = self.client.get(
            f'{API}/journey/completed/', **self.auth()).json()
        self.assertEqual(len(res['results']), 1)
        row = res['results'][0]
        self.assertEqual(row['number'], 1)
        self.assertEqual(row['title'], 'Grounding')
        self.assertEqual(row['lessons_done'], 2)
        self.assertIsNotNone(row['completion_id'])
        self.assertIsNotNone(row['completed_at'])
        self.assertEqual(res['next']['number'], 2)

    def test_none_completed(self):
        res = self.client.get(
            f'{API}/journey/completed/', **self.auth()).json()
        self.assertEqual(res['results'], [])
        self.assertEqual(res['next']['number'], 1)


class StudentProgressTests(JourneyFixture):
    def test_progress_consolidates_everything(self):
        self.done(self.a1, self.a2)
        self.practise([0, 1, 2])
        practice = Practice.objects.create(title='Morning Stillness')
        PracticeAssignment.objects.create(
            contact=self.student, practice=practice,
            completed_at=timezone.now())
        PracticeAssignment.objects.create(
            contact=self.student, practice=practice)
        mentor_contact = Contact.objects.create(
            full_name='Efua Asante', phone='+233200000803',
            email='efua@example.com', is_active=True)
        Mentorship.objects.create(
            student=self.student,
            mentor=Worker.objects.create(contact=mentor_contact),
            messaging_enabled=True)

        res = self.client.get(
            f'{API}/student/progress/', **self.auth()).json()
        self.assertTrue(res['has_enrolment'])
        self.assertEqual(res['enrolment']['program_title'],
                         'InnerSpace Programme')
        self.assertEqual(res['enrolment']['cohort'], 'Accra Centre')
        self.assertEqual(res['level_number'], 2)
        self.assertEqual(res['level_count'], 3)
        self.assertEqual(res['lessons_done'], 2)
        self.assertEqual(res['lessons_total'], 5)
        self.assertEqual(res['percent'], 40)
        self.assertEqual(res['practice_days'], 3)
        self.assertEqual(res['streak_days'], 3)
        self.assertEqual(
            (res['assignments_done'], res['assignments_required']), (1, 2))
        self.assertEqual(len(res['completed_levels']), 1)
        self.assertEqual(res['mentor']['display_name'], 'Efua Asante')
        self.assertTrue(res['mentor']['messaging_enabled'])

    def test_member_without_enrolment_gets_an_empty_state(self):
        member = Contact.objects.create(
            full_name='Ama Member', phone='+233200000804',
            email='ama-progress@example.com', is_active=True, is_member=True)
        res = self.client.get(f'{API}/student/progress/', **self.auth(member))
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertFalse(data['has_enrolment'])
        self.assertIsNone(data['enrolment'])
        self.assertIsNone(data['level_number'])
        self.assertEqual(data['completed_levels'], [])
        self.assertIsNone(data['mentor'])


class SyncHookTests(JourneyFixture):
    def test_logging_practice_can_complete_a_level(self):
        self.done(self.a1, self.a2, self.b1, self.b2)
        TeachingProgress.objects.filter(
            contact=self.student, teaching__module=self.m2).update(
                created_at=timezone.now() - timedelta(days=3))
        self.practise([1, 2])
        self.client.get(f'{API}/journey/', **self.auth())
        self.assertFalse(
            LevelCompletion.objects.filter(module=self.m2).exists())
        res = self.client.post(
            f'{API}/practice/log/', {'kind': 'logged', 'minutes': 10},
            format='json', **self.auth())
        self.assertIn(res.status_code, (200, 201))
        self.assertTrue(
            LevelCompletion.objects.filter(module=self.m2).exists())


class ModuleFormTests(JourneyFixture):
    def test_reflection_choices_are_this_course_reflections(self):
        formset = ModuleFormSet(instance=self.series)
        field = formset.forms[0].fields['reflection_lesson']
        self.assertEqual(list(field.queryset), [self.b2])
        self.assertIn('required_practice_days', formset.forms[0].fields)
        self.assertIn('summary', formset.forms[0].fields)
        self.assertIn('icon', formset.forms[0].fields)

    def test_module_rejects_a_non_reflection_lesson(self):
        from django.core.exceptions import ValidationError
        self.m3.reflection_lesson = self.a1
        with self.assertRaises(ValidationError):
            self.m3.full_clean()
