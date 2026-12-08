"""Registration receipts (design 7.24, D-201).

The number (R-YYYY-NNNNN) is given when the payment is recorded
(programs.services.record_payment). The PDF follows the certificate pattern
(studies/certificates.py, reportlab, the same fonts) but is small enough to
draw on each request, so nothing is stored. English only, like certificates
(D-194).
"""
import io
from decimal import Decimal

from django.utils import timezone

CHANNELS = {
    'card': 'Card',
    'mobile_money': 'Mobile money',
    'bank': 'Bank',
    'bank_transfer': 'Bank transfer',
    'ussd': 'USSD',
    'qr': 'QR',
}


def payment_method(registration):
    """"Mobile money ••• 0824" / "Card ••• 4081" / "Card"."""
    label = CHANNELS.get(registration.payment_channel, registration.payment_channel.replace('_', ' ').capitalize())
    label = label or 'Paystack'
    if registration.card_last4:
        label = f'{label} ••• {registration.card_last4}'
    return label


def receipt_lines(registration):
    """The priced lines; one line for registrations made before lines were
    kept."""
    if registration.price_lines:
        return registration.price_lines
    return [{
        'label': 'Registration', 'unit_amount': str(registration.amount),
        'quantity': 1, 'amount': str(registration.amount),
    }]


def _money(currency, value):
    return f'{currency} {Decimal(str(value)):,.2f}'


def render_pdf(registration):
    """-> the receipt as A5 portrait PDF bytes."""
    from reportlab.lib.pagesizes import A5
    from reportlab.pdfgen import canvas

    from studies.certificates import BODY, INK, META, _register_fonts

    regular, bold, display = _register_fonts()
    width, height = A5
    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=(width, height))
    pdf.setTitle(f'Receipt {registration.receipt_number}')
    pdf.setAuthor('Jan Cosmic Foundation')

    left, right = 40, width - 40
    y = height - 56
    pdf.setFillColorRGB(*INK)
    pdf.setFont(bold, 13)
    pdf.drawString(left, y, 'JAN COSMIC FOUNDATION')
    pdf.setFillColorRGB(*META)
    pdf.setFont(regular, 9)
    pdf.drawRightString(right, y + 6, 'Receipt')
    pdf.setFillColorRGB(*INK)
    pdf.setFont(bold, 12)
    pdf.drawRightString(right, y - 8, registration.receipt_number or '')

    def divider(at):
        pdf.setStrokeColorRGB(0xDC / 255, 0xE6 / 255, 0xF7 / 255)
        pdf.line(left, at, right, at)

    def row(at, label, value, strong=False):
        pdf.setFillColorRGB(*BODY)
        pdf.setFont(regular, 10)
        pdf.drawString(left, at, label)
        pdf.setFillColorRGB(*INK)
        pdf.setFont(bold if strong else regular, 10)
        pdf.drawRightString(right, at, value)

    y -= 30
    divider(y)
    y -= 22
    paid = timezone.localtime(registration.paid_at) if registration.paid_at else None
    row(y, 'Paid on', f'{paid.day} {paid:%b %Y, %H:%M}' if paid else '—', True)
    y -= 18
    row(y, 'Method', payment_method(registration), True)
    y -= 18
    row(y, 'Registration', registration.reference, True)
    y -= 18
    row(y, 'Programme', registration.program.title[:48], True)
    y -= 14
    divider(y)
    y -= 22
    for line in receipt_lines(registration):
        label = line['label']
        if int(line.get('quantity') or 1) > 1:
            label = f"{label} × {line['quantity']}"
        row(y, label[:60], _money(registration.currency, line['amount']))
        y -= 18
    y += 4
    divider(y)
    y -= 26
    pdf.setFillColorRGB(*INK)
    pdf.setFont(bold, 12)
    pdf.drawString(left, y, 'Total paid')
    pdf.setFont(display, 15)
    pdf.drawRightString(right, y, _money(registration.currency, registration.amount_paid or registration.amount))

    pdf.setFillColorRGB(*META)
    pdf.setFont(regular, 8)
    pdf.drawString(left, 48, 'Jan Cosmic Foundation · Accra, Ghana')
    pdf.drawString(left, 36, 'Refunds and changes are handled by your centre.')
    pdf.showPage()
    pdf.save()
    return buffer.getvalue()
