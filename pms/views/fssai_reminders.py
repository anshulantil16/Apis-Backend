"""FSSAI licence reminders - Letters Generator card #5.

Upload the ERP customer sheet, choose who is mailed, and either send now or
leave the daily job (`manage.py send_fssai_reminders`) to do it. The logic
lives in pms/fssai.py; this module is the HTTP surface.

Every endpoint needs the Letters Generator grant (AppKey.OFFER_LETTERS), not
just a session: the sheet is a customer list and the recipients setting
decides where it is mailed.
"""
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import transaction
from django.utils import timezone
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response

from accounts.auth import SessionRequiredAPIView, require_app
from accounts.models import AppKey
from accounts.moderation import log_activity

from .. import fssai
from ..models import FssaiCustomer, FssaiMailLog, FssaiReminderConfig

MAX_UPLOAD_BYTES = 10 * 1024 * 1024


def _gate(request):
    return require_app(request, AppKey.OFFER_LETTERS)


def _row(c):
    return {'code': c.code, 'name': c.name, 'city': c.city,
            'postingGroup': c.posting_group, 'priceGroup': c.price_group,
            'startDate': fssai.dmy(c.start_date), 'endDate': fssai.dmy(c.end_date),
            'endIso': c.end_date.isoformat()}


def _log(lg):
    return {'id': lg.id, 'kind': lg.kind, 'kindLabel': lg.get_kind_display(),
            'forDate': fssai.dmy(lg.for_date),
            'sentAt': timezone.localtime(lg.sent_at).strftime('%d-%m-%Y %H:%M'),
            'sentBy': lg.sent_by, 'recipients': lg.recipients, 'cc': lg.cc,
            'expired': lg.expired_count, 'expiring': lg.expiring_count,
            'ok': lg.ok, 'error': lg.error}


def _state(user):
    cfg = FssaiReminderConfig.get()
    today = timezone.localdate()
    expired, expiring = fssai.due(today)
    expired, expiring = list(expired), list(expiring)
    first = (cfg.recipients or [{'name': ''}])[0]
    subject, text, html = fssai.build_mail(first.get('name', ''), today, expired, expiring,
                                           cfg.signed_by or user.name)
    from django.conf import settings
    sender = settings.OFFER_LETTER_EMAIL_HOST_USER or settings.DEFAULT_FROM_EMAIL
    return {
        'today': fssai.dmy(today),
        'warnDays': fssai.WARN_DAYS,
        'maxRecipients': fssai.MAX_RECIPIENTS,
        'maxCc': fssai.MAX_CC,
        'config': {
            'recipients': cfg.recipients, 'cc': cfg.cc, 'signedBy': cfg.signed_by,
            'autoEnabled': cfg.auto_enabled,
            'fileName': cfg.file_name, 'uploadedBy': cfg.uploaded_by,
            'uploadedAt': (timezone.localtime(cfg.uploaded_at).strftime('%d-%m-%Y %H:%M')
                           if cfg.uploaded_at else ''),
            'rowCount': cfg.row_count,
        },
        'expired': [_row(c) for c in expired],
        'expiring': [_row(c) for c in expiring],
        'preview': {'subject': subject, 'text': text, 'html': html, 'from': sender,
                    'to': first.get('email', ''), 'toName': first.get('name', ''),
                    'cc': cfg.cc},
        # No mail account on this machine: sends are written to files, not mailed.
        'devOnly': bool(getattr(settings, 'EMAIL_DEV_ONLY', False)),
        'lastAuto': next((_log(lg) for lg in FssaiMailLog.objects.filter(kind='auto')[:1]), None),
    }


class FssaiStateView(SessionRequiredAPIView):
    """GET everything the page shows: settings, today's two lists, a preview."""

    def get(self, request):
        user, err = _gate(request)
        if err:
            return err
        return Response(_state(user))


class FssaiUploadView(SessionRequiredAPIView):
    """POST an .xlsx; it REPLACES the stored customer list."""
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request):
        user, err = _gate(request)
        if err:
            return err
        f = request.FILES.get('file')
        if not f:
            return Response({'error': 'Choose the customer Excel file first.'}, status=400)
        if not f.name.lower().endswith('.xlsx'):
            return Response({'error': 'Upload an .xlsx file (Excel workbook). '
                                      'For an old .xls, open it and Save As .xlsx.'}, status=400)
        if f.size > MAX_UPLOAD_BYTES:
            return Response({'error': 'That file is over 10 MB.'}, status=400)
        try:
            rows, problems, blank = fssai.read_sheet(f)
        except ValueError as e:
            return Response({'error': str(e)}, status=400)
        if not rows:
            return Response({'error': 'No customers with a readable end date were found.',
                             'problems': problems[:50]}, status=400)

        with transaction.atomic():
            FssaiCustomer.objects.all().delete()
            FssaiCustomer.objects.bulk_create([FssaiCustomer(**r) for r in rows],
                                              batch_size=1000)
            cfg = FssaiReminderConfig.get()
            cfg.file_name = f.name[:255]
            cfg.uploaded_by = user.name[:200]
            cfg.uploaded_at = timezone.now()
            cfg.row_count = len(rows)
            if not cfg.signed_by:
                cfg.signed_by = user.name[:120]
            cfg.save()

        log_activity(user, 'created', summary=f'FSSAI customer list uploaded ({len(rows)} rows)',
                     detail={'file': f.name, 'rows': len(rows), 'skipped': len(problems),
                             'no_end_date': blank},
                     request=request, object_type='fssai_customers')
        out = _state(user)
        out['uploaded'] = {'rows': len(rows), 'skipped': len(problems),
                           'problems': problems[:50], 'blank': blank}
        return Response(out)


class FssaiSettingsView(SessionRequiredAPIView):
    """POST {recipients: [{name, email}], signedBy, autoEnabled}."""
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
        if len(recips) > fssai.MAX_RECIPIENTS:
            return Response({'error': f'At most {fssai.MAX_RECIPIENTS} people.'}, status=400)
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
            if email not in seen and email not in cc:   # already a recipient: skip
                cc.append(email)
        if len(cc) > fssai.MAX_CC:
            return Response({'error': f'At most {fssai.MAX_CC} people in CC.'}, status=400)
        auto = bool(data.get('autoEnabled'))
        if auto and not recips:
            return Response({'error': 'Add at least one person before turning the daily mail on.'},
                            status=400)

        cfg = FssaiReminderConfig.get()
        before = {'recipients': [r['email'] for r in cfg.recipients], 'cc': cfg.cc,
                  'auto': cfg.auto_enabled}
        cfg.recipients = recips
        cfg.cc = cc
        cfg.signed_by = str(data.get('signedBy') or '').strip()[:120]
        cfg.auto_enabled = auto
        cfg.save()
        log_activity(user, 'edited', summary='FSSAI reminder settings changed',
                     detail={'before': before,
                             'after': {'recipients': [r['email'] for r in recips], 'cc': cc,
                                       'auto': auto}},
                     request=request, object_type='fssai_reminder_config', object_id=cfg.pk)
        return Response(_state(user))


class FssaiSendView(SessionRequiredAPIView):
    """POST {mode: 'test'} mails only the caller; {mode: 'now'} mails the saved list."""
    parser_classes = [JSONParser]

    def post(self, request):
        user, err = _gate(request)
        if err:
            return err
        mode = (request.data or {}).get('mode')
        cfg = FssaiReminderConfig.get()
        if not cfg.row_count:
            return Response({'error': 'Upload the customer sheet first.'}, status=400)
        if mode == 'test':
            if not user.email:
                return Response({'error': 'Your directory entry has no email address.'}, status=400)
            recips, kind = [{'name': user.name, 'email': user.email}], 'test'
        elif mode == 'now':
            if not cfg.recipients:
                return Response({'error': 'Add the people to mail first, and save.'}, status=400)
            expired, expiring = fssai.due()
            if not expired.exists() and not expiring.exists():
                return Response({'error': 'Nothing has expired or is expiring - no mail sent.'},
                                status=400)
            recips, kind = cfg.recipients, 'manual'
        else:
            return Response({'error': "mode must be 'test' or 'now'."}, status=400)

        # A test goes to the caller alone - never to the CC list.
        lg = fssai.send(kind, recips, sent_by=user.name, cc=cfg.cc if kind == 'manual' else None)
        log_activity(user, 'published', summary=f'FSSAI reminder mailed ({kind})',
                     detail={'to': lg.recipients, 'cc': lg.cc, 'ok': lg.ok},
                     request=request, object_type='fssai_mail_log', object_id=lg.pk)
        if not lg.ok:
            return Response({'error': f'Some mails failed: {lg.error}', 'log': _log(lg)}, status=502)
        return Response({'log': _log(lg)})


class FssaiHistoryView(SessionRequiredAPIView):
    """GET recent sends. `summary` feeds the Letters Generator hub card."""

    def get(self, request):
        user, err = _gate(request)
        if err:
            return err
        try:
            limit = max(1, min(int(request.GET.get('limit', 50)), 200))
        except ValueError:
            limit = 50
        qs = FssaiMailLog.objects.all()
        return Response({
            'summary': {'total': qs.count(), 'sent': qs.filter(ok=True).count()},
            'items': [_log(lg) for lg in qs[:limit]],
        })
