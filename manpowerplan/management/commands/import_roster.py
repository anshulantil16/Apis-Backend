"""Load the named people from the signed Manpower Budget workbook.

    manage.py import_roster "Manpower Budget 2026-27.xlsx" --dry-run
    manage.py import_roster roster.csv

Columns wanted, matched on the header text case-insensitively; order does not
matter and extra columns are ignored:

    code         employee code, e.g. RK00119 or C002548   (may be blank)
    name         as the sheet spells it
    department   must match a department in the master, by the same key()
                 rule the headcount uses, so "Filling & Packaging" is fine
    sub dept     the sub-department column; blank allowed
    designation  optional
    roll         on / off, or "on roll" / "off roll" / "contract" / "contractual"

**Nothing is guessed.** A row whose department matches nothing in the master
is reported and not loaded — filing it under the nearest name is how forty
people end up counted against a department they do not work in, which is the
one failure this whole tool exists to make visible. Same for a row with
neither a code nor a name: there is no person there to record.

**It does not delete.** Re-running replaces a row with the same code and
leaves everything else alone, so the sheet can be loaded department by
department as the pages are typed up. `--replace` clears the whole FY's sheet
rows first, for the case where the workbook itself was wrong.

Directory rows are never touched: those belong to `people.sync_from_directory`
and are regenerated from HRMS.
"""
import csv
import os

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from manpowerplan.models import FY, Department, RosterEntry, key

WANTED = {
    'code': ('code', 'employee code', 'emp code', 'empcode', 'employee no',
             'employee number'),
    'name': ('name', 'employee name', 'emp name'),
    'department': ('department', 'dept', 'deptt'),
    'sub_dept': ('sub dept', 'subdept', 'sub department', 'sub-dept',
                 'sub-department'),
    'designation': ('designation', 'role', 'position'),
    'roll': ('roll', 'on roll', 'type', 'category'),
}

OFF_WORDS = ('off', 'contract', 'contractual', 'off roll', 'off-roll')


def _norm(text):
    return ' '.join(str(text or '').strip().lower().replace('_', ' ').split())


def _map_headers(header):
    """Header cells to our field names. Unknown columns are simply absent."""
    out = {}
    for i, cell in enumerate(header):
        n = _norm(cell)
        for field, names in WANTED.items():
            if n in names and field not in out:
                out[field] = i
    return out


def _rows_from_csv(path):
    with open(path, newline='', encoding='utf-8-sig') as fh:
        for row in csv.reader(fh):
            yield row


def _rows_from_xlsx(path):
    try:
        from openpyxl import load_workbook
    except ImportError as e:                      # pragma: no cover
        raise CommandError('openpyxl is needed to read an .xlsx file.') from e
    book = load_workbook(path, data_only=True, read_only=True)
    for sheet in book.worksheets:
        for row in sheet.iter_rows(values_only=True):
            yield list(row)


class Command(BaseCommand):
    help = 'Load the named roster from the signed Manpower Budget workbook.'

    def add_arguments(self, parser):
        parser.add_argument('path')
        parser.add_argument('--fy', default=FY)
        parser.add_argument('--dry-run', action='store_true',
                            help='Say what would happen and write nothing.')
        parser.add_argument('--replace', action='store_true',
                            help='Clear this FY\'s sheet rows first.')

    def handle(self, *args, **opts):
        path = opts['path']
        if not os.path.exists(path):
            raise CommandError(f'No such file: {path}')

        rows = (_rows_from_xlsx(path) if path.lower().endswith(('.xlsx', '.xlsm'))
                else _rows_from_csv(path))

        index = {}
        for d in Department.objects.filter(active=True):
            for k in d.match_keys():
                index.setdefault(k, d)

        columns, loaded, skipped = None, [], []
        unknown_departments = {}

        for raw in rows:
            cells = [('' if c is None else str(c).strip()) for c in raw]
            if not any(cells):
                continue
            if columns is None:
                found = _map_headers(cells)
                # A header is a header only if it names the two columns
                # without which there is no row: who, and where.
                if 'name' in found and 'department' in found:
                    columns = found
                continue

            def get(field):
                i = columns.get(field)
                return cells[i].strip() if i is not None and i < len(cells) else ''

            code, name = get('code'), get('name')
            if not code and not name:
                continue
            dept_text = get('department')
            dept = index.get(key(dept_text))
            if not dept:
                unknown_departments[dept_text] = unknown_departments.get(dept_text, 0) + 1
                skipped.append((code or name, f'department "{dept_text}" matches nothing'))
                continue

            roll_text = _norm(get('roll'))
            roll = (RosterEntry.OFF_ROLL if any(w in roll_text for w in OFF_WORDS)
                    else RosterEntry.ON_ROLL)
            loaded.append({
                'code': code, 'name': name, 'department': dept,
                'sub_dept': get('sub_dept'), 'designation': get('designation'),
                'roll': roll,
            })

        if columns is None:
            raise CommandError(
                'No header row found. The sheet needs a row naming at least '
                'a "Name" and a "Department" column.')

        self.stdout.write(f'{len(loaded)} rows readable, {len(skipped)} skipped.')
        for text, n in sorted(unknown_departments.items(), key=lambda kv: -kv[1]):
            self.stdout.write(self.style.WARNING(
                f'  no such department: "{text}" ({n} rows)'))
        for who, why in skipped[:20]:
            self.stdout.write(f'  skipped {who}: {why}')
        if len(skipped) > 20:
            self.stdout.write(f'  … and {len(skipped) - 20} more')

        if opts['dry_run']:
            self.stdout.write(self.style.SUCCESS('Dry run — nothing written.'))
            return

        fy = opts['fy']
        with transaction.atomic():
            if opts['replace']:
                gone, _ = RosterEntry.objects.filter(
                    fy=fy, source=RosterEntry.SHEET).delete()
                self.stdout.write(f'Cleared {gone} existing sheet rows.')

            made = changed = 0
            for r in loaded:
                values = {
                    'department': r['department'], 'sub_dept': r['sub_dept'],
                    'name': r['name'], 'designation': r['designation'],
                    'roll': r['roll'], 'source': RosterEntry.SHEET,
                    # The workbook is a transcription of a scan. The name is
                    # confirmed at read time where the code is in the
                    # directory, and otherwise it is not confirmed at all.
                    'name_confirmed': False,
                    'code': r['code'] or None,
                }
                if r['code']:
                    _, new = RosterEntry.objects.update_or_create(
                        fy=fy, code=r['code'], defaults=values)
                else:
                    # No code, so nothing to match on: a second run would
                    # duplicate. Matched on name within the sub-department
                    # instead, which is the best this row allows. The code is
                    # NULL rather than blank -- every NULL is distinct to the
                    # unique index, which is what lets the three code-less
                    # Pooja on the Filling list coexist.
                    _, new = RosterEntry.objects.update_or_create(
                        fy=fy, code=None, name=r['name'],
                        department=r['department'], sub_dept=r['sub_dept'],
                        defaults=values)
                made += 1 if new else 0
                changed += 0 if new else 1

        self.stdout.write(self.style.SUCCESS(
            f'{made} added, {changed} updated, {len(skipped)} skipped.'))
        if unknown_departments:
            self.stdout.write(
                'Fix the department spellings in the sheet, or add them as '
                'aliases under Setup, then run this again.')
