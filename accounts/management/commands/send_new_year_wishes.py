"""The New Year greeting to every employee, one personally addressed mail each.

    ./venv/bin/python manage.py send_new_year_wishes --video /path/to/message.mp4

Run it from cron for a send at a fixed moment, or by hand. Either way it is
safe to run again: a person who already has a successful send for this
campaign is skipped, so an interrupted run resumes instead of double-mailing
the company.

Always look at it first:

    manage.py send_new_year_wishes --video <file> --dry-run
    manage.py send_new_year_wishes --video <file> --only you@apisindia.com

`--dry-run` says who it would reach and sends nothing. `--only` sends the real
mail to the addresses you name and writes no log rows, which is how the letter
is proof-read before 700 people read it.
"""
from django.core.management.base import BaseCommand, CommandError
from django.db.models import Q

from accounts import broadcast


class Command(BaseCommand):
    help = 'Mail every employee the New Year greeting, one personally addressed each.'

    def add_arguments(self, parser):
        parser.add_argument('--video', default='',
                            help='Path to the video file to attach to every mail.')
        parser.add_argument('--video-url', default='',
                            help='A link to the video, put in the body beside '
                                 '(or instead of) the attachment.')
        parser.add_argument('--campaign', default=broadcast.CAMPAIGN,
                            help=f'Campaign key. Default {broadcast.CAMPAIGN}. '
                                 'Change it to send a different greeting to the same people.')
        parser.add_argument('--dry-run', action='store_true',
                            help='Say who it would reach; send nothing.')
        parser.add_argument('--only', default='',
                            help='Comma-separated addresses: send the real mail to these '
                                 'and nobody else, and write no log rows.')
        parser.add_argument('--limit', type=int, default=0,
                            help='Stop after this many mails (a cautious first run).')
        parser.add_argument('--sleep', type=float, default=broadcast.DEFAULT_SLEEP,
                            help=f'Seconds between mails. Default {broadcast.DEFAULT_SLEEP}.')

    def handle(self, *args, video='', video_url='', campaign='', dry_run=False,
               only='', limit=0, sleep=broadcast.DEFAULT_SLEEP, **opts):
        attachment = None
        if video:
            try:
                attachment = broadcast.read_attachment(video)
            except ValueError as e:
                raise CommandError(str(e))
            mb = len(attachment[1]) / 1048576
            self.stdout.write(f'Attaching {attachment[0]} ({mb:.1f} MB) to every mail.')
        elif not video_url:
            self.stdout.write(self.style.WARNING(
                'No --video and no --video-url: the mail will go out with no video.'))

        # --only is the proof-read path. It deliberately does not consult the
        # log and does not write to it, so trying the letter on yourself three
        # times neither skips you nor marks you as done for the real run.
        if only:
            addresses = [a.strip() for a in only.split(',') if a.strip()]
            people = list(broadcast.recipients().filter(email__in=addresses))
            missing = set(a.lower() for a in addresses) - {p.email.lower() for p in people}
            if missing:
                raise CommandError('Not an active employee with that address: '
                                   + ', '.join(sorted(missing)))
            if dry_run:
                self.stdout.write(f'Would mail {len(people)} named address(es).')
                return
            conn = broadcast._connection()
            for person in people:
                ok, error = broadcast.send_one(person, conn, attachment, video_url,
                                               campaign='test-send')
                self._say(person, ok, error)
            conn.close()
            from accounts.models import BroadcastMailLog
            BroadcastMailLog.objects.filter(campaign='test-send').delete()
            return

        done = broadcast.already_sent(campaign)
        everyone = list(broadcast.recipients())
        pending = [p for p in everyone if (p.email or '').lower() not in done]
        if limit:
            pending = pending[:limit]

        from accounts.models import PortalUser
        no_address = (PortalUser.objects.filter(is_active=True)
                      .filter(Q(email__isnull=True) | Q(email='')).count())

        self.stdout.write(
            f'{len(everyone)} active employees have an address; {len(done)} already '
            f'mailed for "{campaign}"; {len(pending)} to go.')
        if no_address:
            self.stdout.write(self.style.WARNING(
                f'{no_address} active employees have no address in HRMS and cannot be '
                f'mailed at all. They need an address in HRMS, not a change here.'))
        if not pending:
            self.stdout.write(self.style.SUCCESS('Nobody left to mail.'))
            return
        if dry_run:
            for p in pending[:5]:
                self.stdout.write(f'  would mail {p.employee_code} '
                                  f'"Dear {broadcast.salutation(p.name)}"')
            if len(pending) > 5:
                self.stdout.write(f'  ... and {len(pending) - 5} more')
            self.stdout.write('Dry run - nothing sent.')
            return

        sent, failed = broadcast.send_all(pending, attachment, video_url, campaign,
                                          sleep=sleep, on_each=self._say)
        line = f'{sent} sent, {failed} failed.'
        if failed:
            self.stdout.write(self.style.WARNING(
                line + ' Run the command again to retry only the ones that failed.'))
        else:
            self.stdout.write(self.style.SUCCESS(line))

    def _say(self, person, ok, error):
        if ok:
            self.stdout.write(f'  sent {person.employee_code} {person.name}')
        else:
            self.stderr.write(f'  FAILED {person.employee_code} {person.name}: {error}')
