"""The app's two tiers: guests, and signed-in students.

There used to be three — guest, member, student — and the rules for who
could see and open what were re-derived in six modules, each slightly
differently. There are two now, and the rules live here.

`Contact.is_member` is the approval flag, and the only one this app
reads. It is what the web produces: approving a join-centre request on
the website sets it, and creating an Enrolment sets it too.

`is_student` is NOT read here any more. Nothing ever set it
automatically — staff ticked it by hand — and the ten contacts carrying
it were given `is_member` by migration members.0004 before this changed, so no
one lost access. The column still exists for JCFAdmin's own Students
page and counts; it simply has no bearing on who may use the app.
"""

PUBLIC = 'public'
STUDENTS = 'students'


def is_approved(contact):
    """Whether this contact may open gated content."""
    if contact is None:
        return False
    return bool(contact.is_active and contact.is_member)


def attendable_audiences(contact):
    """What this caller may actually open."""
    return [PUBLIC, STUDENTS] if is_approved(contact) else [PUBLIC]


def visible_audiences(contact):
    """What this caller may see listed.

    The same as what they may open. With three tiers a guest was shown
    member-tier content locked, as a reason to sign in, while
    students-only content was hidden outright. Collapsing the two gated
    tiers into one forced a choice, and this is the strict side of it:
    a guest is never told that gated content exists.

    So a guest's feed is public content only, and the locked-teaser
    prompt no longer appears there. `access.allowed` still carries the
    locked state for everything else — a direct link, a stale cache, or
    a signed-in contact whose approval has lapsed.
    """
    return attendable_audiences(contact)


def may_open(audience, contact):
    """Whether this caller may open a thing with this audience."""
    return audience == PUBLIC or is_approved(contact)
