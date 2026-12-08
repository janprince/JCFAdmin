"""Who may open what.

Three tiers, and the rules live here because they used to be re-derived
in six modules, each slightly differently.

    guest     not signed in          public content
    member    is_member              public + members content, and an account
    student   is_student             all of that, plus private content

`is_member` means JCF has a record of this person and they may sign in.
`is_student` means they are also studying, and it is the only thing that
opens private material. A student is expected to carry both flags — the
website writes is_member on join-centre approval, enrolling writes it
too, and members.0004 gave it to every is_student contact — but nothing
in the database enforces that, so `can_open_private` checks is_student on
its own rather than assuming the pair.

These flags are entitlement, not authentication. Who may log in at all is
a separate question that JCFAdmin owns; do not answer it from here.
"""

PUBLIC = 'public'
MEMBERS = 'members'
STUDENTS = 'students'

# Widest first, so a list index is also a rank.
ALL_AUDIENCES = [PUBLIC, MEMBERS, STUDENTS]


def is_signed_in(contact):
    """Whether this contact has an active account.

    The gate for account features — registering, donating, booking,
    groups, saved progress — rather than for content.
    """
    return bool(contact is not None
                and contact.is_active
                and (contact.is_member or contact.is_student))


def can_open_private(contact):
    """Whether this contact may open private, students-only material."""
    return bool(contact is not None
                and contact.is_active
                and contact.is_student)


def attendable_audiences(contact):
    """What this caller may actually open."""
    if can_open_private(contact):
        return [PUBLIC, MEMBERS, STUDENTS]
    if is_signed_in(contact):
        return [PUBLIC, MEMBERS]
    return [PUBLIC]


def visible_audiences(contact):
    """What this caller may see listed.

    The same as what they may open: a guest is not told that gated
    content exists. `access.allowed` still carries the locked state for a
    direct link, or for a contact whose approval has lapsed.
    """
    return attendable_audiences(contact)


def may_open(audience, contact):
    """Whether this caller may open a thing with this audience."""
    return audience in attendable_audiences(contact)


def has_path_to_private(contact):
    """Whether this caller may be *shown* private material they cannot
    open yet (design 5.1–5.4: "locked items only to readers who have a
    path to them").

    A signed-in member has one — enrolling in the student path at their
    centre opens it — so private teachings are listed to them with a lock
    and the path's name. A guest has no path inside the app, and, as
    `visible_audiences` says, is not told gated content exists.
    """
    return can_open_private(contact) or is_signed_in(contact)
