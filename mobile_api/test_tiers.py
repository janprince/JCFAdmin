"""The three tiers, and what each may open."""
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from engagement.models import DailyInspiration
from members.models import Contact
from mobile_api import tiers
from mobile_api.models import MobileToken
from programs.models import Program
from studies.models import Enrolment


def contact(phone, **flags):
    return Contact.objects.create(
        full_name=f'Test {phone}', phone=phone,
        email=f'{phone.strip("+")}@example.com', **flags)


class TierRuleTests(TestCase):
    def setUp(self):
        self.guest = None
        self.member = contact('+233500000001', is_active=True, is_member=True)
        self.student = contact('+233500000002', is_active=True,
                               is_member=True, is_student=True)

    # --- who has an account ---------------------------------------------

    def test_a_guest_has_no_account(self):
        self.assertFalse(tiers.is_signed_in(None))

    def test_a_member_has_an_account(self):
        self.assertTrue(tiers.is_signed_in(self.member))

    def test_an_unflagged_contact_has_no_account(self):
        # A Contact row can exist for someone JCF has not admitted.
        self.assertFalse(tiers.is_signed_in(
            contact('+233500000004', is_active=True)))

    def test_an_inactive_contact_has_no_account(self):
        self.assertFalse(tiers.is_signed_in(
            contact('+233500000005', is_active=False, is_member=True)))

    # --- who opens private material --------------------------------------

    def test_a_member_cannot_open_private(self):
        # The point of the three tiers: membership is not a key to
        # private material. Only studying is.
        self.assertFalse(tiers.can_open_private(self.member))

    def test_a_student_opens_private(self):
        self.assertTrue(tiers.can_open_private(self.student))

    def test_a_student_flag_alone_opens_private(self):
        # Nothing in the database enforces that a student is also a
        # member, so this must not assume the pair.
        self.assertTrue(tiers.can_open_private(
            contact('+233500000006', is_active=True, is_student=True)))

    def test_an_inactive_student_opens_nothing(self):
        self.assertFalse(tiers.can_open_private(
            contact('+233500000007', is_active=False, is_student=True)))

    # --- the ladder -------------------------------------------------------

    def test_each_tier_sees_one_step_further(self):
        self.assertEqual(tiers.attendable_audiences(None), [tiers.PUBLIC])
        self.assertEqual(tiers.attendable_audiences(self.member),
                         [tiers.PUBLIC, tiers.MEMBERS])
        self.assertEqual(tiers.attendable_audiences(self.student),
                         [tiers.PUBLIC, tiers.MEMBERS, tiers.STUDENTS])

    def test_visible_never_exceeds_attendable(self):
        # A guest is not told gated content exists, and nothing should
        # quietly reintroduce advertising a tier the caller cannot open.
        for person in (None, self.member, self.student):
            self.assertEqual(tiers.visible_audiences(person),
                             tiers.attendable_audiences(person))

    def test_may_open_follows_the_ladder(self):
        self.assertTrue(tiers.may_open(tiers.PUBLIC, None))
        self.assertFalse(tiers.may_open(tiers.MEMBERS, None))
        self.assertTrue(tiers.may_open(tiers.MEMBERS, self.member))
        self.assertFalse(tiers.may_open(tiers.STUDENTS, self.member))
        self.assertTrue(tiers.may_open(tiers.STUDENTS, self.student))

    def test_entitlement_is_not_authentication(self):
        # These flags say what a contact may open. Whether they may log
        # in at all is JCFAdmin's question, answered elsewhere.
        self.assertNotIn('login', dir(tiers))


class SignedInHomeTests(TestCase):
    def setUp(self):
        self.url = reverse('mobile_api:student_home')

    def auth(self, person):
        return {'HTTP_AUTHORIZATION':
                f'Bearer {MobileToken.issue(person).access_token}'}

    def test_daily_inspiration_survived_the_merge(self):
        DailyInspiration.objects.create(
            quote='Freedom begins with awareness.', author='Dr. Baffour Jan',
            date=timezone.localdate(), is_published=True)
        person = contact('+233500000010', is_active=True, is_member=True)
        body = self.client.get(self.url, **self.auth(person)).json()
        self.assertEqual(len(body['daily_inspirations']), 1)

    def test_no_enrolment_is_an_empty_section_not_an_error(self):
        person = contact('+233500000012', is_active=True, is_member=True)
        response = self.client.get(self.url, **self.auth(person))
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.json()['primary_enrolment'])


class EnrolmentApprovesContactTests(TestCase):
    """Enrolling someone is JCF saying they belong here."""

    def setUp(self):
        self.program = Program.objects.create(
            title='Foundations', year=2026, starts_on=timezone.localdate())

    def test_enrolling_gives_the_account_flag(self):
        person = contact('+233500000030', is_active=True)
        self.assertFalse(tiers.is_signed_in(person))

        Enrolment.objects.create(contact=person, program=self.program)

        person.refresh_from_db()
        self.assertTrue(person.is_member)
        self.assertTrue(tiers.is_signed_in(person))

    def test_enrolling_does_not_by_itself_open_private_material(self):
        # Being on a programme is not the same as being marked a student,
        # and only staff set that. Worth asserting so the two do not get
        # silently merged later.
        person = contact('+233500000033', is_active=True)
        Enrolment.objects.create(contact=person, program=self.program)

        person.refresh_from_db()
        self.assertFalse(person.is_student)
        self.assertFalse(tiers.can_open_private(person))

    def test_enrolling_does_not_reactivate_a_deactivated_contact(self):
        person = contact('+233500000032', is_active=False)
        Enrolment.objects.create(contact=person, program=self.program)

        person.refresh_from_db()
        self.assertFalse(person.is_active)
        self.assertFalse(tiers.is_signed_in(person))


class SerializerTests(TestCase):
    def test_both_flags_reach_the_app(self):
        # is_member is the account, is_student opens private material.
        from mobile_api.serializers import MemberSerializer
        person = contact('+233500000041', is_active=True,
                         is_member=True, is_student=True)
        data = MemberSerializer(person).data
        self.assertIn('is_member', data)
        self.assertIn('is_student', data)
