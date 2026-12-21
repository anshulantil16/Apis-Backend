"""PO receipt reminders - Letters Generator card #6, the HTTP surface.

Same shape as fssai_reminders.py: upload the ERP purchase-line sheet, choose
who is mailed (and CC), send now / test to me, or leave it to the daily job
(`manage.py send_po_reminders`). Rules live in pms/po_reminder.py.

Every endpoint needs the Letters Generator grant (AppKey.OFFER_LETTERS): the
recipients setting decides where a vendor/PO list is mailed.
"""
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import transaction
from django.utils import timezone
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response

from accounts.auth import SessionRequiredAPIView, require_app
from accounts.models import AppKey
from accounts.moderation import log_activity

from .. import po_reminder as po
from ..fssai import dmy
from ..models import PoMailLog, PoReceiptLine, PoReminderConfig

MAX_UPLOAD_BYTES = 15 * 1024 * 1024


def _gate(request):
    return require_app(request, AppKey.OFFER_LETTERS)


def _row(r, today):
    c = po.cells(r, today)
    return {'id': r.id, 'vendor': c[0], 'status': c[1], 'no': c[2], 'description': c[3],
            'orderDate': c[4], 'expectedDate': c[5], 'dueSoon': c[6],
            'daysOverdue': int(c[7]) if c[7] else None}


def _log(lg):
    return {'id': lg.id, 'kind': lg.kind, 'kindLabel': lg.get_kind_display(),
            'forDate': dmy(lg.for_date),
            'sentAt': timezone.localtime(lg.sent_at).strftime('%d-%m-%Y %H:%M'),
            'sentBy': lg.sent_by, 'recipients': lg.recipients, 'cc': lg.cc,
            'overdue': lg.overdue_count, 'due': lg.due_count, 'ok': lg.ok, 'error': lg.error}


def _state(user):
    cfg = PoReminderConfig.get()
    today = timezone.localdate()
    overdue, due_soon = po.due(today)
    overdue, due_soon = list(overdue), list(due_soon)
    first = (cfg.recipients or [{'name': ''}])[0]
    subject, text, html = po.build_mail(first.get('name', ''), today, overdue, due_soon)
    return {
        'today': dmy(today),
        'dueDays': po.DUE_DAYS,
        'maxOverdueDays': po.MAX_OVERDUE_DAYS,
        'maxRecipients': po.MAX_RECIPIENTS,
        'maxCc': po.MAX_CC,
        'config': {
            'recipients': cfg.recipients, 'cc': cfg.cc, 'autoEnabled': cfg.auto_enabled,
            'fileName': cfg.file_name, 'uploadedBy': cfg.uploaded_by,
            'uploadedAt': (timezone.localtime(cfg.uploaded_at).strftime('%d-%m-%Y %H:%M')
                           if cfg.uploaded_at else ''),
            'rowCount': cfg.row_count,
        },
        'overdue': [_row(r, today) for r in overdue],
        'dueSoon': [_row(r, today) for r in due_soon],
        'preview': {'subject': subject, 'text': text, 'html': html,
                    'from': settings.FSSAI_EMAIL_HOST_USER or settings.DEFAULT_FROM_EMAIL,
                    'to': first.get('email', ''), 'toName': first.get('name', ''),
                    'cc': cfg.cc, 'attachment': po.attachment_name(today)},
        'devOnly': bool(getattr(settings, 'EMAIL_DEV_ONLY', False)),
        'lastAuto': next((_log(lg) for lg in PoMailLog.objects.filter(kind='auto')[:1]), None),
    }


class PoStateView(SessionRequiredAPIView):
    def get(self, request):
        user, err = _gate(request)
        if err:
            return err
        return Response(_state(user))


class PoUploadView(SessionRequiredAPIView):
    """POST an .xlsx; it REPLACES the stored PO lines."""
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request):
        user, err = _gate(request)
        if err:
            return err
        f = request.FILES.get('file')
        if not f:
            return Response({'error': 'Choose the PO Excel file first.'}, status=400)
        if not f.name.lower().endswith('.xlsx'):
            return Response({'error': 'Upload an .xlsx file (Excel workbook). '
                                      'For an old .xls, open it and Save As .xlsx.'}, status=400)
        if f.size > MAX_UPLOAD_BYTES:
            return Response({'error': 'That file is over 15 MB.'}, status=400)
        try:
            rows, problems, blank, hidden = po.read_sheet(f)
        except ValueError as e:
            return Response({'error': str(e)}, status=400)
        if not rows:
            return Response({'error': 'No PO lines with a readable expected receipt date were found.',
                             'problems': problems[:50]}, status=400)
        with transaction.atomic():
            PoReceiptLine.objects.all().delete()
            PoReceiptLine.objects.bulk_create([PoReceiptLine(**r) for r in rows], batch_size=1000)
            cfg = PoReminderConfig.get()
            cfg.file_name = f.name[:255]
            cfg.uploaded_by = user.name[:200]
            cfg.uploaded_at = timezone.now()
            cfg.row_count = len(rows)
            cfg.save()
        log_activity(user, 'created', summary=f'PO receipt list uploaded ({len(rows)} lines)',
                     detail={'file': f.name, 'rows': len(rows), 'skipped': len(problems),
                             'no_expected_date': blank, 'hidden_skipped': hidden},
                     request=request, object_type='po_receipt_lines')
        out = _state(user)
        out['uploaded'] = {'rows': len(rows), 'skipped': len(problems),
                           'problems': problems[:50], 'blank': blank,
                           'hidden': hidden}
        return Response(out)


class PoSettingsView(SessionRequiredAPIView):
    """POST {recipients: [{name, email}], cc: [email], autoEnabled}."""
    parser_classes = [JSONParser]

    def post(self, request):
        user, err = _gate(request)
        if err:
            return err
        data = request.data if isinstance(request.data, dict) else {}
        raw = data.get('recipients', [])
        if not isinstance(raw, list):
            return Response({'error': 'recipients must be a list.'}, status=400)
        recips, seen = [], set()
        for r in raw:
            if not isinstance(r, dict):
                continue
            name = str(r.get('name') or '').strip()[:100]
            email = str(r.get('email') or '').strip().lower()[:254]
            if not name and not email:
                continue
            try:
                validate_email(email)
            except ValidationError:
                return Response({'error': f'"{email or name}" is not a valid email address.'},
                                status=400)
            if not name:
                return Response({'error': f'Give a name for {email} (used in "Dear ...").'},
                                status=400)
            if email in seen:
                continue
            seen.add(email)
            recips.append({'name': name, 'email': email})
        if len(recips) > po.MAX_RECIPIENTS:
            return Response({'error': f'At most {po.MAX_RECIPIENTS} people.'}, status=400)
        raw_cc = data.get('cc', [])
        if not isinstance(raw_cc, list):
            return Response({'error': 'cc must be a list.'}, status=400)
        cc = []
        for e in raw_cc:
            email = str(e or '').strip().lower()[:254]
            if not email:
                continue
            try:
                validate_email(email)
            except ValidationError:
                return Response({'error': f'CC "{email}" is not a valid email address.'}, status=400)
            if email not in seen and email not in cc:
                cc.append(email)
        if len(cc) > po.MAX_CC:
            return Response({'error': f'At most {po.MAX_CC} people in CC.'}, status=400)
        auto = bool(data.get('autoEnabled'))
        if auto and not recips:
            return Response({'error': 'Add at least one person before turning the daily mail on.'},
                            status=400)
        cfg = PoReminderConfig.get()
        before = {'recipients': [r['email'] for r in cfg.recipients], 'cc': cfg.cc,
                  'auto': cfg.auto_enabled}
        cfg.recipients, cfg.cc, cfg.auto_enabled = recips, cc, auto
        cfg.save()
        log_activity(user, 'edited', summary='PO reminder settings changed',
                     detail={'before': before,
                             'after': {'recipients': [r['email'] for r in recips], 'cc': cc,
                                       'auto': auto}},
                     request=request, object_type='po_reminder_config', object_id=cfg.pk)
        return Response(_state(user))


class PoSendView(SessionRequiredAPIView):
    """POST {mode: 'test'} mails only the caller; {mode: 'now'} mails the saved list."""
    parser_classes = [JSONParser]

    def post(self, request):
        user, err = _gate(request)
        if err:
            return err
        mode = (request.data or {}).get('mode')
        cfg = PoReminderConfig.get()
        if not cfg.row_count:
            return Response({'error': 'Upload the PO sheet first.'}, status=400)
        if mode == 'test':
            if not user.email:
                return Response({'error': 'Your directory entry has no email address.'}, status=400)
            recips, kind = [{'name': user.name, 'email': user.email}], 'test'
        elif mode == 'now':
            if not cfg.recipients:
                return Response({'error': 'Add the people to mail first, and save.'}, status=400)
            overdue, due_soon = po.due()
            if not overdue.exists() and not due_soon.exists():
                return Response({'error': 'Nothing is overdue or due in the next '
                                          f'{po.DUE_DAYS} days - no mail sent.'}, status=400)
            recips, kind = cfg.recipients, 'manual'
        else:
            return Response({'error': "mode must be 'test' or 'now'."}, status=400)
        # A test goes to the caller alone - never to the CC list.
        lg = po.send(kind, recips, sent_by=user.name, cc=cfg.cc if kind == 'manual' else None)
        log_activity(user, 'published', summary=f'PO receipt reminder mailed ({kind})',
                     detail={'to': lg.recipients, 'cc': lg.cc, 'ok': lg.ok},
                     request=request, object_type='po_mail_log', object_id=lg.pk)
        if not lg.ok:
            return Response({'error': f'Some mails failed: {lg.error}', 'log': _log(lg)}, status=502)
        return Response({'log': _log(lg)})


class PoHistoryView(SessionRequiredAPIView):
    """GET recent sends. `summary` feeds the Letters Generator hub card."""

    def get(self, request):
        user, err = _gate(request)
        if err:
            return err
        try:
            limit = max(1, min(int(request.GET.get('limit', 50)), 200))
        except ValueError:
            limit = 50
        qs = PoMailLog.objects.all()
        return Response({
            'summary': {'total': qs.count(), 'sent': qs.filter(ok=True).count()},
            'items': [_log(lg) for lg in qs[:limit]],
        })


class PoDownloadView(SessionRequiredAPIView):
    """GET today's two lists as .xlsx (the page's "Download Excel"; not mailed)."""

    def get(self, request):
        user, err = _gate(request)
        if err:
            return err
        from django.http import HttpResponse
        today = timezone.localdate()
        overdue, due_soon = po.due(today)
        resp = HttpResponse(
            po.build_workbook(today, list(overdue), list(due_soon)),
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        resp['Content-Disposition'] = f'attachment; filename="{po.attachment_name(today)}"'
        return resp
