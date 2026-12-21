"""Daily PO receipt reminder. Run from cron once a day, e.g. 09:30 IST:

    30 9 * * *  cd <backend> && ./venv/bin/python manage.py send_po_reminders

Sends only when the daily mail is switched on in Letters Generator, there is
somebody to send to, and at least one PO line is overdue (up to
po_reminder.MAX_OVERDUE_DAYS) or due within po_reminder.DUE_DAYS. At most once
per day unless --force.
"""
from django.core.management.base import BaseCommand
from django.utils import timezone

from pms import po_reminder as po
from pms.fssai import dmy
from pms.models import PoMailLog, PoReminderConfig


class Command(BaseCommand):
    help = 'Mail the overdue / due-soon PO receipt list to the configured people.'

    def add_arguments(self, parser):
        parser.add_argument('--force', action='store_true',
                            help="Send even if today's mail already went out.")
        parser.add_argument('--dry-run', action='store_true',
                            help='Say what would be sent; send nothing.')

    def handle(self, *args, force=False, dry_run=False, **opts):
        cfg = PoReminderConfig.get()
        today = timezone.localdate()
        if not cfg.auto_enabled:
            self.stdout.write('Daily PO mail is switched off - nothing sent.')
            return
        if not cfg.recipients:
            self.stdout.write('No recipients configured - nothing sent.')
            return
        if not force and PoMailLog.objects.filter(kind='auto', for_date=today, ok=True).exists():
            self.stdout.write(f'Already sent for {dmy(today)} - nothing sent.')
            return
        overdue, due_soon = po.due(today)
        n_late, n_soon = overdue.count(), due_soon.count()
        if not n_late and not n_soon:
            self.stdout.write('Nothing overdue or due soon - nothing sent.')
            return
        who = ', '.join(r['email'] for r in cfg.recipients)
        if dry_run:
            self.stdout.write(f'Would mail {who}: {n_late} overdue, {n_soon} due soon.')
            return
        lg = po.send('auto', cfg.recipients, sent_by='Daily job', today=today, cc=cfg.cc)
        if lg.ok:
            self.stdout.write(self.style.SUCCESS(f'Mailed {who}: {n_late} overdue, {n_soon} due soon.'))
        else:
            self.stderr.write(f'Failed: {lg.error}')
