"""S.T.A.R.S Award certificates — fourth Letters Generator component.

Same pipeline as the warning letters (template -> upload -> background batch
-> history -> ZIP) plus a single-winner create endpoint, against the separate
StarsCertificate table. The certificate itself is drawn in
pms/stars_certificate.py.

Two things differ from the warning letters on purpose:

* **Every endpoint is behind the Letters Generator grant**
  (`AppKey.OFFER_LETTERS`), the way the FSSAI and PO reminders are. One press
  here mails a named colleague a certificate from the company's own address,
  and the history says who has been awarded what — neither belongs to an
  ungranted tile.
* **The channel is required and is never guessed.** It picks which National
  Sales Head's signature is printed, and a certificate signed by the wrong
  head is worse than one that was never sent, so an unrecognised channel stops
  the upload instead of quietly defaulting.
"""
import io
import re
import secrets
import threading

import openpyxl
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.response import Response

from accounts.auth import SessionRequiredAPIView, require_app
from accounts.models import AppKey

from .. import stars_certificate as stars
from ..models import StarsCertificate, StarsCertificateBatch
from .common import _clip_to_field


def _gate(request):
    """The refusal, or None — NOT require_app's (user, err) pair.

    Every handler here spells the check `denied = _gate(request)` and returns
    `denied` if it is truthy. Handing back the pair made that test meaningless:
    a 2-tuple is always truthy, so a granted caller returned `(user, None)` to
    DRF, which cannot render a tuple, and **every S.T.A.R.S endpoint answered
    500 — to everybody, grant or no grant.** The FSSAI and PO gates return the
    pair and their callers unpack it; this one returns the refusal and its
    callers test it. Either shape works, but the helper and its callers have to
    agree, and nothing about a tuple being truthy says out loud that they do
    not.
    """
    _user, denied = require_app(request, AppKey.OFFER_LETTERS)
    return denied


CHANNEL_ALIASES = {
    'gt': stars.GT, 'general trade': stars.GT, 'general': stars.GT,
    'generaltrade': stars.GT, 'g.t.': stars.GT, 'gt channel': stars.GT,
    'alt': stars.ALT, 'alternate': stars.ALT, 'alternate channel': stars.ALT,
    'alternate channels': stars.ALT, 'alt channel': stars.ALT,
    'ac': stars.ALT, 'modern trade': stars.ALT, 'mt': stars.ALT,
    'ecom': stars.ALT, 'e commerce': stars.ALT, 'ecommerce': stars.ALT,
}


def normalise_channel(value):
    """Map whatever was typed to 'gt' or 'alt'.

    Returns `(channel, was_recognised)`. The fallback is General Trade, the
    larger of the two, but **every caller reports `was_recognised=False` rather
    than using the fallback silently**: the channel decides whose signature is
    printed, so a silent guess puts the wrong National Sales Head's name under
    a colleague's award and nothing afterwards would show it had happened.
    """
    text = ' '.join(str(value or '').strip().lower().replace('-', ' ').split())
    if not text:
        return stars.GT, False
    if text in CHANNEL_ALIASES:
        return CHANNEL_ALIASES[text], True
    return stars.GT, False


def _split_emails(raw):
    """Free-text CC box -> clean address list (comma / semicolon / newline)."""
    raw = str(raw or '').replace(';', ',').replace('\n', ',')
    return [e.strip() for e in raw.split(',') if e.strip()]


def _filename(cert):
    """`<EMPCODE>_STARS July 2026.pdf` — searchable by code, and month-stamped
    because one person can win in several months."""
    code = cert.employee_code or str(cert.id)
    safe = re.sub(r'[^A-Za-z0-9_-]', '_', str(code))[:40] or str(cert.id)
    month = re.sub(r'[^A-Za-z0-9 _-]', '', cert.award_month or '').strip() or 'undated'
    return f"{safe}_STARS {month}.pdf"


def _build_pdf(cert):
    """Render the certificate for a saved StarsCertificate row."""
    return stars.generate_stars_certificate_pdf(
        employee_name=cert.employee_name,
        month=cert.award_month,
        achievement_percent=cert.achievement_percent,
        channel=cert.channel,
        citation=cert.citation,
    )


def _mail_connection():
    """SMTP connection for certificates — the HR letters account
    (`OFFER_LETTER_EMAIL_HOST_USER`), the one the offer, warning and arrears
    letters all go out from, never the PMS login OTP account.

    There is no S.T.A.R.S-specific override on purpose. One HR app password is
    one thing to rotate; a second would sit unused until the day it expired
    unnoticed and only the certificates stopped sending."""
    from django.conf import settings
    from django.core.mail import get_connection
    return get_connection(
        host=settings.EMAIL_HOST, port=settings.EMAIL_PORT,
        username=settings.OFFER_LETTER_EMAIL_HOST_USER,
        password=settings.OFFER_LETTER_EMAIL_HOST_PASSWORD,
        use_tls=settings.EMAIL_USE_TLS, timeout=30,
    )


def _generate_and_maybe_send(cert, send_email, mail_conn=None):
    """Render + store one certificate and optionally email it.

    Returns `(generated, emailed, error)`. Never raises — the caller records
    the outcome, so one bad row cannot kill a whole batch.
    """
    import io as _io

    from django.core.files.base import ContentFile
    from django.utils import timezone

    try:
        pdf_bytes = _build_pdf(cert).getvalue()
        safe_id = re.sub(r'[^A-Za-z0-9_.-]', '_', str(cert.employee_code or cert.id))[:40]
        cert.pdf_file.save(f"stars_{safe_id}_{cert.id}.pdf", ContentFile(pdf_bytes), save=True)
    except Exception as e:
        try:
            cert.status = 'failed'
            cert.save(update_fields=['status'])
        except Exception:
            pass
        return False, False, f'certificate generation failed: {e}'

    if not send_email:
        return True, False, None
    if not cert.email_address:
        cert.status = 'failed'
        cert.save(update_fields=['status'])
        return True, False, 'no email address'
    try:
        stars.send_stars_certificate_email(
            cert.email_address, cert.employee_name, _io.BytesIO(pdf_bytes),
            month=cert.award_month, achievement_percent=cert.achievement_percent,
            channel=cert.channel, salutation=cert.salutation, connection=mail_conn,
            filename=_filename(cert), cc=cert.cc_list)
        cert.status = 'sent'
        cert.email_sent = True
        cert.email_sent_at = timezone.now()
        cert.save(update_fields=['status', 'email_sent', 'email_sent_at'])
        return True, True, None
    except Exception as e:
        cert.status = 'failed'
        cert.save(update_fields=['status'])
        return True, False, f'email failed: {e}'


def _process_batch(rows, batch_id, send_emails):
    """Background worker for a bulk run — one shared SMTP connection, periodic
    progress flushes, and a guarantee that every counted failure leaves a
    status='failed' row, so the batch summary and the History dashboard can
    never disagree."""
    from django.db import connections
    from django.utils import timezone

    batch = None
    mail_conn = None
    try:
        batch = StarsCertificateBatch.objects.get(batch_id=batch_id)
        if send_emails:
            try:
                mail_conn = _mail_connection()
                mail_conn.open()
            except Exception:
                mail_conn = None

        gen = eml = fail = proc = 0
        errs = []
        total = len(rows)
        for r in rows:
            cert = None
            try:
                cert = StarsCertificate.objects.create(
                    employee_code=_clip_to_field(StarsCertificate, 'employee_code', r['emp_id']),
                    employee_name=_clip_to_field(StarsCertificate, 'employee_name', r['name']),
                    salutation=_clip_to_field(StarsCertificate, 'salutation', r['salutation']),
                    designation=_clip_to_field(StarsCertificate, 'designation', r['designation']),
                    department=_clip_to_field(StarsCertificate, 'department', r['department']),
                    work_location=_clip_to_field(StarsCertificate, 'work_location',
                                                 r['work_location']),
                    reporting_manager=_clip_to_field(StarsCertificate, 'reporting_manager',
                                                     r['reporting_manager']),
                    channel=r['channel'],
                    award_month=_clip_to_field(StarsCertificate, 'award_month', r['award_month']),
                    achievement_percent=_clip_to_field(StarsCertificate, 'achievement_percent',
                                                       r['achievement_percent']),
                    citation=r['citation'],
                    remarks=r['remarks'],
                    email_address=r['email'],
                    cc_emails=r['cc_emails'],
                    batch_id=batch_id, status='pending',
                )
                generated, emailed, err = _generate_and_maybe_send(cert, send_emails, mail_conn)
                if generated:
                    gen += 1
                if emailed:
                    eml += 1
                if err:
                    fail += 1
                    errs.append(f"{r['emp_id']} ({r.get('name', '')}): {err}")
            except Exception as e:
                fail += 1
                errs.append(f"{r['emp_id']} ({r.get('name', '')}): {e}")
                if cert is not None:
                    try:
                        cert.status = 'failed'
                        cert.save(update_fields=['status'])
                    except Exception:
                        pass
                else:
                    # create() itself failed — persist a minimal row so this
                    # winner still shows as failed instead of vanishing.
                    try:
                        StarsCertificate.objects.create(
                            employee_code=r.get('emp_id', ''), employee_name=r.get('name', ''),
                            email_address=r.get('email', ''), channel=r.get('channel', stars.GT),
                            batch_id=batch_id, status='failed')
                    except Exception:
                        pass

            proc += 1
            if proc % 5 == 0 or proc == total:
                StarsCertificateBatch.objects.filter(batch_id=batch_id).update(
                    processed=proc, generated=gen, emailed=eml, failed=fail,
                    errors=errs[:50], updated_at=timezone.now())

        StarsCertificateBatch.objects.filter(batch_id=batch_id).update(
            processed=proc, generated=gen, emailed=eml, failed=fail,
            errors=errs[:500], status='completed', updated_at=timezone.now())
    except Exception as e:
        if batch is not None:
            StarsCertificateBatch.objects.filter(batch_id=batch_id).update(
                status='error', errors=[str(e)], updated_at=timezone.now())
    finally:
        if mail_conn is not None:
            try:
                mail_conn.close()
            except Exception:
                pass
        connections.close_all()


def _apply_filters(qs, request):
    """Search and the four exact filters, shared by History and the ZIP.

    One function for both, so a download can never quietly return a different
    set from the list the person is looking at.
    """
    from django.db.models import Q
    search = (request.query_params.get('search') or '').strip()
    if search:
        qs = qs.filter(Q(employee_name__icontains=search) |
                       Q(employee_code__icontains=search) |
                       Q(email_address__icontains=search) |
                       Q(department__icontains=search) |
                       Q(award_month__icontains=search))
    for param, field in (('status', 'status'), ('channel', 'channel'),
                         ('month', 'award_month'), ('batch_id', 'batch_id')):
        value = (request.query_params.get(param) or '').strip()
        if value:
            qs = qs.filter(**{field: value})
    return qs


# ── Endpoints ───────────────────────────────────────────────────────────────

class StarsTemplateView(SessionRequiredAPIView):
    """Excel template for a bulk S.T.A.R.S run."""

    def get(self, request):
        denied = _gate(request)
        if denied:
            return denied

        from django.http import HttpResponse
        from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = 'STARS Award'
        headers = [
            'SR NO', 'Employee ID *', 'Title (Mr./Ms.)', 'Employee Name *', 'Email *',
            'CC Emails',
            'Channel *', 'Month *', 'Achievement % *',
            'Designation', 'Department', 'Work Location', 'Reporting Manager',
            'Citation', 'Remarks',
        ]
        hf = PatternFill(start_color='1F3864', end_color='1F3864', fill_type='solid')
        hf_soft = PatternFill(start_color='FFF2CC', end_color='FFF2CC', fill_type='solid')
        border = Border(left=Side(style='thin'), right=Side(style='thin'),
                        top=Side(style='thin'), bottom=Side(style='thin'))
        for ci, h in enumerate(headers, 1):
            c = ws.cell(row=1, column=ci, value=h)
            required = '*' in h
            c.fill = hf if required else hf_soft
            c.font = Font(color='FFFFFF' if required else '000000', bold=True, size=10)
            c.alignment = Alignment(horizontal='center', vertical='center', wrap_text=True)
            c.border = border

        samples = [
            {'SR NO': 1, 'Employee ID *': 'SL00123', 'Title (Mr./Ms.)': 'Mr.',
             'Employee Name *': 'Inder Kumar Kandu',
             'Email *': 'inder.kandu@apisindia.com', 'CC Emails': 'manager@apisindia.com',
             'Channel *': 'General Trade', 'Month *': 'July 2026', 'Achievement % *': 105,
             'Designation': 'Sales Officer', 'Department': 'Sales',
             'Work Location': 'Delhi', 'Reporting Manager': 'Suresh Patel',
             'Citation': '', 'Remarks': ''},
            {'SR NO': 2, 'Employee ID *': 'SL00456', 'Title (Mr./Ms.)': 'Mr.',
             'Employee Name *': 'Dinesh Sonawane',
             'Email *': 'dinesh.sonawane@apisindia.com', 'CC Emails': '',
             'Channel *': 'Alternate Channels', 'Month *': 'July 2026', 'Achievement % *': 104,
             'Designation': 'Area Sales Manager', 'Department': 'Sales',
             'Work Location': 'Pune', 'Reporting Manager': 'Anita Desai',
             'Citation': '', 'Remarks': ''},
        ]
        for ri, d in enumerate(samples, 2):
            for ci, h in enumerate(headers, 1):
                c = ws.cell(row=ri, column=ci, value=d.get(h, ''))
                c.border = border

        for i in range(1, len(headers) + 1):
            ws.column_dimensions[openpyxl.utils.get_column_letter(i)].width = 24

        ref = wb.create_sheet('How to fill this in')
        ref.append(['Column', 'What to put'])
        ref['A1'].font = Font(bold=True, size=11)
        ref['B1'].font = Font(bold=True, size=11)
        for row in [
            ['Channel *', 'General Trade  or  Alternate Channels. This decides which '
                          'National Sales Head signs the certificate, so a row it cannot '
                          'read stops the whole upload. "GT", "Alt", "Modern Trade" and '
                          '"Ecom" are also understood.'],
            ['Month *', 'Printed exactly as typed on the "Month:" line — e.g. July 2026. '
                        'A date cell is read as its month.'],
            ['Achievement % *', 'The number only — 105. The % sign is part of the '
                                'certificate artwork.'],
            ['Citation', 'Leave blank for the standard sentence. Anything typed here '
                         'replaces the whole sentence under the name.'],
            ['Title (Mr./Ms.)', 'Used only in the email greeting ("Dear Mr. Gouri Shankar"). '
                                'Left blank, the mail simply says "Dear <name>" — a title is '
                                'never guessed from a name. It is not printed on the '
                                'certificate, which carries the bare name.'],
            ['CC Emails', 'Separate several addresses with a comma.'],
        ]:
            ref.append(row)
        ref.column_dimensions['A'].width = 22
        ref.column_dimensions['B'].width = 78
        for r in ref.iter_rows(min_row=2):
            r[1].alignment = Alignment(wrap_text=True, vertical='top')

        buf = io.BytesIO()
        wb.save(buf)
        buf.seek(0)
        resp = HttpResponse(
            buf.read(),
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        resp['Content-Disposition'] = 'attachment; filename="STARS_Certificate_Template.xlsx"'
        return resp


class StarsCreateView(SessionRequiredAPIView):
    """Create + generate a SINGLE certificate from the on-screen form.

    Runs inline (one certificate is fast) and returns the outcome immediately,
    the same way one warning letter does.
    """

    def post(self, request):
        denied = _gate(request)
        if denied:
            return denied

        d = request.data
        name = str(d.get('employee_name') or '').strip()
        if not name:
            return Response({'error': 'Employee Name is required — it is the certificate.'},
                            status=400)

        send_email = str(d.get('send_email', 'false')).lower() == 'true'
        email = str(d.get('email_address') or '').strip()
        if send_email and not email:
            return Response({'error': 'Email address is required when "send email" is enabled.'},
                            status=400)

        channel, recognised = normalise_channel(d.get('channel'))
        if not recognised:
            return Response({
                'error': ('Choose the channel — "General Trade" or "Alternate Channels". '
                          'It decides which National Sales Head signs the certificate.'),
            }, status=400)

        cert = StarsCertificate.objects.create(
            employee_code=_clip_to_field(StarsCertificate, 'employee_code',
                                         str(d.get('employee_code') or '').strip()),
            employee_name=_clip_to_field(StarsCertificate, 'employee_name', name),
            salutation=_clip_to_field(StarsCertificate, 'salutation',
                                      str(d.get('salutation') or '').strip()),
            designation=_clip_to_field(StarsCertificate, 'designation',
                                       str(d.get('designation') or '').strip()),
            department=_clip_to_field(StarsCertificate, 'department',
                                      str(d.get('department') or '').strip()),
            work_location=_clip_to_field(StarsCertificate, 'work_location',
                                         str(d.get('work_location') or '').strip()),
            reporting_manager=_clip_to_field(StarsCertificate, 'reporting_manager',
                                             str(d.get('reporting_manager') or '').strip()),
            channel=channel,
            award_month=_clip_to_field(StarsCertificate, 'award_month',
                                       stars.format_month(d.get('award_month'))),
            achievement_percent=_clip_to_field(StarsCertificate, 'achievement_percent',
                                               stars.format_percent(d.get('achievement_percent'))),
            citation=str(d.get('citation') or '').strip(),
            remarks=str(d.get('remarks') or '').strip(),
            email_address=email,
            cc_emails=', '.join(_split_emails(d.get('cc_emails'))),
            status='pending',
        )

        mail_conn = None
        if send_email:
            try:
                mail_conn = _mail_connection()
                mail_conn.open()
            except Exception:
                mail_conn = None
        try:
            generated, emailed, err = _generate_and_maybe_send(cert, send_email, mail_conn)
        finally:
            if mail_conn is not None:
                try:
                    mail_conn.close()
                except Exception:
                    pass

        return Response({
            'id': cert.id, 'generated': generated, 'emailed': emailed,
            'status': cert.status, 'error': err,
            'channel': cert.channel, 'channelLabel': cert.channel_label,
            'pdf_url': f'/api/pms/stars-certificate/{cert.id}/pdf/' if cert.pdf_file else None,
        }, status=200 if generated else 500)


class StarsUploadView(SessionRequiredAPIView):
    """Bulk certificates from Excel — parses instantly, generates on a
    background thread, returns a batch_id the UI polls."""
    parser_classes = (MultiPartParser, FormParser)

    def post(self, request):
        denied = _gate(request)
        if denied:
            return denied

        send_emails = str(request.data.get('send_emails', 'false')).lower() == 'true'
        file = request.FILES.get('file')
        if not file:
            return Response({'error': 'No file provided.'}, status=400)
        try:
            wb = openpyxl.load_workbook(file, data_only=True)
            ws = wb.active
        except Exception as e:
            return Response({'error': f'Cannot read file: {e}'}, status=400)

        HEADER_MAP = {
            'sr no': 'sr_no', 'employee id': 'employee_id', 'employee code': 'employee_id',
            'employee name': 'name', 'name': 'name', 'email': 'email',
            'title (mr./ms.)': 'salutation', 'title': 'salutation',
            'salutation': 'salutation',
            'cc emails': 'cc_emails', 'cc': 'cc_emails',
            'channel': 'channel', 'month': 'award_month',
            'achievement %': 'achievement_percent', 'achievement': 'achievement_percent',
            'achievement percent': 'achievement_percent', '%': 'achievement_percent',
            'designation': 'designation', 'department': 'department',
            'work location': 'work_location', 'reporting manager': 'reporting_manager',
            'citation': 'citation', 'remarks': 'remarks',
        }
        header_row = next(ws.iter_rows(min_row=1, max_row=1, values_only=True))
        # Raw header text as typed, kept apart from col_map (our internal field
        # names) so an error can show the user their OWN column names — which
        # is what makes "I uploaded the wrong template" recognisable.
        raw_headers = [str(c).strip() for c in header_row if c is not None and str(c).strip()]
        col_map = {}
        for ci, cell in enumerate(header_row):
            if cell is None:
                continue
            key = str(cell).strip().lower().replace('*', '').strip()
            if key in HEADER_MAP:
                col_map[HEADER_MAP[key]] = ci

        REQUIRED = [('name', 'Employee Name'), ('channel', 'Channel'), ('award_month', 'Month')]
        missing = [label for field, label in REQUIRED if field not in col_map]
        if missing:
            shown = ', '.join(raw_headers[:15]) + (' …' if len(raw_headers) > 15 else '')
            return Response({
                'error': (f'Missing required column(s): {", ".join(missing)}. '
                          f'Your file has: {shown or "(no headers found)"}. '
                          f'Make sure you downloaded the S.T.A.R.S template — this looks '
                          f'like it might be a different sheet.'),
                'missing_columns': missing,
                'required_columns': [label for _, label in REQUIRED],
                'detected_columns': raw_headers,
                'mapped_columns': list(col_map.keys()),
            }, status=400)

        def get_val(row, field, default=None):
            if field not in col_map:
                return default
            ci = col_map[field]
            return row[ci] if ci < len(row) else default

        def s_val(row, field):
            return str(get_val(row, field) or '').strip()

        rows = []
        unknown_channels = []
        for ri, row in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
            name = s_val(row, 'name')
            if not name:
                continue            # a blank row is the end of the sheet, not an error
            channel, recognised = normalise_channel(get_val(row, 'channel'))
            if not recognised:
                unknown_channels.append(
                    f"row {ri} ({name}): {s_val(row, 'channel') or '(blank)'}")
            rows.append({
                'emp_id': s_val(row, 'employee_id'),
                'name': name,
                'salutation': s_val(row, 'salutation'),
                'email': s_val(row, 'email'),
                'cc_emails': ', '.join(_split_emails(get_val(row, 'cc_emails'))),
                'channel': channel,
                'award_month': stars.format_month(get_val(row, 'award_month')),
                'achievement_percent': stars.format_percent(get_val(row, 'achievement_percent')),
                'designation': s_val(row, 'designation'),
                'department': s_val(row, 'department'),
                'work_location': s_val(row, 'work_location'),
                'reporting_manager': s_val(row, 'reporting_manager'),
                'citation': s_val(row, 'citation'),
                'remarks': s_val(row, 'remarks'),
            })

        if not rows:
            return Response({'error': 'No rows with an Employee Name were found in the sheet.'},
                            status=400)

        # A channel nobody recognised means the wrong National Sales Head would
        # sign. That is refused at the point of upload rather than produced and
        # then discovered in the history — the rows are named, never counted.
        if unknown_channels:
            return Response({
                'error': ('Some rows do not say which channel the award is for, so the wrong '
                          'National Sales Head would sign them. Use "General Trade" or '
                          '"Alternate Channels".'),
                'rows': unknown_channels[:50],
                'count': len(unknown_channels),
            }, status=400)

        batch_id = f"stars_{secrets.token_hex(6)}"
        StarsCertificateBatch.objects.create(batch_id=batch_id, total=len(rows),
                                             send_emails=send_emails, status='running')
        threading.Thread(target=_process_batch, args=(rows, batch_id, send_emails),
                         daemon=True).start()
        return Response({'batch_id': batch_id, 'total': len(rows),
                         'send_emails': send_emails, 'status': 'running'})


class StarsBatchStatusView(SessionRequiredAPIView):
    """Poll a bulk run's progress."""

    def get(self, request, batch_id):
        denied = _gate(request)
        if denied:
            return denied

        from datetime import timedelta

        from django.utils import timezone
        try:
            b = StarsCertificateBatch.objects.get(batch_id=batch_id)
        except StarsCertificateBatch.DoesNotExist:
            return Response({'error': 'Batch not found'}, status=404)

        if b.status == 'running' and b.updated_at < timezone.now() - timedelta(minutes=5):
            b.status = 'error'
            b.errors = (b.errors or []) + ['Batch stalled — generation stopped unexpectedly. '
                                           'Please re-upload the remaining rows.']
            b.save(update_fields=['status', 'errors'])

        data = {
            'batch_id': b.batch_id, 'status': b.status, 'total': b.total,
            'processed': b.processed, 'generated': b.generated, 'emailed': b.emailed,
            'failed': b.failed, 'send_emails': b.send_emails, 'errors': b.errors,
        }
        if b.status == 'completed':
            reason_map = {}
            for line in (b.errors or []):
                code = str(line).split(' ', 1)[0].split(':', 1)[0].strip()
                if code:
                    reason_map.setdefault(code, str(line))
            data['results'] = [
                {'employee_id': c.employee_code, 'name': c.employee_name, 'status': c.status,
                 'email': c.email_address, 'cc': c.cc_list,
                 'channel': c.channel, 'channelLabel': c.channel_label,
                 'month': c.award_month, 'percent': c.achievement_percent,
                 'message': reason_map.get(c.employee_code, '') if c.status == 'failed' else '',
                 'pdf_url': f'/api/pms/stars-certificate/{c.id}/pdf/'}
                for c in StarsCertificate.objects.filter(batch_id=b.batch_id).order_by('id')
            ]
        return Response(data)


class StarsPDFView(SessionRequiredAPIView):
    """Download / view one generated certificate."""

    def get(self, request, certificate_id):
        denied = _gate(request)
        if denied:
            return denied

        from django.http import FileResponse
        try:
            cert = StarsCertificate.objects.get(id=certificate_id)
        except StarsCertificate.DoesNotExist:
            return Response({'error': 'Not found'}, status=404)
        if not cert.pdf_file:
            return Response({'error': 'No certificate generated for this row'}, status=404)
        return FileResponse(cert.pdf_file.open('rb'), content_type='application/pdf',
                            filename=_filename(cert))


class StarsPreviewView(SessionRequiredAPIView):
    """Render a certificate WITHOUT saving anything, so the wording and the
    signature can be proof-read before anybody is told.

    It writes no row and sends no mail, so previewing five times does not fill
    the history with five awards — the same rule as the broadcast mailer's
    test send.
    """

    def get(self, request):
        denied = _gate(request)
        if denied:
            return denied

        from django.http import HttpResponse
        q = request.query_params
        channel, _ = normalise_channel(q.get('channel'))
        pdf = stars.generate_stars_certificate_pdf(
            employee_name=(q.get('employee_name') or 'Sample Name').strip(),
            month=q.get('award_month') or '',
            achievement_percent=q.get('achievement_percent') or '',
            channel=channel,
            citation=q.get('citation') or '',
        )
        resp = HttpResponse(pdf.read(), content_type='application/pdf')
        resp['Content-Disposition'] = 'inline; filename="STARS_preview.pdf"'
        return resp


class StarsDownloadAllView(SessionRequiredAPIView):
    """Bulk-download every (optionally filtered) certificate as one ZIP."""

    def get(self, request):
        denied = _gate(request)
        if denied:
            return denied

        import zipfile

        from django.http import HttpResponse

        qs = (StarsCertificate.objects.exclude(pdf_file='')
              .exclude(pdf_file__isnull=True).order_by('employee_code'))
        certs = list(_apply_filters(qs, request))
        if not certs:
            return Response({'error': 'No certificates with a stored PDF match this filter.'},
                            status=404)

        buf = io.BytesIO()
        used = {}
        with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as zf:
            for cert in certs:
                name = _filename(cert)
                if name in used:
                    used[name] += 1
                    base, ext = name.rsplit('.', 1)
                    name = f"{base} ({used[name]}).{ext}"
                else:
                    used[name] = 0
                try:
                    cert.pdf_file.open('rb')
                    zf.writestr(name, cert.pdf_file.read())
                finally:
                    cert.pdf_file.close()
        buf.seek(0)
        resp = HttpResponse(buf.read(), content_type='application/zip')
        resp['Content-Disposition'] = (
            f'attachment; filename="APIS_STARS_Certificates_{len(certs)}.zip"')
        return resp


class StarsHistoryView(SessionRequiredAPIView):
    """Persistent dashboard of every certificate issued."""

    def get(self, request):
        denied = _gate(request)
        if denied:
            return denied

        qs = _apply_filters(StarsCertificate.objects.all().order_by('-created_at'), request)

        total_count = qs.count()
        try:
            limit = max(1, min(500, int(request.query_params.get('limit', 100))))
        except (TypeError, ValueError):
            limit = 100
        try:
            offset = max(0, int(request.query_params.get('offset', 0)))
        except (TypeError, ValueError):
            offset = 0

        page = qs[offset:offset + limit]
        results = [{
            'id': c.id, 'employee_id': c.employee_code, 'name': c.employee_name,
            'salutation': c.salutation, 'department': c.department, 'designation': c.designation,
            'email': c.email_address, 'cc': c.cc_list,
            'channel': c.channel, 'channelLabel': c.channel_label,
            'month': c.award_month, 'percent': c.achievement_percent,
            'status': c.status, 'email_sent': c.email_sent,
            'email_sent_at': c.email_sent_at.isoformat() if c.email_sent_at else None,
            'batch_id': c.batch_id, 'created_at': c.created_at.isoformat(),
            'pdf_url': f'/api/pms/stars-certificate/{c.id}/pdf/' if c.pdf_file else None,
        } for c in page]

        summary = {
            'total': total_count,
            'sent': qs.filter(status='sent').count(),
            'failed': qs.filter(status='failed').count(),
            'pending': qs.filter(status='pending').count(),
            'gt': qs.filter(channel=stars.GT).count(),
            'alt': qs.filter(channel=stars.ALT).count(),
        }
        return Response({
            'results': results, 'count': total_count,
            'limit': limit, 'offset': offset, 'summary': summary,
            'channels': [{'value': v, 'label': lbl} for v, lbl in stars.CHANNEL_CHOICES],
        })

    def delete(self, request):
        """Clear DB: permanently deletes every certificate record, its PDF on
        disk, and every S.T.A.R.S batch. Irreversible — the frontend must
        confirm. Scoped to certificates ONLY; the other letters are untouched."""
        denied = _gate(request)
        if denied:
            return denied

        certs = list(StarsCertificate.objects.all())
        deleted_files = 0
        for c in certs:
            if c.pdf_file:
                try:
                    c.pdf_file.delete(save=False)
                    deleted_files += 1
                except Exception:
                    pass
        deleted_count = len(certs)
        StarsCertificate.objects.all().delete()
        StarsCertificateBatch.objects.all().delete()
        return Response({
            'message': f'Cleared {deleted_count} certificate(s) and {deleted_files} PDF file(s).',
            'deleted': deleted_count,
        })
