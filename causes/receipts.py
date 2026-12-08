"""Donation receipts and the yearly giving summary (designs 18.11, 18.20).

Numbers are DR-YYYY-NNNNN, a sequence of their own (D-294), separate from
programme registration receipts (R-YYYY-NNNNN, D-201), so finance can tell
gifts from fees at a glance and neither sequence has gaps from the other.
A completed gift gets its number when it is recorded (`issue_number`); a
gift recorded by the office, or before receipts existed, gets one the first
time its receipt is asked for.

Receipts are "for your records" (D-68): no tax wording, since JCF does not
issue tax-deductible receipts. The PDFs follow the registration receipt
(programs/receipts.py: reportlab, the certificate fonts), drawn on each
request so nothing is stored. English only, like certificates (D-194).
"""
import io
from decimal import Decimal

from django.db import transaction
from django.db.models import F
from django.utils import timezone

from .models import Donation, DonationReceiptCounter

FOR_YOUR_RECORDS = 'For your records. Thank you for your generosity.'

CHANNELS = {
    'card': 'Card',
    'mobile_money': 'Mobile money',
    'bank': 'Bank',
    'bank_transfer': 'Bank transfer',
    'ussd': 'USSD',
    'qr': 'QR',
}


def format_number(year, number):
    return f'DR-{year}-{number:05d}'


def _next_number(year):
    """Call inside a transaction: the UPDATE holds the counter row until it
    commits, so two gifts never share a number."""
    DonationReceiptCounter.objects.get_or_create(year=year)
    DonationReceiptCounter.objects.filter(year=year).update(last=F('last') + 1)
    return format_number(year, DonationReceiptCounter.objects.get(year=year).last)


def issue_number(donation):
    """Give a completed gift its receipt number, once. Returns the number
    ('' for a gift that is not completed). Safe to call repeatedly and from
    two requests at once: the row is locked and re-read first."""
    if donation.receipt_number:
        return donation.receipt_number
    if donation.status != Donation.Status.COMPLETED:
        return ''
    with transaction.atomic():
        locked = Donation.objects.select_for_update().get(pk=donation.pk)
        if not locked.receipt_number:
            year = timezone.localtime(locked.donated_at).year if locked.donated_at else timezone.localdate().year
            locked.receipt_number = _next_number(year)
            locked.save(update_fields=['receipt_number'])
    donation.receipt_number = locked.receipt_number
    return donation.receipt_number


def payment_method(donation):
    """"Mobile money ••• 4417" / "Card ••• 2290" / "Cash at Accra Centre"."""
    if donation.method == Donation.Method.ONLINE:
        label = CHANNELS.get(donation.payment_channel) or (
            donation.payment_channel.replace('_', ' ').capitalize() or 'Paystack')
        return f'{label} ••• {donation.card_last4}' if donation.card_last4 else label
    label = donation.get_method_display()
    if donation.centre_id:
        return f'{label} at {donation.centre.name}'
    return label


def shown_as(donation):
    return 'Anonymous' if donation.is_anonymous else (donation.donor_name or 'Anonymous')


def _money(currency, value):
    return f'{currency} {Decimal(str(value)):,.2f}'


def _canvas(title):
    from reportlab.lib.pagesizes import A5
    from reportlab.pdfgen import canvas

    from studies.certificates import _register_fonts

    fonts = _register_fonts()
    width, height = A5
    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=(width, height))
    pdf.setTitle(title)
    pdf.setAuthor('Jan Cosmic Foundation')
    return pdf, buffer, fonts, width, height


def render_pdf(donation):
    """-> one gift's receipt as A5 portrait PDF bytes (18.11)."""
    from studies.certificates import BODY, INK, META

    pdf, buffer, (regular, bold, display), width, height = _canvas(
        f'Receipt {donation.receipt_number}')
    left, right = 40, width - 40
    y = height - 56

    def divider(at):
        pdf.setStrokeColorRGB(0xDC / 255, 0xE6 / 255, 0xF7 / 255)
        pdf.line(left, at, right, at)

    def row(at, label, value):
        pdf.setFillColorRGB(*BODY)
        pdf.setFont(regular, 10)
        pdf.drawString(left, at, label)
        pdf.setFillColorRGB(*INK)
        pdf.setFont(bold, 10)
        pdf.drawRightString(right, at, value)

    pdf.setFillColorRGB(*INK)
    pdf.setFont(bold, 13)
    pdf.drawString(left, y, 'JAN COSMIC FOUNDATION')
    pdf.setFillColorRGB(*META)
    pdf.setFont(regular, 9)
    pdf.drawRightString(right, y + 6, 'Donation receipt')
    pdf.setFillColorRGB(*INK)
    pdf.setFont(bold, 12)
    pdf.drawRightString(right, y - 8, donation.receipt_number or '')

    y -= 34
    divider(y)
    y -= 30
    pdf.setFillColorRGB(*META)
    pdf.setFont(regular, 10)
    pdf.drawString(left, y + 12, 'Amount')
    pdf.setFillColorRGB(*INK)
    pdf.setFont(display, 22)
    pdf.drawString(left, y - 10, _money(donation.currency, donation.amount))
    y -= 34
    divider(y)
    y -= 22
    when = timezone.localtime(donation.donated_at)
    rows = [
        ('Date', f'{when.day} {when:%b %Y, %H:%M}'),
        ('Cause', (donation.cause.title if donation.cause else 'Where it is needed most')[:48]),
        ('From', shown_as(donation)[:48]),
        ('Paid by', payment_method(donation)[:48]),
    ]
    if donation.paystack_reference:
        rows.append(('Payment ref.', donation.paystack_reference[:48]))
    elif donation.reference:
        rows.append(('Reference', donation.reference[:48]))
    if donation.status == Donation.Status.REFUNDED:
        rows.append(('Status', 'Refunded'))
    for label, value in rows:
        row(y, label, value)
        y -= 18
    y += 4
    divider(y)

    pdf.setFillColorRGB(*META)
    pdf.setFont(regular, 8)
    pdf.drawString(left, 60, FOR_YOUR_RECORDS)
    pdf.drawString(left, 48, 'Jan Cosmic Foundation · Accra, Ghana')
    pdf.drawString(left, 36, 'Questions about a gift: the finance office.')
    pdf.showPage()
    pdf.save()
    return buffer.getvalue()


def render_summary_pdf(summary, contact_name):
    """-> the year's giving summary as A5 PDF bytes (18.20): the total, the
    total per cause and every gift with its receipt number."""
    from studies.certificates import BODY, INK, META

    year = summary['year']
    pdf, buffer, (regular, bold, display), width, height = _canvas(f'Giving summary {year}')
    left, right = 40, width - 40

    def divider(at):
        pdf.setStrokeColorRGB(0xDC / 255, 0xE6 / 255, 0xF7 / 255)
        pdf.line(left, at, right, at)

    def header():
        top = height - 56
        pdf.setFillColorRGB(*INK)
        pdf.setFont(bold, 13)
        pdf.drawString(left, top, 'JAN COSMIC FOUNDATION')
        pdf.setFillColorRGB(*META)
        pdf.setFont(regular, 9)
        pdf.drawRightString(right, top + 6, 'Giving summary')
        pdf.drawRightString(right, top - 8, f'1 Jan – 31 Dec {year}')
        return top - 34

    def footer():
        pdf.setFillColorRGB(*META)
        pdf.setFont(regular, 8)
        pdf.drawString(left, 48, FOR_YOUR_RECORDS)
        pdf.drawString(left, 36, 'Jan Cosmic Foundation · Accra, Ghana')

    y = header()
    divider(y)
    y -= 18
    pdf.setFillColorRGB(*META)
    pdf.setFont(regular, 10)
    pdf.drawString(left, y, f'Total given by {contact_name}'[:70])
    y -= 24
    pdf.setFillColorRGB(*INK)
    pdf.setFont(display, 22)
    pdf.drawString(left, y, _money(summary['currency'], summary['total']))
    y -= 18
    divider(y)
    y -= 20
    for line in summary['by_cause']:
        label = line['label'] if line['count'] == 1 else f"{line['label']} ({line['count']} gifts)"
        pdf.setFillColorRGB(*BODY)
        pdf.setFont(regular, 10)
        pdf.drawString(left, y, label[:52])
        pdf.setFillColorRGB(*INK)
        pdf.setFont(bold, 10)
        pdf.drawRightString(right, y, _money(summary['currency'], line['amount']))
        y -= 16
    y -= 4
    divider(y)
    y -= 18
    pdf.setFillColorRGB(*INK)
    pdf.setFont(bold, 10)
    pdf.drawString(left, y, f"{summary['count']} gifts")
    y -= 18
    for gift in summary['gifts']:
        if y < 90:
            footer()
            pdf.showPage()
            y = header() - 10
        pdf.setFillColorRGB(*BODY)
        pdf.setFont(regular, 8.5)
        pdf.drawString(left, y, f"{gift['date']}  {gift['receipt_number']}")
        pdf.drawString(left + 150, y, gift['label'][:30])
        pdf.setFillColorRGB(*INK)
        pdf.drawRightString(right, y, _money(summary['currency'], gift['amount']))
        y -= 13
    footer()
    pdf.showPage()
    pdf.save()
    return buffer.getvalue()
