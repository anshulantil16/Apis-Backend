"""Daily FSSAI licence reminder. Run from cron once a day, e.g. 09:30 IST:

    30 9 * * *  cd <backend> && ./venv/bin/python manage.py send_fssai_reminders

Sends only when the daily mail is switched on in Letters Generator, there is
somebody to send to, and at least one customer has expired or expires within
fssai.WARN_DAYS. It sends at most once per day: a second run the same day
(cron retried, someone ran it by hand) does nothing unless --force.

--from-erp makes it the whole pipeline, with nobody touching a file:

    30 10 * * *  cd <backend> && ./venv/bin/python manage.py send_fssai_reminders --from-erp

opens the ERP, downloads Customer List, loads it as the FSSAI customer list
(what "Upload customer Excel" does), then mails as above. The download runs
only when a mail is actually going to go out today - switched on, somebody to
send to, not already sent - so a day it is switched off never signs in to the
ERP. If the ERP cannot be reached or its file cannot be read, the mail still
goes out from the last list that was loaded, and the failure is printed to
stderr for the cron log: a reminder from yesterday's list is more use than no
reminder.
"""
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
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
        parser.add_argument('--from-erp', action='store_true',
                            help='First download Customer List from the ERP and load it.')

    def handle(self, *args, force=False, dry_run=False, from_erp=False, **opts):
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
        if from_erp:
            if dry_run:
                self.stdout.write('Would download Customer List from the ERP and load it first.')
            else:
                try:
                    call_command('download_erp_customers', do_import=True,
                                 stdout=self.stdout, stderr=self.stderr)
                except CommandError as e:
                    cfg.refresh_from_db()
                    when = timezone.localtime(cfg.uploaded_at).strftime('%d-%m-%Y %H:%M') \
                        if cfg.uploaded_at else 'never'
                    self.stderr.write(f'ERP refresh FAILED ({e}). Sending from the list '
                                      f'loaded {when} instead.')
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
