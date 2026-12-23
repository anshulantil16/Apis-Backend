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
from django.core.mail import EmailMessage, get_connection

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
        for to, subject, body in mails:
            try:
                EmailMessage(subject=subject, body=body, from_email=settings.NPD_EMAIL_HOST_USER,
                             to=[to], connection=conn).send(fail_silently=False)
            except Exception:
                log.exception('NPD: could not notify %s -- %s', to, subject)
    except Exception:
        log.exception('NPD: could not open the mail connection')


def _hods(actor):
    """Every NPD HOD with an address, the actor excepted."""
    rows = NpdManager.objects.select_related('user').filter(user__is_active=True)
    return [m.user for m in rows
            if m.user_id != getattr(actor, 'id', None) and '@' in (m.user.email or '')]


def product_updated(product, update, actor):
    """Mail the NPD HODs about one update, unless an HOD wrote it."""
    try:
        if NpdManager.objects.filter(user_id=getattr(actor, 'id', None)).exists():
            return
        hods = _hods(actor)
        if not hods:
            return
        who = actor.name or actor.email or 'Someone'
        stage = PHASES[update.phase] if update.phase is not None and 0 <= update.phase < len(PHASES) else ''
        what = {'brief': 'Brief details added', 'stage': 'Stage details added', 'progress': 'Update'}.get(update.kind, 'Update')
        subject = f'NPD: {product.product} - {stage or what} - updated by {who}'[:150]
        decision = {'accept': 'Accepted', 'reject': 'Rejected'}.get(update.decision, '')
        status = ' / '.join(x for x in (update.pack_level, update.status, decision) if x)
        rows = [
            ('Product', f'{product.sr}. {product.product}'),
            ('Brand / Category', ' / '.join(x for x in (product.brand, product.category) if x)),
            ('Version', product.version),
            ('Stage', stage),
            ('Status', status),
            ('Stage complete', 'Yes' if update.completed_stage else ''),
            ('Updated by', who),
            ('Date', update.on_date.strftime('%d-%m-%Y')),
        ]
        rows = [(k, str(v)) for k, v in rows if str(v or '').strip()]
        width = max(len(k) for k, _ in rows)
        base = (getattr(settings, 'PORTAL_BASE_URL', '') or '').rstrip('/')
        mails = []
        for hod in hods:
            lines = [f'Dear {hod.name or "Sir/Madam"},', '',
                     f'{who} has updated an NPD product, for your approval or review.', '',
                     *[f'{k.ljust(width)} : {v}' for k, v in rows]]
            if update.note:
                lines += ['', 'Note:', update.note]
            if base:
                lines += ['', f'Open the intranet and go to NPD Master Tracker: {base}']
            lines += ['', SIGN_OFF]
            mails.append((hod.email.strip(), subject, '\n'.join(lines) + '\n'))
        if 'smtp' in (getattr(settings, 'EMAIL_BACKEND', '') or '') and not getattr(settings, 'EMAIL_DEV_ONLY', False):
            threading.Thread(target=_deliver, args=(mails,), daemon=True).start()
        else:
            _deliver(mails)
    except Exception:
        log.exception('NPD: notification failed')
