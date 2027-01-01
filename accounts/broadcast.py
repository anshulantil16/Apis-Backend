"""Company-wide greeting mails - one personally addressed mail per employee.

Everything here is driven by `manage.py send_new_year_wishes`; there is no
endpoint and no screen. A mail that goes to the whole company is not
something anybody should be able to set off from a browser.

Three rules the rest of this module exists to keep:

**It is resumable, because it will be interrupted.** ~700 SMTP conversations
each carrying a video attachment, over a Gmail account with a daily limit, is
a job that stops half way. `already_sent()` reads `BroadcastMailLog` and the
send loop skips anybody with an `ok` row, so running the command a second time
reaches exactly the people the first run did not. Nobody gets the greeting
twice.

**The attachment is read once and refused if it is too big.** Gmail rejects a
message over 25 MB and base64 adds about 37%, so a 20 MB video is not a slow
send, it is 700 failures. `read_attachment()` checks the size before the first
mail goes out and raises; the command turns that into one clear line rather
than a log full of identical SMTP errors.

**Names come from HRMS and are mostly upper case.** "Dear PRAVEEN SHARMA" is
not how anybody addresses a colleague, so `salutation()` title-cases a name
that is shouting and leaves a properly cased one alone.
"""
import mimetypes
import time
from pathlib import Path

from django.conf import settings
from django.utils import timezone

# Gmail refuses a message over 25 MB and base64 encoding inflates a binary
# attachment by roughly 37%, so the file on disk has to come in under about
# 18 MB for the message to be deliverable at all.
MAX_ATTACHMENT_BYTES = 18 * 1024 * 1024

# Seconds between sends. Gmail throttles a burst from one account, and a
# company-wide mail is not in a hurry; the default is deliberately slow
# enough that the run looks like a person sending mails rather than a script.
DEFAULT_SLEEP = 1.0

# The SMTP connection is reopened every this many messages. A single
# connection carrying several hundred multi-megabyte messages gets dropped by
# the server part way through, and a dropped connection fails every remaining
# recipient rather than one.
RECONNECT_EVERY = 25

# Seconds the SMTP socket may be idle or mid-write before it gives up.
#
# **This is why a video attachment appeared not to send at all.** It was 60,
# and a ~14 MB encoded message takes longer than that to push out of this
# server. `socket.timeout` is a subclass of `OSError`; smtplib catches
# `OSError` around `sock.sendall()` and re-raises it as
# `SMTPServerDisconnected('Server not connected')` -- so a slow upload
# reports itself as the server hanging up, and every obvious reading of that
# message (wrong password, blocked port, attachment refused for size) is
# wrong. A plain letter sent fine on the same account at the same moment,
# which is what made it look like a size limit.
#
# Ten minutes is per message and generous on purpose: an unfinished upload
# costs a retry, and the run is resumable anyway.
SMTP_TIMEOUT = 600

CAMPAIGN = 'new-year-2027'
SUBJECT = 'A New Year message from our Managing Director'


# ── Who it goes to ───────────────────────────────────────────────────────────

def recipients():
    """Active HRMS employees who have an address, ordered by employee code so
    that a resumed run walks the directory the same way twice.

    "Active" needs no interpretation here: `PortalUser` is active-only at
    source -- `sync_employees` asks HRMS with `EmpStatus: live`, and anybody
    who leaves stops arriving and is marked `is_active=False`. So this filter
    is exactly the people HRMS says work here today. **It is only as fresh as
    the last sync**, which is why a broadcast is worth running `sync_hrms`
    in front of: a joiner who is not in the directory yet gets no greeting.

    People HRMS holds no address for are not here and cannot be: there is
    nowhere to send to. The command prints that count rather than letting the
    shortfall pass unremarked.
    """
    from .models import PortalUser
    return (PortalUser.objects
            .filter(is_active=True)
            .exclude(email__isnull=True)
            .exclude(email='')
            .order_by('employee_code'))


# Most of the company is NOT on a company address. Measured on the live
# directory: only about a quarter have an @apisindia.com one and the rest are
# the personal addresses HRMS holds, which is why the portal identifies people
# by address rather than by domain in the first place.
OFFICIAL_DOMAIN = 'apisindia.com'


def is_official(address):
    """Whether an address is a company one. A plain suffix match, because that
    is the only thing the directory actually tells us -- there is no flag in
    HRMS saying "this is their work address"."""
    return (address or '').lower().strip().endswith('@' + OFFICIAL_DOMAIN)


def by_domain(people, which='all'):
    """Narrow a recipient list to company addresses or personal ones.

    `which` is 'all', 'official' or 'personal'. It exists because the two are
    not the same kind of send: a greeting to somebody's personal Gmail is a
    company mail arriving in a private inbox, and whether that is wanted is a
    People & Culture decision, not something this module should make on
    everybody's behalf. The default is 'all' -- the whole company -- and
    narrowing is a flag somebody types on purpose.
    """
    if which == 'official':
        return [p for p in people if is_official(p.email)]
    if which == 'personal':
        return [p for p in people if not is_official(p.email)]
    return list(people)


def parse_skips(raw):
    """A skip list, as addresses or employee codes, lower-cased.

    The manual half of a broadcast lives here: anybody People & Culture mean
    to write to themselves is named and the automated run leaves them out. It
    takes codes as well as addresses because a shared or odd-looking account
    is easier to name by its code -- `A001`, the admin account, is in the
    directory with the name "Admin" and would otherwise be sent a letter
    beginning "Dear Admin".
    """
    return {s.strip().lower() for s in (raw or '').replace('\n', ',').split(',')
            if s.strip()}


def skipped(people, skips):
    """(to mail, held back) - split by a skip list of addresses or codes."""
    if not skips:
        return list(people), []
    keep, held = [], []
    for p in people:
        if (p.email or '').lower() in skips or (p.employee_code or '').lower() in skips:
            held.append(p)
        else:
            keep.append(p)
    return keep, held


def as_rows(people):
    """The recipient list as rows for a CSV: what somebody sending the
    remainder by hand needs, with the salutation already worked out so a
    hand-sent mail says "Dear Praveen Sharma" like every other one."""
    return [{'code': p.employee_code, 'name': p.name or '',
             'salutation': salutation(p.name), 'address': p.email,
             'kind': 'official' if is_official(p.email) else 'personal',
             'department': p.department or '', 'location': p.location or ''}
            for p in people]


# ── People the directory has not heard of yet ────────────────────────────────

class ExtraPerson:
    """Somebody from an uploaded sheet rather than from HRMS.

    New joiners are on the floor weeks before HRMS has them, so on the day of
    a company-wide mail there is a list of people the directory cannot
    produce. This stands in for a `PortalUser` for exactly the three things
    the send touches -- the code, the name and the address -- so the sheet
    rows and the directory rows go through the same send, the same log and the
    same resumability with no second code path.

    It is deliberately not written into `PortalUser`. The directory is HRMS's
    to fill, and inventing rows in it from a spreadsheet would put people in
    every people-picker and every headcount in the portal on the strength of
    an attachment. They are mailed, recorded in the mail log, and nothing else.
    """
    department = ''
    location = ''

    def __init__(self, code, name, address):
        self.employee_code = (code or '').strip()
        self.name = (name or '').strip()
        self.email = (address or '').strip()


# What the joiners' sheet calls each column. Matched case- and
# punctuation-insensitively, because "Personal E Mail", "Personal Email" and
# "E-Mail" are the same column typed by three different people.
_CODE_HEADS = {'code', 'empcode', 'employeecode', 'empno', 'employeeno'}
_NAME_HEADS = {'name', 'employeename', 'empname', 'fullname'}
_MAIL_HEADS = {'personalemail', 'email', 'emailid', 'personalemailid',
               'mail', 'emailaddress', 'personalmail'}


def _head_key(text):
    return ''.join(c for c in str(text or '').lower() if c.isalnum())


def _rows_from_file(path):
    """Every row of the sheet as a list of cells. .xlsx or .csv."""
    p = Path(path)
    if not p.is_file():
        raise ValueError(f'No such file: {p}')
    if p.suffix.lower() in {'.csv', '.txt'}:
        import csv
        with p.open(newline='', encoding='utf-8-sig') as fh:
            return [row for row in csv.reader(fh)]
    if p.suffix.lower() not in {'.xlsx', '.xlsm'}:
        raise ValueError(f'{p.name} is not a .xlsx or .csv.')
    from openpyxl import load_workbook
    wb = load_workbook(p, read_only=True, data_only=True)
    try:
        return [list(r) for r in wb[wb.sheetnames[0]].iter_rows(values_only=True)]
    finally:
        wb.close()


def read_people_file(path):
    """(people, problems) from an uploaded joiners' sheet.

    Looks for a Code, a Name and an address column by header, anywhere in the
    first few rows -- these sheets usually open with a title line or two
    before the real header. A row with no address is a `problem`, reported by
    its line number and never guessed at: there is nowhere to send to, and
    silently dropping it is how one of the 52 is missed.
    """
    rows = _rows_from_file(path)
    head_at = cols = None
    for i, row in enumerate(rows[:10]):
        keys = [_head_key(c) for c in row]
        mail_col = next((j for j, k in enumerate(keys) if k in _MAIL_HEADS), None)
        if mail_col is None:
            continue
        head_at = i
        cols = {
            'email': mail_col,
            'code': next((j for j, k in enumerate(keys) if k in _CODE_HEADS), None),
            'name': next((j for j, k in enumerate(keys) if k in _NAME_HEADS), None),
        }
        break
    if cols is None:
        raise ValueError(
            'No address column found. The sheet needs a header row with a column '
            'called "Personal E Mail" (or Email), beside Code and Name.')

    def cell(row, which):
        j = cols[which]
        if j is None or j >= len(row):
            return ''
        return str(row[j]).strip() if row[j] is not None else ''

    people, problems, seen = [], [], set()
    for n, row in enumerate(rows[head_at + 1:], start=head_at + 2):
        if not any(c not in (None, '') for c in row):
            continue
        address = cell(row, 'email')
        name, code = cell(row, 'name'), cell(row, 'code')
        if not address:
            problems.append(f'row {n}: {name or code or "blank row"} has no address')
            continue
        if '@' not in address:
            problems.append(f'row {n}: "{address}" is not an address')
            continue
        if address.lower() in seen:
            problems.append(f'row {n}: {address} appears twice in the sheet')
            continue
        seen.add(address.lower())
        people.append(ExtraPerson(code, name, address))
    return people, problems


def not_in_directory(people):
    """Sheet rows for somebody the directory already has, dropped.

    A joiner who has since arrived in HRMS is in both lists, and mailing both
    copies would send that one person the greeting twice -- the log is keyed
    on the address, so the second send would be skipped anyway, but only by
    luck of ordering. Dropping them here makes the counts honest as well.
    """
    from .models import PortalUser
    known = {a.lower() for a in PortalUser.objects.filter(is_active=True)
             .exclude(email__isnull=True).exclude(email='')
             .values_list('email', flat=True)}
    return [p for p in people if (p.email or '').lower() not in known]


def already_sent(campaign=CAMPAIGN):
    """The addresses this campaign has already reached, lower-cased."""
    from .models import BroadcastMailLog
    return {a.lower() for a in BroadcastMailLog.objects
            .filter(campaign=campaign, ok=True)
            .values_list('address', flat=True)}


def salutation(name):
    """What goes after "Dear".

    HRMS stores most names in capitals and some in mixed case. A name with no
    lower-case letter in it is shouting and is title-cased; one that is
    already cased is left exactly as the directory has it, because a surname
    like "McLeod" or an initial is something `title()` would quietly damage.
    """
    name = (name or '').strip()
    if not name:
        return 'Colleague'
    if name == name.upper():
        return name.title()
    return name


# ── The letter ───────────────────────────────────────────────────────────────

LOOK_FORWARD = [
    ('Growth with Purpose',
     'Strengthening our business and moving closer to our organisational aspirations.'),
    ('Excellence in Execution',
     'Building a culture of accountability, ownership and consistent performance.'),
    ('Innovation & Agility',
     'Embracing new ideas, technology and smarter ways of working.'),
    ('One APIS, One Team',
     'Working together with trust, collaboration and a shared commitment to success.'),
    ('People & Progress',
     'Creating an environment where every individual feels valued, empowered and '
     'motivated to contribute.'),
]

OPENING = [
    'As we step into 2027, we extend our warmest wishes to you and your families for a '
    'happy, healthy, successful and fulfilling New Year!',
    'A new year brings new opportunities, fresh aspirations and renewed energy to move '
    'forward together.',
    'On this special occasion, we are pleased to share a heartfelt New Year message from '
    'our Managing Director, Mr. Amit Anand, who shares his wishes and thoughts with the '
    'entire APIS family.',
]

CLOSING = [
    'Let 2027 be a year of greater possibilities, meaningful achievements and collective '
    'success.',
    'Together, let us make 2027 a year of transformation, growth and excellence!',
    'Wishing everyone a wonderful New Year!',
]


def _video_line(attached_name='', video_url=''):
    """How the mail points at the video, in the order the reader needs it.

    Where the file is attached the mail says so by name, because an
    attachment nobody is told about goes unopened. A URL is added beside it
    when one is given, so the same letter works for anyone whose mail client
    will not play the attachment.
    """
    if attached_name and video_url:
        return (f'The video message is attached to this mail as '
                f'<strong>{attached_name}</strong>, and you can also watch it here: '
                f'<a href="{video_url}" style="color:#0B6670;">{video_url}</a>')
    if attached_name:
        return (f'The video message from our Managing Director is attached to this mail '
                f'as <strong>{attached_name}</strong>.')
    if video_url:
        return (f'You can watch the video message from our Managing Director '
                f'here: <a href="{video_url}" style="color:#0B6670;">{video_url}</a>')
    return 'We invite you to watch the video message below.'


def build_mail(name, attached_name='', video_url=''):
    """(subject, plain text, html) for one person. The only personal thing in
    it is the name after "Dear" - everything else is the same letter for
    everybody, which is what makes a mis-addressed mail the only thing that
    can go wrong here."""
    dear = salutation(name)
    video = _video_line(attached_name, video_url)
    video_text = (video.replace('<strong>', '').replace('</strong>', '')
                       .split('<a href="')[0].strip())
    if video_url:
        video_text = f'{video_text} {video_url}'.replace('  ', ' ')

    bullets_html = ''.join(
        f'<tr><td style="padding:0 0 12px 0;vertical-align:top;">'
        f'<span style="color:#0B6670;font-weight:700;">{head}</span>'
        f'<span style="color:#4A5C72;">&nbsp;&mdash;&nbsp;{body}</span></td></tr>'
        for head, body in LOOK_FORWARD)

    opening_html = ''.join(
        f'<p style="margin:0 0 16px 0;">{p}</p>' for p in OPENING)
    closing_html = ''.join(
        f'<p style="margin:0 0 16px 0;">{p}</p>' for p in CLOSING)

    html = f"""<!DOCTYPE html>
<html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body style="margin:0;padding:0;background:#F4F6F8;">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0"
       style="background:#F4F6F8;padding:24px 12px;">
 <tr><td align="center">
  <table role="presentation" width="600" cellpadding="0" cellspacing="0"
         style="max-width:600px;width:100%;background:#FFFFFF;border-radius:6px;
                font-family:Arial,Helvetica,sans-serif;font-size:15px;
                line-height:1.6;color:#4A5C72;">
   <tr><td style="padding:32px 32px 8px 32px;">
     <p style="margin:0 0 4px 0;font-size:13px;letter-spacing:1.5px;
               text-transform:uppercase;color:#0B6670;">Happy New Year</p>
     <h1 style="margin:0 0 24px 0;font-size:28px;line-height:1.25;color:#0F2038;
                font-weight:700;">Wishing you a wonderful 2027</h1>
     <p style="margin:0 0 16px 0;color:#0F2038;font-weight:700;">Dear {dear},</p>
     {opening_html}
     <p style="margin:0 0 24px 0;padding:14px 16px;background:#F0F6F6;
               border-radius:4px;color:#0F2038;">{video}</p>
     <p style="margin:0 0 12px 0;">As we embark on another exciting year, let us
        collectively look forward to:</p>
     <table role="presentation" width="100%" cellpadding="0" cellspacing="0"
            style="font-family:Arial,Helvetica,sans-serif;font-size:15px;line-height:1.6;">
       {bullets_html}
     </table>
     {closing_html}
     <p style="margin:24px 0 0 0;color:#0F2038;">Warm Regards,<br>
        <strong>People &amp; Culture Team</strong><br>
        <span style="color:#4A5C72;">APIS India Limited</span></p>
   </td></tr>
   <tr><td style="padding:24px 32px 32px 32px;">
     <p style="margin:0;font-size:12px;color:#8A97A6;">
       Sent to every employee by the People &amp; Culture team.</p>
   </td></tr>
  </table>
 </td></tr>
</table>
</body></html>"""

    lines = [f'Dear {dear},', '']
    lines += [p + '\n' for p in OPENING]
    lines += [video_text, '']
    lines += ['As we embark on another exciting year, let us collectively look forward to:', '']
    lines += [f'- {head}: {body}' for head, body in LOOK_FORWARD]
    lines += ['']
    lines += [p + '\n' for p in CLOSING]
    lines += ['Warm Regards,', 'People & Culture Team', 'APIS India Limited']
    return SUBJECT, '\n'.join(lines), html


# ── Sending ──────────────────────────────────────────────────────────────────

def read_attachment(path):
    """(filename, bytes, mimetype) for the video, or raise ValueError.

    Checked once, before the first mail, for the reason in the module
    docstring: an oversized attachment is not a slow run, it is every
    recipient failing identically.
    """
    p = Path(path)
    if not p.is_file():
        raise ValueError(f'No such file: {p}')
    size = p.stat().st_size
    if size > MAX_ATTACHMENT_BYTES:
        mb, cap = size / 1048576, MAX_ATTACHMENT_BYTES / 1048576
        raise ValueError(
            f'{p.name} is {mb:.1f} MB. Gmail refuses a message over 25 MB and '
            f'base64 adds about a third, so the file has to be under {cap:.0f} MB '
            f'to be deliverable. Compress it, or host it and pass --video-url '
            f'instead of --video.')
    kind = mimetypes.guess_type(p.name)[0] or 'application/octet-stream'
    return p.name, p.read_bytes(), kind


def _connection():
    """The account the greeting goes out from - the HR letters account.

    Same pair the offer letters and the FSSAI reminder use
    (`OFFER_LETTER_EMAIL_HOST_USER` / `_PASSWORD`), because this is a letter
    from People & Culture and it should arrive from the address the company's
    other letters arrive from. On a developer machine with no mail account the
    mails are written to files instead of sent, exactly as `pms.fssai` does.
    """
    from django.core.mail import get_connection
    if getattr(settings, 'EMAIL_DEV_ONLY', False):
        if settings.EMAIL_BACKEND.endswith('locmem.EmailBackend'):
            return get_connection()  # tests
        from pms.fssai import dev_mail_dir
        return get_connection('django.core.mail.backends.filebased.EmailBackend',
                              file_path=dev_mail_dir())
    return get_connection(
        host=settings.EMAIL_HOST, port=settings.EMAIL_PORT,
        username=settings.OFFER_LETTER_EMAIL_HOST_USER,
        password=settings.OFFER_LETTER_EMAIL_HOST_PASSWORD,
        use_tls=settings.EMAIL_USE_TLS, timeout=SMTP_TIMEOUT,
    )


def sender():
    return settings.OFFER_LETTER_EMAIL_HOST_USER or settings.DEFAULT_FROM_EMAIL


def send_one(person, conn, attachment=None, video_url='', campaign=CAMPAIGN):
    """Mail one person and write their log row. Never raises.

    The row is written whichever way it went: an `ok` row is what stops a
    second run mailing them again, and a failed row with its error is what
    somebody reads the morning after to find out who did not get it.
    """
    from django.core.mail import EmailMultiAlternatives
    from .models import BroadcastMailLog

    attached_name = attachment[0] if attachment else ''
    subject, text, html = build_mail(person.name, attached_name, video_url)
    error = ''
    try:
        msg = EmailMultiAlternatives(subject, text, sender(), [person.email],
                                     connection=conn)
        msg.attach_alternative(html, 'text/html')
        if attachment:
            msg.attach(*attachment)
        msg.send(fail_silently=False)
    except Exception as e:                                  # noqa: BLE001
        error = f'{type(e).__name__}: {e}'[:300]
    BroadcastMailLog.objects.update_or_create(
        campaign=campaign, address=person.email,
        defaults={'employee_code': person.employee_code, 'name': person.name or '',
                  'ok': not error, 'error': error, 'sent_at': timezone.now()},
    )
    return not error, error


def send_all(people, attachment=None, video_url='', campaign=CAMPAIGN,
             sleep=DEFAULT_SLEEP, on_each=None):
    """Mail everybody in `people`, reopening SMTP every RECONNECT_EVERY mails.

    Returns (sent, failed). `on_each(person, ok, error)` is called after each
    one so the command can print progress - a run of several hundred mails
    that prints nothing for twenty minutes looks like a hang.
    """
    sent = failed = 0
    conn = None
    try:
        for i, person in enumerate(people):
            if conn is None or i % RECONNECT_EVERY == 0:
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:                       # noqa: BLE001
                        pass
                conn = _connection()
            ok, error = send_one(person, conn, attachment, video_url, campaign)
            sent, failed = sent + bool(ok), failed + (not ok)
            if on_each:
                on_each(person, ok, error)
            if sleep:
                time.sleep(sleep)
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:                               # noqa: BLE001
                pass
    return sent, failed
