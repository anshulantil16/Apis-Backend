"""FSSAI licence reminders: read the customer sheet, decide who is due, mail it.

The sheet is the ERP's customer export with these headers (order does not
matter, extra columns are ignored):

    No. | Name | City | Customer Posting Group | Customer Price Group |
    FSSAI License Start Date | FSSAI License End Date

Dates are DAY-first (`18-07-26` is 18 July 2026). Excel may hand them over as
real dates or as text; both are read, and a row whose end date cannot be read
is reported back rather than guessed.

Every mail lists two groups, as on the day it is sent:

    EXPIRED            end date before today
    EXPIRING IN N DAYS end date today .. today + WARN_DAYS

Each recipient gets their own mail ("Dear <name>"), so nobody sees who else
it went to.
"""
import re
from datetime import date, datetime, timedelta
from html import escape

from django.conf import settings
from django.utils import timezone

WARN_DAYS = 2
MAX_RECIPIENTS = 5
MAX_CC = 10
MAX_ROWS = 20000

_HEADERS = {
    'code':          ('no.', 'no', 'customer no.', 'customer no', 'code'),
    'name':          ('name', 'customer name'),
    'city':          ('city',),
    'posting_group': ('customer posting group',),
    'price_group':   ('customer price group',),
    'start_date':    ('fssai license start date', 'fssai licence start date'),
    'end_date':      ('fssai license end date', 'fssai licence end date'),
}
_REQUIRED = ('code', 'name', 'end_date')


def _norm(h):
    return re.sub(r'\s+', ' ', str(h or '')).strip().lower()


def parse_date(v):
    """A date from an Excel cell, day-first. None if it is not one."""
    if v is None or v == '':
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    if isinstance(v, (int, float)):
        # Excel serial number (days since 1899-12-30).
        if 20000 < v < 80000:
            return date(1899, 12, 30) + timedelta(days=int(v))
        return None
    s = str(v).strip()
    m = re.fullmatch(r'(\d{1,2})[-/.](\d{1,2})[-/.](\d{2}|\d{4})', s)
    if m:
        d, mo, y = (int(x) for x in m.groups())
        if y < 100:
            y += 2000
        try:
            return date(y, mo, d)
        except ValueError:
            return None
    m = re.fullmatch(r'(\d{4})-(\d{1,2})-(\d{1,2})(?:[ T].*)?', s)
    if m:
        try:
            return date(*(int(x) for x in m.groups()))
        except ValueError:
            return None
    for fmt in ('%d-%b-%y', '%d-%b-%Y', '%d %b %Y', '%d %B %Y'):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    return None


def read_sheet(fileobj):
    """(rows, problems, blank) from an uploaded .xlsx.

    rows are dicts keyed like _HEADERS. problems are short strings naming the
    sheet row whose end date is there but is not a date. blank counts the
    customers with no end date at all - most of the ERP list has no FSSAI
    licence recorded, which is not an error in the sheet. Raises ValueError when the file as a
    whole cannot be used (not a workbook, headers missing).
    """
    import openpyxl
    try:
        wb = openpyxl.load_workbook(fileobj, read_only=True, data_only=True)
    except Exception:
        raise ValueError('That file could not be opened as an Excel workbook (.xlsx).')
    try:
        ws = wb.worksheets[0]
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
                             '"No.", "Name" and "FSSAI License End Date".')

        rows, problems, blank = [], [], 0
        for i, row in enumerate(it, start=header_row + 1):
            def cell(key):
                j = cols.get(key)
                return row[j] if j is not None and j < len(row) else None

            code = str(cell('code') or '').strip()
            name = str(cell('name') or '').strip()
            if not code and not name:
                continue
            raw_end = cell('end_date')
            if raw_end is None or str(raw_end).strip() in ('', '-'):
                blank += 1
                continue
            end = parse_date(raw_end)
            if end is None:
                problems.append(f'Row {i} ({code or name}): end date '
                                f'"{cell("end_date") or "blank"}" is not a date')
                continue
            rows.append({
                'code': code[:50], 'name': name[:255],
                'city': str(cell('city') or '').strip()[:120],
                'posting_group': str(cell('posting_group') or '').strip()[:60],
                'price_group': str(cell('price_group') or '').strip()[:60],
                'start_date': parse_date(cell('start_date')),
                'end_date': end,
            })
            if len(rows) > MAX_ROWS:
                raise ValueError(f'More than {MAX_ROWS:,} customers - is this the right file?')
        return rows, problems, blank
    finally:
        wb.close()


def due(today=None):
    """(expired, expiring) querysets as on `today`."""
    from .models import FssaiCustomer
    today = today or timezone.localdate()
    expired = FssaiCustomer.objects.filter(end_date__lt=today).order_by('end_date', 'code')
    expiring = FssaiCustomer.objects.filter(
        end_date__gte=today, end_date__lte=today + timedelta(days=WARN_DAYS),
    ).order_by('end_date', 'code')
    return expired, expiring


def dmy(d):
    return d.strftime('%d-%m-%Y') if d else ''


def _signature(signed_by):
    # A team signs it, not a person: the mail goes out on a schedule.
    return 'Regards,\nAutomation Team\nAPIS India Limited'


def build_mail(name, today, expired, expiring, signed_by):
    """(subject, text, html) for one recipient."""
    def text_block(title, rows):
        lines = [title, 'Code | Name | End Date']
        lines += [f'{r.code} | {r.name} | {dmy(r.end_date)}' for r in rows] or ['None']
        return '\n'.join(lines)

    greet = f'Dear {name},' if name else 'Dear Sir/Madam,'
    text = '\n\n'.join([
        greet,
        f'Please note the FSSAI license status of the customers below as on {dmy(today)}:',
        text_block('\U0001F534 EXPIRED', expired),
        text_block(f'\U0001F7E0 EXPIRING IN {WARN_DAYS} DAYS', expiring),
        _signature(signed_by),
    ])

    def html_table(title, colour, rows):
        th = ('padding:6px 10px;border:1px solid #d6dbe1;background:#f3f5f8;'
              'text-align:left;font-size:12px;color:#334155')
        td = 'padding:6px 10px;border:1px solid #d6dbe1;font-size:13px;color:#0f172a'
        body = ''.join(
            f'<tr><td style="{td};font-family:Consolas,monospace">{escape(r.code)}</td>'
            f'<td style="{td}">{escape(r.name)}</td>'
            f'<td style="{td};white-space:nowrap">{dmy(r.end_date)}</td></tr>'
            for r in rows
        ) or f'<tr><td colspan="3" style="{td};color:#64748b">None</td></tr>'
        return (
            f'<p style="margin:18px 0 6px;font-weight:700;color:{colour}">{escape(title)}'
            f' <span style="font-weight:400;color:#64748b">({len(rows)})</span></p>'
            f'<table style="border-collapse:collapse;min-width:420px">'
            f'<tr><th style="{th}">Code</th><th style="{th}">Name</th>'
            f'<th style="{th}">End Date</th></tr>{body}</table>'
        )

    sig = escape(_signature(signed_by)).replace('\n', '<br>')
    html = (
        '<div style="font-family:Segoe UI,Arial,sans-serif;font-size:14px;color:#0f172a">'
        f'<p>{escape(greet)}</p>'
        f'<p>Please note the FSSAI license status of the customers below as on '
        f'<b>{dmy(today)}</b>:</p>'
        + html_table('\U0001F534 EXPIRED', '#b91c1c', expired)
        + html_table(f'\U0001F7E0 EXPIRING IN {WARN_DAYS} DAYS', '#c2410c', expiring)
        + f'<p style="margin-top:18px">{sig}</p></div>'
    )
    subject = (f'FSSAI license status as on {dmy(today)} - '
               f'{len(expired)} expired, {len(expiring)} expiring in {WARN_DAYS} days')
    return subject, text, html


def dev_mail_dir():
    """Where a machine with no mail account writes the mails instead."""
    import os
    import tempfile
    return os.path.join(tempfile.gettempdir(), 'apis_dev_mail')


def _connection():
    """The account this reminder goes out from.

    `FSSAI_EMAIL_HOST_USER` / `_PASSWORD` where they are set, and the HR
    letters account otherwise -- which is what it used before and what it
    still does on a server that has not been given the pair. This mail
    leaves the company (it goes to customers' own contacts on a schedule
    with nobody watching), so the account it is sent from is worth being
    able to choose without moving the letters with it.
    """
    from django.core.mail import get_connection
    if getattr(settings, 'EMAIL_DEV_ONLY', False):
        # No mail account on this machine. The console backend would print the
        # mail, but a Windows console cannot encode the status emoji and the
        # send fails, so write each mail to a file outside the repo instead.
        if settings.EMAIL_BACKEND.endswith('locmem.EmailBackend'):
            return get_connection()  # tests
        return get_connection('django.core.mail.backends.filebased.EmailBackend',
                              file_path=dev_mail_dir())
    return get_connection(
        host=settings.EMAIL_HOST, port=settings.EMAIL_PORT,
        username=settings.FSSAI_EMAIL_HOST_USER,
        password=settings.FSSAI_EMAIL_HOST_PASSWORD,
        use_tls=settings.EMAIL_USE_TLS, timeout=30,
    )


def send(kind, recipients, sent_by='', today=None, cc=None):
    """Mail each recipient and write one FssaiMailLog. Returns the log row.

    recipients: [{"name", "email"}]. cc: [email] - put on the FIRST recipient's
    mail only, so a CC'd person gets one copy, not one per recipient. Never raises - a failed send is recorded
    on the log with its error, so the page and the daily job can report it.
    """
    from django.core.mail import EmailMultiAlternatives
    from .models import FssaiMailLog, FssaiReminderConfig

    today = today or timezone.localdate()
    cfg = FssaiReminderConfig.get()
    expired, expiring = due(today)
    expired, expiring = list(expired), list(expiring)
    log = FssaiMailLog(kind=kind, for_date=today, sent_by=sent_by[:200],
                       recipients=[r['email'] for r in recipients], cc=list(cc or []),
                       expired_count=len(expired), expiring_count=len(expiring))
    errors = []
    try:
        conn = _connection()
        sender = settings.FSSAI_EMAIL_HOST_USER or settings.DEFAULT_FROM_EMAIL
        for i, r in enumerate(recipients):
            subject, text, html = build_mail(r.get('name', ''), today, expired, expiring,
                                             cfg.signed_by)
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
