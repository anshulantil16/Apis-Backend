"""Mail today's birthdays and work anniversaries.

Run from cron once a day. It is safe to run more often and safe to run twice:
the day is part of the campaign key, so a second run reaches exactly the people
the first one did not.

    manage.py send_celebration_wishes --dry-run
    manage.py send_celebration_wishes --preview someone@apisindia.com
    manage.py send_celebration_wishes --date 2027-03-15 --dry-run
    manage.py send_celebration_wishes

**On QA, `--dry-run` or `--preview` and nothing else.** QA shares the directory
and the mail account with the live portal, so a real run there mails the
company's actual employees a second time. Same rule, and the same reason, as
the FSSAI and PO reminder crons: this is scheduled on the portal and nowhere
else.
"""
from datetime import datetime

from django.core.management.base import BaseCommand, CommandError

from accounts import celebration_mail as cm
from accounts import wishes
from accounts.models import PortalUser


# Who the two sample mails are addressed to when nobody real is celebrating.
# A made-up name rather than a real colleague's: a preview is for reading the
# wording, and pulling somebody out of the directory to do it means their name
# turns up in a mail they never asked to be in.
SAMPLE_NAME = 'RAJESH KUMAR SHARMA'
SAMPLE_YEARS = 5


class Command(BaseCommand):
    help = "Mail today's birthdays and work anniversaries."

    def add_arguments(self, parser):
        parser.add_argument(
            '--date', help='Pretend it is this day (YYYY-MM-DD). For checking.')
        parser.add_argument(
            '--dry-run', action='store_true',
            help='Print who would be mailed and send nothing.')
        parser.add_argument(
            '--preview', metavar='ADDRESS',
            help='Send both sample mails to one address and write no log rows.')
        parser.add_argument(
            '--force', action='store_true',
            help="Mail today's celebrants again even if they already have a row.")
        parser.add_argument(
            '--include-placeholder', action='store_true',
            help='Also mail birthdays falling on a placeholder date (1 January). '
                 'Only once somebody has confirmed those dates are real.')

    # ── preview ──────────────────────────────────────────────────────────────

    def _preview(self, address, today):
        """Both greetings to one address, so the wording can be read before it
        goes to anybody. Writes no log rows, so checking the letter can never
        mark a real recipient done."""
        person = PortalUser(employee_code='PREVIEW', name=SAMPLE_NAME, email=address)
        samples = [cm.Celebrant(person, cm.BIRTHDAY),
                   cm.Celebrant(person, cm.ANNIVERSARY, SAMPLE_YEARS)]

        self.stdout.write(f'Sending 2 sample mails to {address} …')
        sent, failed = cm.send_all(
            samples, today, log=False,
            on_each=lambda c, ok, err: self.stdout.write(
                f'  {"sent" if ok else "FAILED"}  {cm.subject(c.person.name, c.occasion, c.years)}'
                + (f'  — {err}' if err else '')))
        self.stdout.write(f'{sent} sent, {failed} failed. Nothing was logged.')
        if failed:
            raise CommandError('At least one sample did not go out.')

    # ── the real run ─────────────────────────────────────────────────────────

    def handle(self, *args, **o):
        today = wishes.today_ist()
        if o['date']:
            try:
                today = datetime.strptime(o['date'], '%Y-%m-%d').date()
            except ValueError:
                raise CommandError(f'--date must be YYYY-MM-DD, not {o["date"]!r}')

        if o['preview']:
            return self._preview(o['preview'].strip(), today)

        stamp = today.strftime('%d-%m-%Y')
        extra = o['include_placeholder']
        people = (cm.celebrants(today, extra) if o['force']
                  else cm.still_to_send(today, extra))
        missing = cm.without_address(today)
        held = [] if extra else cm.placeholder_held_back(today)

        birthdays = [c for c in people if c.is_birthday]
        years = [c for c in people if not c.is_birthday]
        self.stdout.write(
            f'{stamp}: {len(birthdays)} birthday(s), {len(years)} anniversary(s) to mail.')

        # The most important thing this command ever prints. A placeholder date
        # of birth is not a birthday, and mailing it would wish somebody a
        # happy birthday on a day that is not theirs -- every year, from the
        # company's address. Named rather than counted: the fix is a real date
        # in HRMS. See `celebration_mail.PLACEHOLDER_BIRTHDAYS`.
        if held:
            self.stdout.write(self.style.WARNING(
                f'{len(held)} birthday(s) HELD BACK — their date of birth is '
                f'{today:%d %B}, which HRMS uses as a stand-in for "not known". '
                f'No mail was sent to them.'))
            for c in held:
                self.stdout.write(f'  {c.person.employee_code}  {c.person.name}')
            self.stdout.write(
                '  Fix: put a real date of birth in HRMS, or re-run with '
                '--include-placeholder if these are genuinely correct.')

        # Named, not counted: the fix is an address in HRMS and somebody has to
        # know which records to fix. They are still on the dashboard card, so
        # colleagues can wish them on screen.
        if missing:
            self.stdout.write(
                f'{len(missing)} celebrating today with no address in HRMS — '
                f'no mail can reach them:')
            for c in missing:
                what = 'birthday' if c.is_birthday else 'anniversary'
                self.stdout.write(f'  {c.person.employee_code}  {c.person.name}  ({what})')

        if not people:
            self.stdout.write('Nothing to send.')
            return

        for c in people:
            what = 'birthday' if c.is_birthday else f'{c.years}y anniversary'
            self.stdout.write(f'  {c.person.employee_code}  {c.person.name}  ({what})')

        if o['dry_run']:
            self.stdout.write('Dry run — nothing sent.')
            return

        sent, failed = cm.send_all(
            people, today,
            on_each=lambda c, ok, err: None if ok else self.stderr.write(
                f'  FAILED {c.person.employee_code} {c.person.email}: {err}'))
        self.stdout.write(f'{sent} sent, {failed} failed.')
