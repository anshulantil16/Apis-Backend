"""Daily FSSAI licence reminder. Run from cron once a day, e.g. 09:30 IST:

    30 9 * * *  cd <backend> && ./venv/bin/python manage.py send_fssai_reminders

Sends only when the daily mail is switched on in Letters Generator, there is
somebody to send to, and at least one customer has expired or expires within
fssai.WARN_DAYS. It sends at most once per day: a second run the same day
(cron retried, someone ran it by hand) does nothing unless --force.
"""
from django.core.management.base import BaseCommand
from django.utils import timezone

from pms import fssai
from pms.models import FssaiMailLog, FssaiReminderConfig


class Command(BaseCommand):
    help = 'Mail the FSSAI expired / expiring customer list to the configured people.'

    def add_arguments(self, parser):
        parser.add_argument('--force', action='store_true',
                            help="Send even if today's mail already went out.")
        parser.add_argument('--dry-run', action='store_true',
                            help='Say what would be sent; send nothing.')

    def handle(self, *args, force=False, dry_run=False, **opts):
        cfg = FssaiReminderConfig.get()
        today = timezone.localdate()
        if not cfg.auto_enabled:
            self.stdout.write('Daily FSSAI mail is switched off - nothing sent.')
            return
        if not cfg.recipients:
            self.stdout.write('No recipients configured - nothing sent.')
            return
        if not force and FssaiMailLog.objects.filter(kind='auto', for_date=today, ok=True).exists():
            self.stdout.write(f'Already sent for {fssai.dmy(today)} - nothing sent.')
            return
        expired, expiring = fssai.due(today)
        n_exp, n_soon = expired.count(), expiring.count()
        if not n_exp and not n_soon:
            self.stdout.write('Nothing expired or expiring - nothing sent.')
            return
        who = ', '.join(r['email'] for r in cfg.recipients)
        if dry_run:
            self.stdout.write(f'Would mail {who}: {n_exp} expired, {n_soon} expiring.')
            return
        lg = fssai.send('auto', cfg.recipients, sent_by='Daily job', today=today, cc=cfg.cc)
        if lg.ok:
            self.stdout.write(self.style.SUCCESS(f'Mailed {who}: {n_exp} expired, {n_soon} expiring.'))
        else:
            self.stderr.write(f'Failed: {lg.error}')
