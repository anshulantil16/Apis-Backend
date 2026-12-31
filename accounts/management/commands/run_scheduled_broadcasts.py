"""Fire any company mail whose scheduled moment has come. Run from cron.

    */5 * * * * root  cd <backend> && ./venv/bin/python manage.py run_scheduled_broadcasts

**One cron line, installed once, for every future broadcast.** The screen
sets the time; this only asks "is anything due". That is deliberately the
other way round from the FSSAI and PO reminders, which each have their own
line: those are a fixed daily job, this is a date somebody picks in a
browser, and editing `/etc/cron.d` from a web request is not something this
portal is going to do.

**It waits for the send to finish, and that is not optional.** The send runs
on a thread so that a browser request can return at once; a cron process has
no such need and exiting would kill the thread mid-run, which looked fine in
testing and would have sent about four mails. So this command blocks until
the campaign leaves SENDING.

It is safe to run as often as you like, and safe for two to overlap: a
campaign is moved out of SCHEDULED the moment it starts, and the send skips
anybody already mailed in any case.

Five minutes of granularity is the trade. A greeting timed for midnight can
land at 00:04, which nobody minds; a tighter schedule is `*/1` and costs a
process a minute.
"""
import time

from django.core.management.base import BaseCommand
from django.utils import timezone

from accounts import broadcast_run

# How often the wait loop asks whether the thread has finished.
POLL_SECONDS = 5


class Command(BaseCommand):
    help = 'Send any company mail whose scheduled time has arrived.'

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true',
                            help='Say what is due; send nothing.')

    def handle(self, *args, dry_run=False, **opts):
        now = timezone.now()
        due = list(broadcast_run.due(now))
        if not due:
            self.stdout.write(f'{timezone.localtime(now):%d-%m-%Y %H:%M} - nothing due.')
            return
        for campaign in due:
            when = timezone.localtime(campaign.scheduled_for)
            people, _held, _problems = broadcast_run.people_for(campaign)
            if dry_run:
                self.stdout.write(f'Would send "{campaign.title}" (due {when:%d-%m-%Y %H:%M}) '
                                  f'to {len(people)} people.')
                continue
            started, why = broadcast_run.start(campaign)
            if not started:
                self.stderr.write(f'"{campaign.title}": {why}')
                continue
            self.stdout.write(self.style.SUCCESS(
                f'{timezone.localtime():%d-%m-%Y %H:%M} started "{campaign.title}" '
                f'- {len(people)} to mail.'))
            while True:
                time.sleep(POLL_SECONDS)
                campaign.refresh_from_db()
                if not campaign.is_running:
                    break
            line = (f'Finished "{campaign.title}": {campaign.sent_count} sent, '
                    f'{campaign.failed_count} failed.')
            if campaign.failed_count:
                self.stderr.write(line + ' Run again to retry just those.')
            else:
                self.stdout.write(self.style.SUCCESS(line))
