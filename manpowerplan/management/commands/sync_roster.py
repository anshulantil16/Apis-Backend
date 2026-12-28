"""Fill the roster from the intranet directory.

    manage.py sync_roster

Writes one `RosterEntry` per active `PortalUser` whose department matches a
department in the master, marked `source=directory`. **Sheet rows are never
touched** -- they are the only record of the contract workers and they carry
somebody's signature; a disagreement between the two is reported by
`people.conflicts()` and resolved by a person, not by this command.

The honest caveat, and the reason the screen prints it: the directory is the
on-roll population. Roughly four hundred contract workers in the signed
budget have no intranet account, so a roster built from this command alone is
not the plant -- it is the part of the plant the portal knows about.
"""
from django.core.management.base import BaseCommand

from manpowerplan import people
from manpowerplan.models import FY


class Command(BaseCommand):
    help = 'Fill the Manpower Planning roster from the intranet directory.'

    def add_arguments(self, parser):
        parser.add_argument('--fy', default=FY)

    def handle(self, *args, **opts):
        r = people.sync_from_directory(fy=opts['fy'])
        for k in sorted(r):
            self.stdout.write(f'{k}: {r[k]}')
        self.stdout.write(self.style.SUCCESS('Done.'))
