"""Learn phase 3 — courses (designs 5.9–5.12).

The catalogue (counts, length, audience badge, category filter and chips,
the member's progress), the course page (modules in order, the five lesson
states, resume and primary action), the lesson-in-a-course position and
resources, and the course progress page. See courses_api.py.
"""
from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from members.models import Contact
from mobile_api.models import MobileToken
from teachings.forms import ResourceFormSet, TeachingForm
from teachings.models import (
    Teaching, TeachingModule, TeachingProgress, TeachingResource,
    TeachingSeries)

API = '/api/mobile/v1'


def make_contact(phone, **flags):
    return Contact.objects.create(
        full_name=f'Test {phone}', phone=phone,
        email=f'{phone.strip("+")}@example.com', is_active=True, **flags)


class CourseFixture(TestCase):
    def setUp(self):
        self.student = make_contact(
            '+233900000701', is_member=True, is_student=True)
        self.member = make_contact('+233900000702', is_member=True)
        self.series = TeachingSeries.objects.create(
            title='Awareness Foundations', category='awareness',
            description='Ten lessons in watching the mind.')
        self.m1 = TeachingModule.objects.create(
            series=self.series, title='Arriving', order=1)
        self.m2 = TeachingModule.objects.create(
            series=self.series, title='The Observer', order=2)
        # Created out of order on purpose: course order is module order,
        # then lesson order.
        self.l3 = self.lesson('The Witnessing Mind', self.m2, 1, 1140)
        self.l1 = self.lesson('Noticing the Noise', self.m1, 1, 960)
        self.l2 = self.lesson('The Space Between', self.m1, 2, 720,
                              media_kind='audio')
        self.l4 = self.lesson('Witnessing in Daily Life', self.m2, 2, 600,
                              prerequisite=self.l3)

    def lesson(self, topic, module, order, seconds, **kwargs):
        kwargs.setdefault('status', Teaching.Status.PUBLISHED)
        return Teaching.objects.create(
            topic=topic, series=self.series, module=module, order=order,
            duration_seconds=seconds, **kwargs)

    def auth(self, contact):
        token = MobileToken.issue(contact)
        return {'HTTP_AUTHORIZATION': f'Bearer {token.access_token}'}

    def progress(self, contact, teaching, percent=0, completed=False,
                 position=None):
        return TeachingProgress.objects.create(
            contact=contact, teaching=teaching, percent=percent,
            completed=completed, position_seconds=position)


class CatalogueTests(CourseFixture):
    def test_guest_card_counts_length_and_audience(self):
        res = self.client.get(f'{API}/series/').json()
        card = res['results'][0]
        self.assertEqual(card['slug'], self.series.slug)
        self.assertEqual(card['category'], 'awareness')
        self.assertEqual(card['lesson_count'], 4)
        self.assertEqual(card['module_count'], 2)
        self.assertEqual(card['total_duration_seconds'], 3420)
        self.assertEqual(card['audience'], 'public')
        self.assertTrue(card['is_free'])
        self.assertIsNone(card['progress'])
        self.assertEqual(res['categories'], [
            {'value': 'awareness', 'label': 'Awareness & foundations',
             'count': 1}])

    def test_private_lessons_change_the_badge_for_who_can_see_them(self):
        self.l4.tier = Teaching.Tier.PREMIUM
        self.l4.save()
        guest = self.client.get(f'{API}/series/').json()['results'][0]
        # A guest is not shown the private lesson (D-129).
        self.assertEqual(guest['lesson_count'], 3)
        self.assertEqual(guest['audience'], 'public')
        member = self.client.get(
            f'{API}/series/', **self.auth(self.member)).json()['results'][0]
        self.assertEqual(member['lesson_count'], 4)
        self.assertEqual(member['audience'], 'mixed')

    def test_all_private_course_reads_students_and_hides_from_guests(self):
        private = TeachingSeries.objects.create(title='InnerSpace Level 2')
        Teaching.objects.create(
            topic='Deep practice', series=private,
            status=Teaching.Status.PUBLISHED, tier=Teaching.Tier.PREMIUM)
        guest = self.client.get(f'{API}/series/').json()['results']
        self.assertNotIn(private.slug, [c['slug'] for c in guest])
        student = self.client.get(
            f'{API}/series/', **self.auth(self.student)).json()['results']
        by_slug = {c['slug']: c for c in student}
        self.assertEqual(by_slug[private.slug]['audience'], 'students')

    def test_category_filter_keeps_every_chip(self):
        TeachingSeries.objects.create(title='Speaking Kindly',
                                      category='communication')
        Teaching.objects.create(
            topic='Listening', series=TeachingSeries.objects.get(
                title='Speaking Kindly'), status=Teaching.Status.PUBLISHED)
        res = self.client.get(f'{API}/series/?category=communication').json()
        self.assertEqual([c['title'] for c in res['results']],
                         ['Speaking Kindly'])
        self.assertEqual({c['value'] for c in res['categories']},
                         {'awareness', 'communication'})

    def test_member_progress_on_the_card(self):
        self.progress(self.student, self.l1, completed=True, percent=100)
        self.progress(self.student, self.l2, percent=40)
        card = self.client.get(
            f'{API}/series/', **self.auth(self.student)).json()['results'][0]
        self.assertEqual(card['progress'], {
            'percent': 25, 'status': 'in_progress',
            'lessons_done': 1, 'lessons_total': 4})


class CourseDetailTests(CourseFixture):
    def url(self):
        return f'{API}/series/{self.series.slug}/'

    def test_modules_in_order_with_positions(self):
        data = self.client.get(self.url()).json()
        self.assertEqual([m['title'] for m in data['modules']],
                         ['Arriving', 'The Observer'])
        self.assertEqual([m['index'] for m in data['modules']], [1, 2])
        lessons = [lesson for m in data['modules'] for lesson in m['lessons']]
        self.assertEqual([lesson['title'] for lesson in lessons], [
            'Noticing the Noise', 'The Space Between',
            'The Witnessing Mind', 'Witnessing in Daily Life'])
        self.assertEqual([lesson['index'] for lesson in lessons], [1, 2, 3, 4])
        self.assertEqual(lessons[2]['module_lesson_index'], 1)
        self.assertEqual(lessons[2]['module_lesson_count'], 2)
        # The flat list older apps read is still there.
        self.assertEqual(len(data['teachings']), 4)

    def test_guest_lessons_are_open_and_start_at_the_first(self):
        data = self.client.get(self.url()).json()
        lessons = [lesson for m in data['modules'] for lesson in m['lessons']]
        self.assertEqual({lesson['status'] for lesson in lessons},
                         {'not_started'})
        self.assertEqual(data['primary_action'], 'start')
        self.assertEqual(data['resume_lesson']['slug'], self.l1.slug)
        self.assertTrue(lessons[0]['is_next'])

    def test_member_sees_the_five_states(self):
        self.l2.tier = Teaching.Tier.PREMIUM
        self.l2.save()
        self.progress(self.member, self.l1, completed=True, percent=100)
        self.progress(self.member, self.l3, percent=35)
        data = self.client.get(self.url(), **self.auth(self.member)).json()
        rows = {lesson['title']: lesson for m in data['modules']
                for lesson in m['lessons']}
        self.assertEqual(rows['Noticing the Noise']['status'], 'completed')
        # Private, and this member is not a student.
        self.assertEqual(rows['The Space Between']['status'], 'locked')
        self.assertEqual(rows['The Space Between']['locked_reason'], 'tier')
        self.assertEqual(rows['The Witnessing Mind']['status'], 'in_progress')
        self.assertEqual(rows['The Witnessing Mind']['progress_percentage'], 35)
        self.assertTrue(rows['The Witnessing Mind']['is_next'])
        self.assertEqual(rows['Witnessing in Daily Life']['status'], 'locked')
        self.assertEqual(
            rows['Witnessing in Daily Life']['locked_reason'], 'prerequisite')
        self.assertEqual(
            rows['Witnessing in Daily Life']['prerequisite'][
                'prerequisite_lesson_slug'], self.l3.slug)
        self.assertEqual(data['primary_action'], 'continue')
        self.assertEqual(data['resume_lesson']['index'], 3)

    def test_completed_course_offers_review_from_the_start(self):
        for lesson in (self.l1, self.l2, self.l3, self.l4):
            self.progress(self.student, lesson, completed=True, percent=100)
        data = self.client.get(self.url(), **self.auth(self.student)).json()
        self.assertEqual(data['primary_action'], 'review')
        self.assertEqual(data['resume_lesson']['slug'], self.l1.slug)
        self.assertEqual(data['progress']['percent'], 100)

    def test_unpublished_course_is_not_found(self):
        self.series.is_published = False
        self.series.save()
        self.assertEqual(self.client.get(self.url()).status_code, 404)

    def test_lessons_in_an_unpublished_module_are_left_out(self):
        self.m2.is_published = False
        self.m2.save()
        data = self.client.get(self.url()).json()
        self.assertEqual(data['lesson_count'], 2)


class LessonInCourseTests(CourseFixture):
    def detail(self, teaching, contact=None):
        headers = self.auth(contact) if contact else {}
        return self.client.get(
            f'{API}/teachings/{teaching.slug}/', **headers).json()

    def test_position_module_and_neighbours(self):
        position = self.detail(self.l3)['series_position']
        self.assertEqual(position['series_slug'], self.series.slug)
        self.assertEqual(position['index'], 3)
        self.assertEqual(position['total'], 4)
        self.assertEqual(position['module_index'], 2)
        self.assertEqual(position['module_title'], 'The Observer')
        self.assertEqual(position['module_lesson_index'], 1)
        self.assertEqual(position['module_lesson_count'], 2)
        self.assertEqual(position['previous']['slug'], self.l2.slug)
        self.assertEqual(position['previous']['index'], 2)
        self.assertEqual(position['next']['slug'], self.l4.slug)
        # The queue follows course order too.
        self.assertEqual([i['slug'] for i in position['items']], [
            self.l1.slug, self.l2.slug, self.l3.slug, self.l4.slug])

    def test_first_and_last_have_one_neighbour(self):
        self.assertIsNone(self.detail(self.l1)['series_position']['previous'])
        self.assertIsNone(self.detail(self.l4)['series_position']['next'])

    def test_resources_follow_the_teaching_tier(self):
        TeachingResource.objects.create(
            teaching=self.l3, title='Witnessing worksheet', kind='pdf',
            url='https://cdn.example/worksheet.pdf', order=1)
        TeachingResource.objects.create(
            teaching=self.l3, title='Reading list', kind='link',
            url='https://example.org/reading', order=2)
        resources = self.detail(self.l3)['resources']
        self.assertEqual([r['title'] for r in resources],
                         ['Witnessing worksheet', 'Reading list'])
        self.assertEqual(resources[0]['kind'], 'pdf')
        self.assertEqual(resources[0]['url'],
                         'https://cdn.example/worksheet.pdf')

        self.l3.tier = Teaching.Tier.PREMIUM
        self.l3.save()
        locked = self.detail(self.l3, self.member)
        self.assertTrue(locked['locked'])
        self.assertNotIn('resources', locked)
        self.assertEqual(len(self.detail(self.l3, self.student)['resources']), 2)


class CourseProgressTests(CourseFixture):
    def url(self):
        return f'{API}/series/{self.series.slug}/progress/'

    def test_signed_in_only(self):
        self.assertIn(self.client.get(self.url()).status_code, (401, 403))

    def test_numbers(self):
        self.progress(self.student, self.l1, completed=True, percent=100)
        self.progress(self.student, self.l2, completed=True, percent=100)
        self.progress(self.student, self.l3, percent=50, position=600)
        data = self.client.get(self.url(), **self.auth(self.student)).json()
        self.assertEqual(data['percent'], 50)
        self.assertEqual(data['lessons_done'], 2)
        self.assertEqual(data['lessons_total'], 4)
        self.assertEqual(data['status'], 'in_progress')
        # 960 + 720 done, half of 1140 under way (D-143).
        self.assertEqual(data['time_spent_seconds'], 960 + 720 + 570)
        self.assertEqual(data['time_left_seconds'], 3420 - 2250)
        self.assertEqual(data['next_lesson']['slug'], self.l3.slug)
        self.assertEqual([m['status'] for m in data['modules']],
                         ['completed', 'in_progress'])
        self.assertEqual(data['modules'][1]['lessons_done'], 0)
        self.assertEqual(data['certificate'],
                         {'available': False, 'eligible': False,
                          'rule': 'lessons', 'code': None, 'status': None})
        self.assertIsNotNone(data['last_activity_at'])
        self.assertGreaterEqual(data['streak_days'], 1)

    def test_locked_module_and_complete_course(self):
        self.progress(self.student, self.l1, completed=True, percent=100)
        self.progress(self.student, self.l2, completed=True, percent=100)
        self.l3.prerequisite = self.l2
        self.l3.save()
        TeachingProgress.objects.filter(teaching=self.l2).update(
            completed=False, percent=10)
        data = self.client.get(self.url(), **self.auth(self.student)).json()
        self.assertEqual(data['modules'][1]['status'], 'locked')

        TeachingProgress.objects.filter(teaching=self.l2).update(
            completed=True, percent=100)
        for lesson in (self.l3, self.l4):
            self.progress(self.student, lesson, completed=True, percent=100)
        data = self.client.get(self.url(), **self.auth(self.student)).json()
        self.assertEqual(data['status'], 'completed')
        self.assertEqual(data['time_left_seconds'], 0)
        self.assertIsNone(data['next_lesson'])
        self.assertTrue(data['certificate']['eligible'])

    def test_stale_activity_has_no_streak(self):
        row = self.progress(self.student, self.l1, percent=20)
        TeachingProgress.objects.filter(pk=row.pk).update(
            last_viewed_at=timezone.now() - timedelta(days=5))
        data = self.client.get(self.url(), **self.auth(self.student)).json()
        self.assertEqual(data['streak_days'], 0)


class ContinueLearningCourseSlugTests(CourseFixture):
    def test_course_destination_carries_the_slug(self):
        self.progress(self.student, self.l1, percent=20)
        data = self.client.get(
            f'{API}/learning/continue/', **self.auth(self.student)).json()
        course = data['active_courses']['results'][0]
        self.assertEqual(course['destination']['slug'], self.series.slug)


class DashboardTests(CourseFixture):
    def test_module_must_belong_to_the_series(self):
        other = TeachingSeries.objects.create(title='Other')
        form = TeachingForm(data={
            'topic': 'Misplaced', 'format': 'lecture', 'language': 'english',
            'status': 'pending', 'series': other.pk, 'module': self.m1.pk,
        }, instance=Teaching())
        self.assertFalse(form.is_valid())
        self.assertIn('module', form.errors)

    def test_resource_needs_a_file_or_a_link(self):
        data = {
            'resources-TOTAL_FORMS': '1', 'resources-INITIAL_FORMS': '0',
            'resources-MIN_NUM_FORMS': '0', 'resources-MAX_NUM_FORMS': '1000',
            'resources-0-order': '1', 'resources-0-title': 'Worksheet',
            'resources-0-kind': 'pdf', 'resources-0-url': '',
        }
        formset = ResourceFormSet(data, instance=self.l1, prefix='resources')
        self.assertFalse(formset.is_valid())
        data['resources-0-url'] = 'https://cdn.example/w.pdf'
        formset = ResourceFormSet(data, instance=self.l1, prefix='resources')
        self.assertTrue(formset.is_valid())
