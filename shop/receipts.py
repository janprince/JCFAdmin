"""The shop's sales receipt (design 19.21).

A purchase, not a gift: numbered SR-YYYY-NNNNN (its own series, D-306),
titled "JCF Organic · sales receipt", and never listed in My giving.
Prices include any tax, so the receipt shows totals only (D-77). Drawn per
request with reportlab like the donation receipt (causes/receipts.py).
English only, like the other PDFs.
"""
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


def payment_method(order):
    label = CHANNELS.get(order.channel) or (order.channel.replace('_', ' ').capitalize() or 'Paystack')
    return f'{label} ••• {order.last4}' if order.last4 else label


def _money(currency, value):
    return f'{currency} {Decimal(str(value)):,.2f}'


def render_pdf(order):
    """-> the order's sales receipt as A5 portrait PDF bytes."""
    from causes.receipts import _canvas
    from studies.certificates import BODY, INK, META

    pdf, buffer, (regular, bold, display), width, height = _canvas(f'Receipt {order.receipt_number}')
    left, right = 40, width - 40
    y = height - 56

    def divider(at):
        pdf.setStrokeColorRGB(0xDC / 255, 0xE6 / 255, 0xF7 / 255)
        pdf.line(left, at, right, at)

    def row(at, label, value, strong=True):
        pdf.setFillColorRGB(*BODY)
        pdf.setFont(regular, 9.5)
        pdf.drawString(left, at, label[:58])
        pdf.setFillColorRGB(*INK)
        pdf.setFont(bold if strong else regular, 9.5)
        pdf.drawRightString(right, at, value)

    pdf.setFillColorRGB(*INK)
    pdf.setFont(bold, 13)
    pdf.drawString(left, y, 'JAN COSMIC FOUNDATION')
    pdf.setFillColorRGB(*META)
    pdf.setFont(regular, 9)
    pdf.drawRightString(right, y + 6, 'JCF Organic · sales receipt')
    pdf.setFillColorRGB(*INK)
    pdf.setFont(bold, 12)
    pdf.drawRightString(right, y - 8, order.receipt_number or '')

    y -= 34
    divider(y)
    y -= 30
    pdf.setFillColorRGB(*META)
    pdf.setFont(regular, 10)
    pdf.drawString(left, y + 12, 'Total paid')
    pdf.setFillColorRGB(*INK)
    pdf.setFont(display, 22)
    pdf.drawString(left, y - 10, _money(order.currency, order.amount_paid or order.total))
    y -= 34
    divider(y)
    y -= 20
    for item in order.items.all():
        label = f'{item.quantity} × {item.title}' + (f', {item.variant_label}' if item.variant_label else '')
        row(y, label, _money(order.currency, item.line_total), strong=False)
        y -= 16
    if order.fulfilment == 'delivery':
        row(y, f'Delivery · {order.area or order.region}', _money(order.currency, order.delivery_fee),
            strong=False)
    else:
        row(y, 'Centre pickup', 'Free', strong=False)
    y -= 12
    divider(y)
    y -= 20
    when = timezone.localtime(order.paid_at or order.created_at)
    rows = [
        ('Receipt no.', order.receipt_number or ''),
        ('Order', f'{order.reference} · {when.day} {when:%b %Y}'),
        ('Customer', order.name[:48]),
        ('Paid by', payment_method(order)[:48]),
        ('Payment ref.', (order.paystack_reference or '')[:48]),
    ]
    if order.status == 'refunded':
        rows.append(('Status', 'Refunded'))
    for label, value in rows:
        row(y, label, value)
        y -= 18
    y += 4
    divider(y)

    pdf.setFillColorRGB(*META)
    pdf.setFont(regular, 8)
    pdf.drawString(left, 60, 'A purchase from JCF Organic. Prices include any applicable tax.')
    pdf.drawString(left, 48, 'This is not a donation receipt.')
    pdf.drawString(left, 36, 'Jan Cosmic Foundation · Aburi farm, Ghana')
    pdf.showPage()
    pdf.save()
    return buffer.getvalue()
