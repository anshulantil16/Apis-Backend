"""The named roster: the signed sheet, the directory, and what joins them.

The questions worth pinning are the ones where being wrong is invisible: a
directory sync quietly overwriting a signed row, a partial punch feed
reading as four hundred absentees, and the conditional unique constraint
that lets two code-less people share a name.
"""
from io import StringIO
from unittest import mock

from django.core.management.base import CommandError

from django.db import IntegrityError, transaction
from django.test import TestCase

from accounts.models import AppKey, PortalUser

from . import people
from .models import FY, Department, RosterEntry
from .tests import client_for, person


class RosterSourcesTests(TestCase):
    def setUp(self):
        # The twenty departments are seeded in migration 0002, so they are
        # already here -- looked up, never created.
        self.dept = Department.objects.get(code='FLPCK')
        self.other = Department.objects.get(code='QUA')

    def test_a_directory_sync_never_touches_a_sheet_row(self):
        """The sheet is a document somebody signed. A sync regenerates its own
        rows and leaves that one exactly as the workbook had it."""
        RosterEntry.objects.create(
            fy=FY, department=self.dept, sub_dept='Line 2', code='RK00119',
            name='As the sheet spells it', roll=RosterEntry.OFF_ROLL,
            source=RosterEntry.SHEET)
        PortalUser.objects.create(employee_code='RK00119', name='As HRMS spells it',
                                  department='QC', is_active=True)

        people.sync_from_directory(fy=FY)

        row = RosterEntry.objects.get(code='RK00119')
        self.assertEqual(row.source, RosterEntry.SHEET)
        self.assertEqual(row.sub_dept, 'Line 2')
        self.assertEqual(row.department_id, self.dept.id)
        self.assertEqual(row.roll, RosterEntry.OFF_ROLL)

    def test_a_hand_entered_row_is_protected_as_well(self):
        RosterEntry.objects.create(fy=FY, department=self.dept, code='RK00200',
                                   name='Added by hand', source=RosterEntry.MANUAL)
        PortalUser.objects.create(employee_code='RK00200', name='HRMS',
                                  department='QC', is_active=True)
        people.sync_from_directory(fy=FY)
        self.assertEqual(RosterEntry.objects.get(code='RK00200').source,
                         RosterEntry.MANUAL)

    def test_a_sync_clears_only_its_own_stale_rows(self):
        RosterEntry.objects.create(fy=FY, department=self.dept, code='RK00001',
                                   name='Gone from HRMS', source=RosterEntry.DIRECTORY)
        RosterEntry.objects.create(fy=FY, department=self.dept, code='C000041',
                                   name='Contract worker', source=RosterEntry.SHEET)
        out = people.sync_from_directory(fy=FY)
        self.assertEqual(out['removed'], 1)
        self.assertEqual([r.code for r in RosterEntry.objects.all()], ['C000041'])

    def test_a_department_the_directory_spells_differently_is_reported(self):
        """Never filed under the nearest name -- the whole point of the
        unmatched list elsewhere in this app."""
        PortalUser.objects.create(employee_code='RK00300', name='Somebody',
                                  department='Packing Hall', is_active=True)
        out = people.sync_from_directory(fy=FY)
        self.assertEqual(out['unmatched'], [('Packing Hall', 1)])
        self.assertFalse(RosterEntry.objects.exists())

    def test_the_connector_does_not_decide_a_match(self):
        PortalUser.objects.create(employee_code='RK00301', name='Somebody',
                                  department='Filling and Packaging', is_active=True)
        people.sync_from_directory(fy=FY)
        self.assertEqual(RosterEntry.objects.get(code='RK00301').department_id,
                         self.dept.id)

    def test_two_code_less_people_may_share_a_name(self):
        """The Filling list carries three Pooja and two Rekha with no codes.
        They carry NULL, and every NULL is distinct to a unique index."""
        for sub in ('Line 1', 'Line 2'):
            RosterEntry.objects.create(fy=FY, department=self.dept, sub_dept=sub,
                                       code=None, name='Pooja', source=RosterEntry.SHEET)
        self.assertEqual(RosterEntry.objects.filter(name='Pooja').count(), 2)

    def test_the_unique_index_is_one_MySQL_will_actually_build(self):
        """0005 shipped it as `condition=~Q(code='')` and MySQL answered
        `W036, a constraint won't be created` -- so it guarded SQLite here and
        nothing on either server. A conditional constraint on this model is
        therefore a bug whatever it says, and that is what this pins: the
        thing a local test run cannot otherwise notice."""
        for c in RosterEntry._meta.constraints:
            self.assertIsNone(getattr(c, 'condition', None),
                              f'{c.name} is conditional, which MySQL silently ignores')

    def test_a_code_is_still_only_allowed_once_in_a_year(self):
        RosterEntry.objects.create(fy=FY, department=self.dept, code='RK00400',
                                   name='One', source=RosterEntry.SHEET)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                RosterEntry.objects.create(fy=FY, department=self.other, code='RK00400',
                                           name='Two', source=RosterEntry.SHEET)


class RosterSummaryTests(TestCase):
    def setUp(self):
        self.dept = Department.objects.get(code='FLPCK')
        RosterEntry.objects.create(fy=FY, department=self.dept, sub_dept='Line 1',
                                   code='RK00119', name='On roll', source=RosterEntry.SHEET)
        RosterEntry.objects.create(fy=FY, department=self.dept, sub_dept='Line 1',
                                   code='C000041', name='Contract', roll=RosterEntry.OFF_ROLL,
                                   source=RosterEntry.SHEET)

    def _board(self, rows, partial):
        return {'people': rows, 'partial': partial, 'date': None}

    def test_present_is_blank_not_nought_when_the_feed_is_partial(self):
        """Four hundred people reading as absent is a worse lie than a blank."""
        with mock.patch.object(people, 'board',
                               return_value=self._board([], True)):
            out = people.summarise(fy=FY)
        self.assertTrue(out['punchFeedPartial'])
        self.assertIsNone(out['totals']['present'])
        self.assertIsNone(out['departments'][0]['present'])
        self.assertIsNone(out['departments'][0]['subDepartments'][0]['present'])
        for p in out['departments'][0]['subDepartments'][0]['people']:
            self.assertIsNone(p['present'])

    def test_a_punch_is_counted_where_the_feed_is_whole(self):
        rows = [{'code': 'RK00119', 'inTime': '09:12'},
                {'code': 'C000041', 'inTime': ''}]
        with mock.patch.object(people, 'board',
                               return_value=self._board(rows, False)):
            out = people.summarise(fy=FY)
        self.assertFalse(out['punchFeedPartial'])
        self.assertEqual(out['totals']['present'], 1)
        self.assertEqual(out['totals']['named'], 2)
        self.assertEqual(out['totals']['onRoll'], 1)
        self.assertEqual(out['totals']['contract'], 1)

    def test_the_directory_spelling_of_a_name_wins(self):
        """The sheet is a transcription of a scan; the directory is maintained."""
        PortalUser.objects.create(employee_code='RK00119', name='Proper Spelling',
                                  department='Filling and Packaging', is_active=True)
        with mock.patch.object(people, 'board', return_value=self._board([], True)):
            out = people.summarise(fy=FY)
        names = {p['code']: p['name']
                 for p in out['departments'][0]['subDepartments'][0]['people']}
        self.assertEqual(names['RK00119'], 'Proper Spelling')
        self.assertEqual(names['C000041'], 'Contract')
        self.assertEqual(out['totals']['matchedDirectory'], 1)

    def test_a_scope_narrows_the_rows_and_the_totals_together(self):
        quality = Department.objects.get(code='QUA')
        RosterEntry.objects.create(fy=FY, department=quality, code='RK00500',
                                   name='Elsewhere', source=RosterEntry.SHEET)
        with mock.patch.object(people, 'board', return_value=self._board([], True)):
            out = people.summarise(fy=FY, department_ids=[quality.id])
        self.assertEqual(out['totals']['named'], 1)
        self.assertEqual([d['code'] for d in out['departments']], ['QUA'])

    def test_it_says_when_the_signed_sheet_has_not_been_loaded(self):
        RosterEntry.objects.all().update(source=RosterEntry.DIRECTORY)
        with mock.patch.object(people, 'board', return_value=self._board([], True)):
            out = people.summarise(fy=FY)
        self.assertFalse(out['sheetLoaded'])


class RosterConflictTests(TestCase):
    def test_a_disagreement_is_reported_and_never_resolved(self):
        dept = Department.objects.get(code='FLPCK')
        RosterEntry.objects.create(fy=FY, department=dept, code='RK00119',
                                   name='Sheet name', source=RosterEntry.SHEET)
        PortalUser.objects.create(employee_code='RK00119', name='Directory name',
                                  department='QC', is_active=True)
        out = people.conflicts(fy=FY)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]['sheetDepartment'], 'Filling and Packaging')
        self.assertEqual(out[0]['directoryDepartment'], 'QC')
        # Nothing was moved.
        self.assertEqual(RosterEntry.objects.get(code='RK00119').department_id, dept.id)


class RosterEndpointTests(TestCase):
    def setUp(self):
        self.dept = Department.objects.get(code='FLPCK')
        RosterEntry.objects.create(fy=FY, department=self.dept, code='RK00119',
                                   name='Somebody', source=RosterEntry.SHEET)

    def _get(self, who):
        with mock.patch.object(people, 'board',
                               return_value={'people': [], 'partial': True, 'date': None}):
            return client_for(who).get('/api/manpowerplan/roster/')

    def test_a_viewer_cannot_read_a_named_list(self):
        """The default for somebody who was granted the tool and nothing else."""
        res = self._get(person('RK00001', 'Viewer', department='Filling and Packaging'))
        self.assertEqual(res.status_code, 403)

    def test_a_supervisor_reads_their_own_department(self):
        who = person('RK00002', 'Supervisor', department='Filling and Packaging',
                     level='supervisor', scope='own')
        res = self._get(who)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()['totals']['named'], 1)

    def test_the_conflict_list_is_for_an_administrator_only(self):
        sup = person('RK00003', 'Supervisor', department='Filling and Packaging',
                     level='supervisor', scope='own')
        self.assertNotIn('conflicts', self._get(sup).json())
        admin = person('RK00004', 'Admin', department='Filling and Packaging',
                       level='admin')
        self.assertIn('conflicts', self._get(admin).json())

    def test_without_the_grant_there_is_nothing(self):
        res = self._get(person('RK00005', 'Ungranted', grant=False))
        self.assertEqual(res.status_code, 403)


class ImportRosterTests(TestCase):
    """The workbook loader. The rule worth pinning is what it refuses."""

    def _run(self, text, **opts):
        import tempfile, os
        from django.core.management import call_command
        fh = tempfile.NamedTemporaryFile('w', suffix='.csv', delete=False,
                                         encoding='utf-8', newline='')
        fh.write(text)
        fh.close()
        out = StringIO()
        try:
            call_command('import_roster', fh.name, stdout=out, **opts)
        finally:
            os.unlink(fh.name)
        return out.getvalue()

    HEADER = 'Emp Code,Name,Department,Sub Dept,Designation,Roll\n'

    def test_it_loads_a_row_and_reads_off_roll(self):
        self._run(self.HEADER + 'C000041,Contract Person,Filling,Line 1,Helper,Contractual\n')
        row = RosterEntry.objects.get(code='C000041')
        self.assertEqual(row.roll, RosterEntry.OFF_ROLL)
        self.assertEqual(row.source, RosterEntry.SHEET)
        self.assertEqual(row.sub_dept, 'Line 1')
        self.assertEqual(row.department.code, 'FLPCK')

    def test_an_unknown_department_is_reported_and_not_guessed(self):
        """Filing forty people under the nearest name is the one failure this
        whole tool exists to make visible."""
        out = self._run(self.HEADER + 'C000042,Somebody,Packing Hall,,Helper,Off\n')
        self.assertIn('no such department', out)
        self.assertFalse(RosterEntry.objects.exists())

    def test_running_it_twice_does_not_duplicate(self):
        text = self.HEADER + 'RK00119,Somebody,Filling,Line 1,Operator,On\n'
        self._run(text)
        self._run(text)
        self.assertEqual(RosterEntry.objects.filter(code='RK00119').count(), 1)

    def test_a_code_less_row_is_matched_on_name_within_its_sub_department(self):
        text = self.HEADER + ',Pooja,Filling,Line 1,Helper,Off\n,Pooja,Filling,Line 2,Helper,Off\n'
        self._run(text)
        self._run(text)
        self.assertEqual(RosterEntry.objects.filter(name='Pooja').count(), 2)

    def test_a_dry_run_writes_nothing(self):
        out = self._run(self.HEADER + 'RK00119,Somebody,Filling,Line 1,Operator,On\n',
                        dry_run=True)
        self.assertIn('Dry run', out)
        self.assertFalse(RosterEntry.objects.exists())

    def test_a_file_with_no_header_is_refused_rather_than_half_read(self):
        with self.assertRaises(CommandError):
            self._run('RK00119,Somebody,Filling\n')
