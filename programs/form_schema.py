"""The programme's registration questions (`Program.form_schema`, D-226).

A field: {"name", "label", "type", "required", "options", "per_person",
"prefill", "help"}.

- type: text, textarea, number, email, phone, yes_no, choice (default text;
  an unknown type is treated as text so an older app keeps working).
- options: the choices of a `choice` field.
- per_person: asked of every participant (the booker on step 1, the others
  on the participant sheet); otherwise asked once per registration.
- prefill: a contact field the app starts the answer from (`phone`,
  `email`, `full_name`, `residence`, `country`, `profession`, `gender`).

`validate_answers` is what the register endpoint runs: it returns the
cleaned answers and the errors by field name.
"""
import re

TYPES = ('text', 'textarea', 'number', 'email', 'phone', 'yes_no', 'choice')
PREFILL_FIELDS = ('full_name', 'phone', 'email', 'residence', 'country', 'profession', 'gender')

_EMAIL = re.compile(r'^[^@\s]+@[^@\s]+\.[^@\s]+$')
_PHONE = re.compile(r'^\+?[0-9 ()\-]{6,20}$')
_YES = ('yes', 'true', '1', 'on')
_NO = ('no', 'false', '0', 'off')


def fields(schema, per_person=None):
    """The schema's well-formed fields; [per_person] True/False selects
    one kind, None both."""
    out = []
    for field in schema or []:
        if not isinstance(field, dict) or not str(field.get('name') or '').strip():
            continue
        if per_person is not None and bool(field.get('per_person')) != per_person:
            continue
        out.append(field)
    return out


def field_type(field):
    kind = str(field.get('type') or 'text').strip().lower()
    return kind if kind in TYPES else 'text'


def _empty(value):
    return value is None or (isinstance(value, str) and not value.strip())


def clean_value(field, value):
    """-> (cleaned value, error code or None). Codes: required, invalid,
    choice."""
    kind = field_type(field)
    if _empty(value):
        return ('', 'required') if field.get('required') else ('', None)
    if kind == 'yes_no':
        if isinstance(value, bool):
            return value, None
        text = str(value).strip().lower()
        if text in _YES:
            return True, None
        if text in _NO:
            return False, None
        return value, 'invalid'
    text = str(value).strip()
    if kind == 'number':
        try:
            number = float(text)
        except ValueError:
            return text, 'invalid'
        return (int(number) if number.is_integer() else number), None
    if kind == 'email':
        return (text, None) if _EMAIL.match(text) else (text, 'invalid')
    if kind == 'phone':
        return (text, None) if _PHONE.match(text) else (text, 'invalid')
    if kind == 'choice':
        options = [str(o) for o in field.get('options') or []]
        return (text, None) if not options or text in options else (text, 'choice')
    limit = 2000 if kind == 'textarea' else 500
    return text[:limit], None


def validate_answers(schema, answers, per_person=False):
    """-> (cleaned, errors). Answers to fields not in the schema are
    dropped; an unanswered optional field is left out."""
    answers = answers if isinstance(answers, dict) else {}
    cleaned, errors = {}, {}
    for field in fields(schema, per_person=per_person):
        name = field['name']
        value, error = clean_value(field, answers.get(name))
        if error:
            errors[name] = error
        elif not _empty(value) or isinstance(value, bool):
            cleaned[name] = value
    return cleaned, errors


def prefill(schema, contact):
    """The booker's starting answers (7.8): their latest registration's
    answers for questions with the same name, then the contact fields
    named by `prefill`. Strings, as the app's fields take them."""
    if contact is None:
        return {}
    from .models import Registration  # avoid a cycle at import

    names = {f['name'] for f in fields(schema)}
    out = {}
    latest = (Registration.objects.filter(contact=contact).order_by('-created_at')
              .prefetch_related('participants').first())
    if latest is not None:
        for source in (latest.answers or {},
                       next((p.answers for p in latest.participants.all() if p.position == 1), {}) or {}):
            for key, value in source.items():
                if key in names and not _empty(value):
                    out[key] = value
    for field in fields(schema):
        source = field.get('prefill')
        if source in PREFILL_FIELDS:
            value = getattr(contact, source, '')
            if not _empty(str(value or '')):
                out[field['name']] = str(value)
    return out
