"""Practice phase 4 — certificates (designs 6.19–6.22, D-168–D-170,
D-191–D-194). See studies/certificates.py and certificates_api.py.
"""
import shutil
import tempfile
from datetime import timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone

from studies import certificates as service
from studies.models import Certificate, CertificateCounter, LevelCompletion
from teachings.models import TeachingProgress, TeachingSeries, Teaching

from .test_journey import API, JourneyFixture

MEDIA = tempfile.mkdtemp(prefix='jcf-cert-tests-')
VERIFY_BASE = 'https://verify.example.org/verify/'


def tearDownModule():
    shutil.rmtree(MEDIA, ignore_errors=True)


@override_settings(CERTIFICATE_VERIFY_BASE_URL=VERIFY_BASE)
class CodeTests(TestCase):
    def test_format_pads_to_four_digits_and_grows(self):
        self.assertEqual(service.format_code(2026, 7), 'JCF-C-2026-0007')
        self.assertEqual(service.format_code(2026, 418), 'JCF-C-2026-0418')
        self.assertEqual(service.format_code(2026, 12345), 'JCF-C-2026-12345')

    def test_find_code_reads_bare_ids_and_links(self):
        self.assertEqual(service.find_code('jcf-c-2026-0418'),
                         'JCF-C-2026-0418')
        self.assertEqual(
            service.find_code('https://www.jancosmicfoundation.org/verify/'
                              'JCF-C-2026-0418'),
            'JCF-C-2026-0418')
        self.assertEqual(
            service.find_code('https://api.example.org/verify/JCF-C-2026-0418/'),
            'JCF-C-2026-0418')
        self.assertIsNone(service.find_code('JCF-2026-0418'))
        self.assertIsNone(service.find_code(''))

    def test_numbers_run_per_year(self):
        self.assertEqual(service.next_number(2026), 1)
        self.assertEqual(service.next_number(2026), 2)
        self.assertEqual(service.next_number(2027), 1)
        self.assertEqual(CertificateCounter.objects.get(year=2026).last, 2)

    def test_verify_url_uses_the_setting(self):
        self.assertEqual(service.verify_url('JCF-C-2026-0001'),
                         f'{VERIFY_BASE}JCF-C-2026-0001')


@override_settings(MEDIA_ROOT=MEDIA, CERTIFICATE_VERIFY_BASE_URL=VERIFY_BASE)
class CertificateFixture(JourneyFixture):
    def complete_level_one(self):
        self.done(self.a1, self.a2)
        return self.client.get(f'{API}/journey/', **self.auth()).json()

    def start_level_two_days_ago(self):
        # Practice days count from the level's start (D-187).
        TeachingProgress.objects.filter(
            contact=self.student, teaching__module=self.m2).update(
                created_at=timezone.now() - timedelta(days=3))

    def level_one_certificate(self):
        return Certificate.objects.get(
            contact=self.student, module=self.m1, kind='level')


class LevelIssuingTests(CertificateFixture):
    def test_a_completed_level_gets_one_certificate(self):
        self.complete_level_one()
        cert = self.level_one_certificate()
        year = timezone.now().year
        self.assertRegex(cert.code, rf'^JCF-C-{year}-\d{{4}}$')
        self.assertEqual(cert.title, 'Level 1 · Grounding')
        self.assertEqual(cert.context_title, 'InnerSpace Programme')
        self.assertEqual(cert.holder_name, 'Kwame Boateng')
        self.assertEqual(cert.level_number, 1)
        self.assertEqual(cert.series, self.series)
        self.assertEqual(
            cert.level_completion,
            LevelCompletion.objects.get(contact=self.student, module=self.m1))

    def test_issuing_is_idempotent(self):
        self.complete_level_one()
        first = self.level_one_certificate()
        for _ in range(3):
            self.client.get(f'{API}/journey/', **self.auth())
            self.client.get(f'{API}/journey/completed/', **self.auth())
        self.assertEqual(Certificate.objects.filter(
            contact=self.student, kind='level').count(), 1)
        self.assertEqual(self.level_one_certificate().code, first.code)
        completion = LevelCompletion.objects.get(
            contact=self.student, module=self.m1)
        again, created = service.issue_level_certificate(completion, 1)
        self.assertFalse(created)
        self.assertEqual(again.pk, first.pk)

    def test_a_completion_from_before_certificates_is_backfilled(self):
        LevelCompletion.objects.create(
            contact=self.student, module=self.m1, enrolment=self.enrolment,
            lessons_done=2)
        self.client.get(f'{API}/journey/completed/', **self.auth())
        self.assertTrue(Certificate.objects.filter(
            contact=self.student, module=self.m1).exists())

    def test_two_certificates_take_consecutive_numbers(self):
        self.complete_level_one()
        self.done(self.b1, self.b2)
        self.start_level_two_days_ago()
        self.practise([0, 1, 2])
        self.client.get(f'{API}/journey/', **self.auth())
        numbers = sorted(Certificate.objects.filter(
            contact=self.student).values_list('number', flat=True))
        self.assertEqual(numbers, [1, 2])

    def test_completed_levels_carry_the_certificate_code(self):
        self.complete_level_one()
        res = self.client.get(f'{API}/journey/completed/',
                              **self.auth()).json()
        row = res['results'][0]
        self.assertEqual(row['certificate_code'],
                         self.level_one_certificate().code)
        self.assertEqual(row['certificate_status'], 'valid')

    def test_level_detail_carries_the_certificate_code(self):
        self.complete_level_one()
        res = self.client.get(f'{API}/journey/levels/{self.m1.id}/',
                              **self.auth()).json()
        self.assertEqual(res['certificate_code'],
                         self.level_one_certificate().code)

    def test_an_unfinished_level_has_no_certificate(self):
        self.done(self.a1)
        self.client.get(f'{API}/journey/', **self.auth())
        self.assertFalse(Certificate.objects.exists())


class CourseIssuingTests(CertificateFixture):
    def setUp(self):
        super().setUp()
        # A course outside the enrolment: lessons only.
        self.course = TeachingSeries.objects.create(
            title='Awareness Foundations', slug='awareness-foundations',
            is_published=True)
        self.l1 = Teaching.objects.create(
            topic='One', series=self.course, order=1,
            status=Teaching.Status.PUBLISHED, duration_seconds=300)
        self.l2 = Teaching.objects.create(
            topic='Two', series=self.course, order=2,
            status=Teaching.Status.PUBLISHED, duration_seconds=300)

    def complete(self, lesson):
        return self.client.post(
            f'{API}/learning/lessons/{lesson.id}/progress/',
            {'percent': 100}, format='json', **self.auth())

    def test_finishing_every_lesson_issues_a_course_certificate(self):
        self.complete(self.l1)
        self.assertFalse(Certificate.objects.filter(kind='course').exists())
        self.complete(self.l2)
        cert = Certificate.objects.get(kind='course', series=self.course)
        self.assertEqual(cert.title, 'Awareness Foundations')
        self.assertEqual(cert.holder_name, 'Kwame Boateng')
        self.complete(self.l2)
        self.assertEqual(
            Certificate.objects.filter(kind='course').count(), 1)

    def test_course_progress_shows_the_certificate(self):
        for lesson in (self.l1, self.l2):
            TeachingProgress.objects.create(
                contact=self.student, teaching=lesson, percent=100,
                completed=True)
        res = self.client.get(
            f'{API}/series/{self.course.slug}/progress/',
            **self.auth()).json()
        cert = Certificate.objects.get(kind='course', series=self.course)
        self.assertTrue(res['certificate']['available'])
        self.assertEqual(res['certificate']['code'], cert.code)
        self.assertEqual(res['certificate']['status'], 'valid')

    def test_the_enrolment_course_needs_every_level_complete(self):
        # Every lesson of the journey done, but level 2 still lacks its
        # practice days (D-191).
        self.done(self.a1, self.a2, self.b1, self.b2, self.c1)
        self.assertFalse(service.course_is_complete(self.student, self.series))
        self.assertIsNone(
            service.sync_course_certificate(self.student, self.series))
        self.start_level_two_days_ago()
        self.practise([0, 1, 2])
        self.client.get(f'{API}/journey/', **self.auth())
        self.assertTrue(service.course_is_complete(self.student, self.series))
        self.assertIsNotNone(
            service.sync_course_certificate(self.student, self.series))


class HolderEndpointTests(CertificateFixture):
    def test_list_newest_first_with_the_level_in_progress(self):
        self.complete_level_one()
        res = self.client.get(f'{API}/certificates/', **self.auth()).json()
        self.assertEqual(len(res['results']), 1)
        row = res['results'][0]
        self.assertEqual(row['status'], 'valid')
        self.assertEqual(row['kind'], 'level')
        self.assertEqual(row['verify_url'], f'{VERIFY_BASE}{row["code"]}')
        self.assertEqual(res['next_level']['number'], 2)

    def test_signed_out_is_refused(self):
        self.assertIn(self.client.get(f'{API}/certificates/').status_code,
                      (401, 403))

    def test_detail_is_the_owners_only(self):
        self.complete_level_one()
        code = self.level_one_certificate().code
        res = self.client.get(f'{API}/certificates/{code}/', **self.auth())
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()['holder_name'], 'Kwame Boateng')
        from members.models import Contact
        other = Contact.objects.create(
            full_name='Ama Mensah', phone='+233200000802',
            email='ama-cert@example.com', is_active=True, is_member=True)
        res = self.client.get(f'{API}/certificates/{code}/',
                              **self.auth(other))
        self.assertEqual(res.status_code, 404)

    def test_pdf_is_made_once_and_cached_per_revision(self):
        self.complete_level_one()
        cert = self.level_one_certificate()
        with mock.patch.object(service, 'render_pdf',
                               wraps=service.render_pdf) as render:
            res = self.client.get(f'{API}/certificates/{cert.code}/pdf/',
                                  **self.auth())
            self.assertEqual(res.status_code, 200)
            self.assertEqual(res['Content-Type'], 'application/pdf')
            self.assertIn(f'Certificate-{cert.code}.pdf',
                          res['Content-Disposition'])
            self.assertTrue(b''.join(res.streaming_content)
                            .startswith(b'%PDF'))
            self.client.get(f'{API}/certificates/{cert.code}/pdf/',
                            **self.auth())
            self.assertEqual(render.call_count, 1)
            cert.refresh_from_db()
            self.assertEqual(cert.pdf_revision, 1)
            service.reissue_snapshot(cert)
            self.client.get(f'{API}/certificates/{cert.code}/pdf/',
                            **self.auth())
            self.assertEqual(render.call_count, 2)

    def test_a_revoked_certificate_is_shown_but_its_pdf_refused(self):
        self.complete_level_one()
        cert = service.revoke(self.level_one_certificate(), 'Issued in error')
        res = self.client.get(f'{API}/certificates/', **self.auth()).json()
        self.assertEqual(res['results'][0]['status'], 'revoked')
        res = self.client.get(f'{API}/certificates/{cert.code}/pdf/',
                              **self.auth())
        self.assertEqual(res.status_code, 410)


class VerifyTests(CertificateFixture):
    def test_public_json_shows_only_name_title_date_and_status(self):
        self.complete_level_one()
        cert = self.level_one_certificate()
        res = self.client.get(f'{API}/verify/{cert.code.lower()}/')
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(body['status'], 'valid')
        self.assertEqual(body['holder_name'], 'Kwame Boateng')
        self.assertEqual(
            set(body), {'code', 'status', 'holder_name', 'title',
                        'context_title', 'issued_at'})

    def test_revoked_says_so(self):
        self.complete_level_one()
        cert = service.revoke(self.level_one_certificate())
        body = self.client.get(f'{API}/verify/{cert.code}/').json()
        self.assertEqual(body['status'], 'revoked')
        service.restore(cert)
        body = self.client.get(f'{API}/verify/{cert.code}/').json()
        self.assertEqual(body['status'], 'valid')

    def test_unknown_ids_reveal_nothing(self):
        res = self.client.get(f'{API}/verify/JCF-C-2026-9999/')
        self.assertEqual(res.status_code, 404)
        self.assertEqual(res.json(), {'status': 'not_found',
                                      'code': 'JCF-C-2026-9999'})
        res = self.client.get(f'{API}/verify/not-a-code/')
        self.assertEqual(res.status_code, 404)

    def test_public_page_renders_each_state(self):
        self.complete_level_one()
        cert = self.level_one_certificate()
        res = self.client.get(f'/verify/{cert.code}/')
        self.assertContains(res, 'This certificate is genuine')
        self.assertContains(res, 'Kwame Boateng')
        self.assertNotContains(res, 'kwame-journey@example.com')
        service.revoke(cert)
        self.assertContains(self.client.get(f'/verify/{cert.code}/'),
                            'This certificate has been revoked')
        self.assertContains(self.client.get('/verify/JCF-C-2026-9999/'),
                            "We couldn't find this certificate",
                            status_code=404)
        res = self.client.get('/verify/', {'code': cert.code.lower()})
        self.assertRedirects(res, f'/verify/{cert.code}/',
                             fetch_redirect_response=False)


class DashboardTests(CertificateFixture):
    def setUp(self):
        super().setUp()
        self.complete_level_one()
        self.cert = self.level_one_certificate()
        self.staff = get_user_model().objects.create_user(
            username='staff-cert', email='staff-cert@example.com',
            password='pw-12345678')

    def test_staff_only(self):
        res = self.client.get('/students/certificates/')
        self.assertEqual(res.status_code, 302)
        res = self.client.post(f'/students/certificates/{self.cert.pk}/revoke/')
        self.assertEqual(res.status_code, 302)
        self.cert.refresh_from_db()
        self.assertIsNone(self.cert.revoked_at)

    def test_search_revoke_and_restore(self):
        self.client.force_login(self.staff)
        res = self.client.get('/students/certificates/', {'q': 'kwame'})
        self.assertContains(res, self.cert.code)
        res = self.client.get('/students/certificates/', {'q': 'nobody'})
        self.assertNotContains(res, self.cert.code)
        self.client.post(f'/students/certificates/{self.cert.pk}/revoke/',
                         {'reason': 'Duplicate'})
        self.cert.refresh_from_db()
        self.assertIsNotNone(self.cert.revoked_at)
        self.assertEqual(self.cert.revoked_reason, 'Duplicate')
        self.assertEqual(self.cert.revoked_by, self.staff)
        res = self.client.get('/students/certificates/', {'status': 'revoked'})
        self.assertContains(res, self.cert.code)
        self.client.post(f'/students/certificates/{self.cert.pk}/restore/')
        self.cert.refresh_from_db()
        self.assertIsNone(self.cert.revoked_at)

    def test_revoke_needs_post(self):
        self.client.force_login(self.staff)
        res = self.client.get(f'/students/certificates/{self.cert.pk}/revoke/')
        self.assertEqual(res.status_code, 405)
