"""PO receipt reminders: read the ERP purchase-line sheet, find what is overdue
or due soon, mail it. Letters Generator card #6, built like the FSSAI one.

The sheet is the ERP's purchase line export. Of its columns only these are
read (order does not matter, the rest are ignored):

    Vendor Name | Purchase Status | No. | Description | Order Date |
    Expected Receipt Date

The mail is two tables, each with the first five of those columns:

    OVERDUE             + Expected Receipt Date + Days Overdue
    DUE IN NEXT 7 DAYS  + Due in next 7 days (the expected receipt date)

The two worked-out columns:

    Due in next 7 days  the expected receipt date, when it falls today ..
                        today + DUE_DAYS
    Days overdue        today - expected receipt date, when that is 1 ..
                        MAX_OVERDUE_DAYS. A line more overdue than that is
                        left out of the mail altogether.

Dates are DAY-first, read by fssai.parse_date. A line with no expected
receipt date is skipped quietly (counted); one whose date is there but is not
a date is reported back, never guessed.

The mail is plain tables in the body -- every line, no attachment -- with the
DUE IN NEXT 7 DAYS table first and OVERDUE under it.

Each recipient gets their own mail ("Dear <name>"); CC goes on the first
recipient's mail only. The mail goes out from the same account as the FSSAI
reminder (fssai._connection).
"""
import re
from datetime import timedelta
from html import escape

from django.conf import settings
from django.utils import timezone

from . import fssai
from .fssai import dmy, parse_date

DUE_DAYS = 7
MAX_OVERDUE_DAYS = 30
MAX_RECIPIENTS = 5
MAX_CC = 10
MAX_ROWS = 50000

_HEADERS = {
    'vendor_name':   ('vendor name',),
    'status':        ('purchase status', 'po status'),
    'item_no':       ('no.', 'no', 'item no.', 'item no'),
    'description':   ('description',),
    'order_date':    ('order date',),
    'expected_date': ('expected receipt date',),
}
_REQUIRED = ('vendor_name', 'expected_date')

# The mail is two tables. In the second, the expected receipt date IS the
# "due in next 7 days" date, so it is one column under that name.
OVERDUE_COLUMNS = ('Vendor Name', 'PO Status', 'No.', 'Description', 'Order Date',
                   'Expected Receipt Date', 'Days Overdue')
DUE_COLUMNS = ('Vendor Name', 'PO Status', 'No.', 'Description', 'Order Date',
               f'Due in next {DUE_DAYS} days')


def _norm(h):
    return re.sub(r'\s+', ' ', str(h or '')).strip().lower()


def _text(v, n):
    if v is None:
        return ''
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return str(v).strip()[:n]


def read_sheet(fileobj):
    """(rows, problems, blank, hidden) from an uploaded .xlsx.

    rows are dicts keyed like _HEADERS. problems name sheet rows whose
    expected receipt date is there but is not a date. blank counts lines with
    no expected receipt date. hidden counts lines skipped because they are
    hidden in the sheet (filtered out or hidden by hand). Raises ValueError
    when the file as a whole cannot be used.

    Hidden rows are skipped because people filter the ERP export in Excel
    and upload it expecting only what they can see. A filter hides rows, it
    does not delete them, so reading every row put vendors on the page that
    the uploader had filtered away. Not read_only: a read-only sheet does not
    say which rows are hidden.
    """
    import openpyxl
    try:
        wb = openpyxl.load_workbook(fileobj, data_only=True)
    except Exception:
        raise ValueError('That file could not be opened as an Excel workbook (.xlsx).')
    try:
        ws = wb.worksheets[0]
        dims = ws.row_dimensions

        def is_hidden(i):
            # row_dimensions is a defaultdict: .get() avoids adding a row per lookup.
            d = dims.get(i)
            return bool(d is not None and d.hidden)

        it = ws.iter_rows(values_only=True)
        cols, header_row = None, 0
        for i, row in enumerate(it, start=1):
            seen = {}
            for j, cell in enumerate(row):
                h = _norm(cell)
                for key, names in _HEADERS.items():
                    if h in names and key not in seen:
                        seen[key] = j
            if all(k in seen for k in _REQUIRED):
                cols, header_row = seen, i
                break
            if i >= 15:
                break
        if cols is None:
            raise ValueError('Could not find the header row. The sheet needs at least '
                             '"Vendor Name" and "Expected Receipt Date".')

        rows, problems, blank, hidden = [], [], 0, 0
        for i, row in enumerate(it, start=header_row + 1):
            if is_hidden(i):
                if any(v not in (None, '') for v in row):
                    hidden += 1
                continue

            def cell(key):
                j = cols.get(key)
                return row[j] if j is not None and j < len(row) else None

            vendor = _text(cell('vendor_name'), 255)
            item = _text(cell('item_no'), 50)
            desc = _text(cell('description'), 255)
            if not vendor and not item and not desc:
                continue
            raw = cell('expected_date')
            if raw is None or str(raw).strip() in ('', '-'):
                blank += 1
                continue
            expected = parse_date(raw)
            if expected is None:
                problems.append(f'Row {i} ({vendor or item}): expected receipt date '
                                f'"{raw}" is not a date')
                continue
            rows.append({
                'vendor_name': vendor, 'status': _text(cell('status'), 60),
                'item_no': item, 'description': desc,
                'order_date': parse_date(cell('order_date')),
                'expected_date': expected,
            })
            if len(rows) > MAX_ROWS:
                raise ValueError(f'More than {MAX_ROWS:,} lines - is this the right file?')
        return rows, problems, blank, hidden
    finally:
        wb.close()


def due(today=None):
    """(overdue, due_soon) querysets as on `today`.

    overdue: expected 1 .. MAX_OVERDUE_DAYS days ago, most overdue first.
    due_soon: expected today .. today + DUE_DAYS, soonest first.
    """
    from .models import PoReceiptLine
    today = today or timezone.localdate()
    overdue = PoReceiptLine.objects.filter(
        expected_date__lt=today,
        expected_date__gte=today - timedelta(days=MAX_OVERDUE_DAYS),
    ).order_by('expected_date', 'vendor_name', 'item_no')
    due_soon = PoReceiptLine.objects.filter(
        expected_date__gte=today, expected_date__lte=today + timedelta(days=DUE_DAYS),
    ).order_by('expected_date', 'vendor_name', 'item_no')
    return overdue, due_soon


def cells(r, today):
    """All eight values for one line, as strings (the page's tables read these)."""
    days = (today - r.expected_date).days
    return [r.vendor_name, r.status, r.item_no, r.description, dmy(r.order_date),
            dmy(r.expected_date),
            dmy(r.expected_date) if days <= 0 else '',
            str(days) if days > 0 else '']


def _overdue_cells(r, today):
    return [r.vendor_name, r.status, r.item_no, r.description, dmy(r.order_date),
            dmy(r.expected_date), str((today - r.expected_date).days)]


def _due_cells(r):
    return [r.vendor_name, r.status, r.item_no, r.description, dmy(r.order_date),
            dmy(r.expected_date)]


def attachment_name(today):
    return f'PO_Receipts_{dmy(today)}.xlsx'


def build_workbook(today, overdue, due_soon):
    """The page's "Download Excel": .xlsx bytes, sheet "Due in next N days"
    then sheet "Overdue", each with a frozen, filterable header. Dates are real dates and
    Days Overdue a number, so both sort and filter properly in Excel."""
    import io
    import openpyxl
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = openpyxl.Workbook()
    sheets = [
        (wb.active, f'Due in next {DUE_DAYS} days', DUE_COLUMNS, 'C2410C',
         [[r.vendor_name, r.status, r.item_no, r.description, r.order_date, r.expected_date]
          for r in due_soon]),
        (wb.create_sheet(), 'Overdue', OVERDUE_COLUMNS, 'B91C1C',
         [[r.vendor_name, r.status, r.item_no, r.description, r.order_date, r.expected_date,
           (today - r.expected_date).days] for r in overdue]),
    ]
    widths = [38, 14, 14, 44, 13, 20, 14]
    for ws, title, cols, colour, rows in sheets:
        ws.title = title
        ws.append(list(cols))
        for c in ws[1]:
            c.font = Font(bold=True, color='FFFFFF')
            c.fill = PatternFill('solid', fgColor=colour)
        for row in rows:
            ws.append(row)
        for col in (5, 6):
            for c in ws.iter_rows(min_row=2, min_col=col, max_col=col):
                c[0].number_format = 'DD-MM-YYYY'
        for k in range(len(cols)):
            ws.column_dimensions[get_column_letter(k + 1)].width = widths[k]
        ws.freeze_panes = 'A2'
        ws.auto_filter.ref = f'A1:{get_column_letter(len(cols))}{max(1, len(rows) + 1)}'
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def build_mail(name, today, overdue, due_soon):
    """(subject, text, html) for one recipient: a DUE IN NEXT N DAYS table,
    then an OVERDUE table, every line in the body. No attachment."""
    overdue, due_soon = list(overdue), list(due_soon)
    n_late, n_soon = len(overdue), len(due_soon)
    greet = f'Dear {name},' if name else 'Dear Sir/Madam,'
    intro = (f'Please find below the purchase orders whose receipt is due in the next '
             f'{DUE_DAYS} days or overdue (up to {MAX_OVERDUE_DAYS} days), as on')
    sig = fssai._signature('')
    late_title = '\U0001F534 OVERDUE'
    soon_title = f'\U0001F7E0 DUE IN NEXT {DUE_DAYS} DAYS'
    late_rows = [_overdue_cells(r, today) for r in overdue]
    soon_rows = [_due_cells(r) for r in due_soon]

    def text_block(title, cols, rows, total):
        lines = [f'{title} ({total})', ' | '.join(cols)]
        lines += [' | '.join(c) for c in rows] or ['None']
        return '\n'.join(lines)

    text = '\n\n'.join([greet, f'{intro} {dmy(today)}:',
                         text_block(soon_title, DUE_COLUMNS, soon_rows, n_soon),
                         text_block(late_title, OVERDUE_COLUMNS, late_rows, n_late), sig])

    th = ('padding:6px 8px;border:1px solid #d6dbe1;background:#f3f5f8;text-align:left;'
          'font-size:12px;color:#334155;white-space:nowrap')
    td = 'padding:5px 8px;border:1px solid #d6dbe1;font-size:12.5px;color:#0f172a'

    def html_table(title, colour, cols, rows, last_style, total):
        def tds(c):
            out = []
            for k, v in enumerate(c):
                style = td
                if k == 2:
                    style += ';font-family:Consolas,monospace'
                if k >= 4:
                    style += ';white-space:nowrap'
                if k == len(c) - 1:
                    style += ';' + last_style
                out.append(f'<td style="{style}">{escape(v)}</td>')
            return ''.join(out)
        body = ''.join(f'<tr>{tds(c)}</tr>' for c in rows) or \
            f'<tr><td colspan="{len(cols)}" style="{td};color:#64748b">None</td></tr>'
        head = ''.join(f'<th style="{th}">{escape(h)}</th>' for h in cols)
        return (f'<p style="margin:18px 0 6px;font-weight:700;color:{colour}">{escape(title)}'
                f' <span style="font-weight:400;color:#64748b">({total})</span></p>'
                f'<table style="border-collapse:collapse"><tr>{head}</tr>{body}</table>')

    html = (
        '<div style="font-family:Segoe UI,Arial,sans-serif;font-size:14px;color:#0f172a">'
        f'<p>{escape(greet)}</p><p>{escape(intro)} <b>{dmy(today)}</b>:</p>'
        + html_table(soon_title, '#c2410c', DUE_COLUMNS, soon_rows,
                     'color:#c2410c;font-weight:700', n_soon)
        + html_table(late_title, '#b91c1c', OVERDUE_COLUMNS, late_rows,
                     'text-align:right;color:#b91c1c;font-weight:700', n_late)
        + f'<p style="margin-top:18px">{escape(sig).replace(chr(10), "<br>")}</p></div>'
    )
    subject = (f'Pending PO receipts as on {dmy(today)} - {n_late} overdue, '
               f'{n_soon} due in next {DUE_DAYS} days')
    return subject, text, html


def send(kind, recipients, sent_by='', today=None, cc=None):
    """Mail each recipient and write one PoMailLog. Never raises."""
    from django.core.mail import EmailMultiAlternatives
    from .models import PoMailLog

    today = today or timezone.localdate()
    overdue, due_soon = due(today)
    overdue, due_soon = list(overdue), list(due_soon)
    log = PoMailLog(kind=kind, for_date=today, sent_by=sent_by[:200],
                    recipients=[r['email'] for r in recipients], cc=list(cc or []),
                    overdue_count=len(overdue), due_count=len(due_soon))
    errors = []
    try:
        conn = fssai._connection()
        sender = settings.FSSAI_EMAIL_HOST_USER or settings.DEFAULT_FROM_EMAIL
        for i, r in enumerate(recipients):
            subject, text, html = build_mail(r.get('name', ''), today, overdue, due_soon)
            msg = EmailMultiAlternatives(subject, text, sender, [r['email']], connection=conn,
                                         cc=list(cc or []) if i == 0 else None)
            msg.attach_alternative(html, 'text/html')
            try:
                msg.send(fail_silently=False)
            except Exception as e:
                errors.append(f'{r["email"]}: {type(e).__name__}')
    except Exception as e:
        errors.append(f'mail connection: {type(e).__name__}')
    log.ok = not errors
    log.error = '; '.join(errors)[:2000]
    log.save()
    return log
