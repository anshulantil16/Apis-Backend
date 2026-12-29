"""NPD Master Tracker -- tell the NPD HOD when a product is updated.

When the person given access to a product writes anything on it -- an
update, stage details, brief details -- every NPD HOD (NpdManager) gets their
own short mail, for approval or review. When an HOD writes something, nobody
is mailed: they are the person these mails are for.

Sent from NPD_EMAIL_HOST_USER -- apisfunclub@gmail.com -- and from no other
account: without NPD_EMAIL_HOST_PASSWORD (its Google App Password) nothing is
sent and a warning is logged. Same contract as Help Desk's notify: called after the save,
on a thread over SMTP, and it never raises -- a mail server that is down
cannot fail or stall an update that has already been saved.
"""
import logging
import threading

from django.conf import settings
from django.core.mail import EmailMultiAlternatives, get_connection
from django.utils.html import escape

from .models import PHASES, NpdManager

log = logging.getLogger(__name__)

SIGN_OFF = 'Regards,\nAutomation Team\nAPIS India Limited'


def _connection():
    if getattr(settings, 'EMAIL_DEV_ONLY', False):
        # No mail account on this machine: tests keep their in-memory outbox,
        # a laptop writes each mail to a file (as the FSSAI reminder does).
        if settings.EMAIL_BACKEND.endswith('locmem.EmailBackend'):
            return get_connection()
        from pms.fssai import dev_mail_dir
        return get_connection('django.core.mail.backends.filebased.EmailBackend',
                              file_path=dev_mail_dir())
    return get_connection(
        host=settings.EMAIL_HOST, port=settings.EMAIL_PORT,
        username=settings.NPD_EMAIL_HOST_USER, password=settings.NPD_EMAIL_HOST_PASSWORD,
        use_tls=settings.EMAIL_USE_TLS, timeout=30)


def _ready():
    """Only the Fun Club account sends these; without its password, nothing goes."""
    if getattr(settings, 'EMAIL_DEV_ONLY', False):
        return True
    if not (settings.NPD_EMAIL_HOST_USER and settings.NPD_EMAIL_HOST_PASSWORD):
        log.warning('NPD: NPD_EMAIL_HOST_PASSWORD is not set -- HOD mail not sent')
        return False
    return True


def _deliver(mails):
    if not _ready():
        return
    try:
        conn = _connection()
        for to, subject, body, html in mails:
            try:
                m = EmailMultiAlternatives(subject=subject, body=body, from_email=settings.NPD_EMAIL_HOST_USER,
                                           to=[to], connection=conn)
                m.attach_alternative(html, 'text/html')
                m.send(fail_silently=False)
            except Exception:
                log.exception('NPD: could not notify %s -- %s', to, subject)
    except Exception:
        log.exception('NPD: could not open the mail connection')


def _hods(actor):
    """Every NPD HOD with an address, the actor excepted."""
    rows = NpdManager.objects.select_related('user').filter(user__is_active=True)
    return [m.user for m in rows
            if m.user_id != getattr(actor, 'id', None) and '@' in (m.user.email or '')]


def _stage_label(update):
    if update.phase is not None and 0 <= update.phase < len(PHASES):
        return f'Stage {update.phase + 1}: {PHASES[update.phase]}'
    return ''


def build(product, update, who, hod_name):
    """(subject, plain text, html) for one HOD. Also what the preview URL shows."""
    stage = _stage_label(update)
    what = {'brief': 'Brief details', 'stage': 'Stage details', 'progress': 'Update'}.get(update.kind, 'Update')
    subject = f'NPD: {product.product} - {PHASES[update.phase] if stage else what} - updated by {who}'[:150]
    decision = {'accept': 'Accepted', 'reject': 'Rejected'}.get(update.decision, '')
    activity = ' / '.join(x for x in (update.pack_level, update.status) if x)
    rows = [
        ('Product', f'{product.sr}. {product.product}'),
        ('Brand / Category', ' / '.join(x for x in (product.brand, product.category) if x)),
        ('Version', product.version),
        ('Stage', stage or what),
        ('Activity', activity),
        ('Decision', decision),
        ('Stage complete', 'Yes' if update.completed_stage else ''),
        ('Updated by', who),
        ('Date', update.on_date.strftime('%d-%m-%Y')),
    ]
    rows = [(k, str(v)) for k, v in rows if str(v or '').strip()]
    base = (getattr(settings, 'PORTAL_BASE_URL', '') or '').rstrip('/')
    heading = stage or what
    note = (update.note or '').strip()

    # -- plain text (mail apps that do not show HTML) --
    width = max(len(k) for k, _ in rows)
    lines = [f'Dear {hod_name},', '', f'{who} has updated an NPD product, for your approval or review.', '',
             f'== {heading} ==']
    if activity or decision:
        lines.append(' - '.join(x for x in (activity, decision) if x))
    lines += [note or '(no note written)', '', 'Details', '-------', *[f'{k.ljust(width)} : {v}' for k, v in rows]]
    if base:
        lines += ['', f'Open NPD Master Tracker: {base}']
    lines += ['', SIGN_OFF]
    text = '\n'.join(lines) + '\n'

    # -- html: inline styles only, as mail clients strip <style> --
    e = escape
    chips = ''.join(
        f'<span style="display:inline-block;margin:0 6px 6px 0;padding:3px 10px;border-radius:999px;'
        f'font-size:12px;font-weight:700;background:{bg};color:{fg};border:1px solid {fg}33">{e(t)}</span>'
        for t, bg, fg in [
            (activity, '#ffffff', '#c2410c'),
            (decision, '#dcfce7' if update.decision == 'accept' else '#ffe4e6',
             '#15803d' if update.decision == 'accept' else '#be123c'),
            ('Stage complete' if update.completed_stage else '', '#dcfce7', '#15803d'),
        ] if t)
    note_html = e(note).replace('\n', '<br>') if note else \
        '<span style="color:#94a3b8;font-style:italic">No note written.</span>'
    table = ''.join(
        f'<tr style="background:{"#fffbeb" if i % 2 else "#ffffff"}">'
        f'<td style="padding:8px 12px;border-bottom:1px solid #f1f5f9;color:#64748b;font-size:13px;width:38%">{e(k)}</td>'
        f'<td style="padding:8px 12px;border-bottom:1px solid #f1f5f9;color:#0f172a;font-size:13px;font-weight:600">{e(v)}</td></tr>'
        for i, (k, v) in enumerate(rows))
    button = (f'<p style="margin:22px 0 0"><a href="{e(base)}" style="display:inline-block;background:#f97316;color:#ffffff;'
              f'text-decoration:none;font-weight:700;font-size:14px;padding:10px 20px;border-radius:10px">'
              f'Open NPD Master Tracker</a></p>') if base else ''
    html = f"""<!DOCTYPE html><html><body style="margin:0;padding:0;background:#f8fafc">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#f8fafc;padding:24px 0">
<tr><td align="center">
<table role="presentation" width="600" cellpadding="0" cellspacing="0" style="max-width:600px;width:100%;background:#ffffff;
 border-radius:14px;overflow:hidden;border:1px solid #e2e8f0;font-family:Segoe UI,Arial,sans-serif">
 <tr><td style="background:#f59e0b;background:linear-gradient(90deg,#fbbf24,#f97316);padding:18px 24px">
  <div style="color:#ffffff;font-size:12px;font-weight:700;letter-spacing:1px;text-transform:uppercase">NPD Master Tracker</div>
  <div style="color:#ffffff;font-size:20px;font-weight:800;margin-top:4px">{e(product.product)}</div>
  <div style="color:#fff7ed;font-size:13px;margin-top:2px">Updated for your approval or review</div>
 </td></tr>
 <tr><td style="padding:22px 24px 6px;color:#334155;font-size:14px;line-height:1.5">
  Dear {e(hod_name)},<br><br><b>{e(who)}</b> has updated an NPD product, for your approval or review.
 </td></tr>
 <tr><td style="padding:12px 24px">
  <div style="border:1px solid #fed7aa;border-left:5px solid #f97316;background:#fff7ed;border-radius:10px;padding:14px 16px">
   <div style="color:#9a3412;font-size:15px;font-weight:800;margin-bottom:8px">{e(heading)}</div>
   {f'<div>{chips}</div>' if chips else ''}
   <div style="color:#0f172a;font-size:14px;line-height:1.55">{note_html}</div>
  </div>
 </td></tr>
 <tr><td style="padding:12px 24px 4px">
  <div style="color:#c2410c;font-size:11px;font-weight:800;letter-spacing:1px;text-transform:uppercase;margin-bottom:6px">Details</div>
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border:1px solid #f1f5f9;border-radius:8px;border-collapse:separate">{table}</table>
  {button}
 </td></tr>
 <tr><td style="padding:22px 24px 24px;color:#475569;font-size:13px;line-height:1.5">
  Regards,<br>Automation Team<br>APIS India Limited
 </td></tr>
</table>
</td></tr></table></body></html>"""
    return subject, text, html


def product_updated(product, update, actor):
    """Mail the NPD HODs about one update, unless an HOD wrote it."""
    try:
        if NpdManager.objects.filter(user_id=getattr(actor, 'id', None)).exists():
            return
        hods = _hods(actor)
        if not hods:
            return
        who = actor.name or actor.email or 'Someone'
        mails = []
        for hod in hods:
            subject, text, html = build(product, update, who, hod.name or 'Sir/Madam')
            mails.append((hod.email.strip(), subject, text, html))
        if 'smtp' in (getattr(settings, 'EMAIL_BACKEND', '') or '') and not getattr(settings, 'EMAIL_DEV_ONLY', False):
            threading.Thread(target=_deliver, args=(mails,), daemon=True).start()
        else:
            _deliver(mails)
    except Exception:
        log.exception('NPD: notification failed')
