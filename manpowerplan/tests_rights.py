"""Who may do what, and over whom.

The budget and the ladder are tested in `tests.py`. This file tests the layer
added on top of them: a person's rights inside the tool, the scope that
narrows every read to their own departments, and the two screens that only
exist because of it -- the workforce board and the analytics.

Most of these are tests of a *refusal*. That is deliberate: a permission
layer is only ever wrong in one direction that matters, and a test suite
full of "the manager can see it" proves nothing about the supervisor who
should not.
"""
from datetime import timedelta
from unittest import mock

from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone

from accounts.models import AppKey

from . import rights as R
from . import workforce
from .models import Access, BudgetLine, Department, DeptRole, Requisition
from .tests import client_for, person


class TheClosedDefault(TestCase):
    """Somebody with the tool and no access row.

    This is not a corner case -- it is what every single person looks like on
    the day the tool is granted, and what anybody looks like whose row was
    forgotten. It has to be safe without anybody having done anything.
    """

    def setUp(self):
        self.me = person('E1', 'Nobody in particular', department='Production')
        self.c = client_for(self.me)

    def test_no_row_means_viewer(self):
        got = R.rights_for(self.me)
        self.assertEqual(got.level, Access.VIEWER)
        self.assertEqual(got.source, 'default')
        self.assertEqual(got.granted, {R.VIEW_PLAN})

    def test_a_viewer_sees_only_their_own_department(self):
        prd = Department.objects.get(code='PRD')
        got = R.rights_for(self.me)
        self.assertEqual(got.departments, {prd.pk})
        self.assertFalse(got.plant_wide())

    def test_a_department_hrms_spells_differently_leaves_them_with_nothing(self):
        """Not with the whole plant, and not with the first department in the
        list. No match is no department."""
        stranger = person('E2', 'Odd department', department='Backfilling Unit 3')
        self.assertEqual(R.rights_for(stranger).departments, set())

    def test_a_viewer_cannot_raise_a_request(self):
        r = self.c.post('/api/manpowerplan/requisitions/',
                        {'departmentId': Department.objects.get(code='PRD').pk, 'count': 1,
                         'fromDate': timezone.localdate().isoformat(),
                         'toDate': timezone.localdate().isoformat(),
                         'justification': 'We are short on the line today.'},
                        content_type='application/json')
        self.assertEqual(r.status_code, 403)
        self.assertIn('Raise a request', r.json()['error'])

    def test_a_viewer_cannot_open_the_workforce_board(self):
        self.assertEqual(self.c.get('/api/manpowerplan/workforce/').status_code, 403)

    def test_a_viewer_cannot_open_the_analytics(self):
        self.assertEqual(self.c.get('/api/manpowerplan/analytics/').status_code, 403)

    def test_a_viewer_cannot_export(self):
        self.assertEqual(self.c.get('/api/manpowerplan/export/').status_code, 403)

    def test_a_viewer_can_read_the_plan_for_their_own_department(self):
        with mock.patch.object(workforce, '_fetch', return_value=[]):
            out = self.c.get('/api/manpowerplan/overview/').json()
        self.assertEqual([r['code'] for r in out['departments']], ['PRD'])
        self.assertFalse(out['scopeIsPlant'])

    def test_the_refusal_says_which_right_is_missing_and_who_grants_it(self):
        """'Forbidden' sends somebody to IT with nothing to ask for."""
        text = R.deny(R.VIEW_ATTENDANCE)
        self.assertIn('punch in and punch out', text)
        self.assertIn('administrator', text)


class TheScopeNarrowsTheData(TestCase):
    def setUp(self):
        cache.clear()
        self.prd = Department.objects.get(code='PRD')
        self.qua = Department.objects.get(code='QUA')

    def test_listed_scope_sees_exactly_the_departments_named(self):
        who = person('E1', 'Two departments', level=Access.MANAGER,
                     scope=Access.LISTED, departments=[self.prd, self.qua])
        self.assertEqual(R.rights_for(who).departments, {self.prd.pk, self.qua.pk})

    def test_the_overview_returns_only_those_departments(self):
        who = person('E1', 'Quality only', level=Access.MANAGER,
                     scope=Access.LISTED, departments=[self.qua])
        with mock.patch.object(workforce, '_fetch', return_value=[]):
            out = client_for(who).get('/api/manpowerplan/overview/').json()
        self.assertEqual([r['code'] for r in out['departments']], ['QUA'])
        # And the totals are of what they can see, not of the plant.
        self.assertLess(out['totals']['sanctioned'], 367)

    def test_a_scoped_person_is_not_told_about_other_departments_spellings(self):
        """The unmatched list is every other department's HRMS typo. It is the
        plant view's problem to fix and not a scoped person's business."""
        who = person('E1', 'Quality only', level=Access.MANAGER,
                     scope=Access.LISTED, departments=[self.qua])
        out = client_for(who).get('/api/manpowerplan/overview/').json()
        self.assertEqual(out['headcount']['unmatched'], [])

    def test_a_scoped_person_cannot_raise_for_a_department_outside_it(self):
        who = person('E1', 'Quality only', level=Access.SUPERVISOR,
                     scope=Access.LISTED, departments=[self.qua])
        for role in (DeptRole.RM, DeptRole.HOD):
            DeptRole.objects.create(role=role, department=self.prd,
                                    user=person(f'P{role}', role))
        DeptRole.objects.create(role=DeptRole.PLANT_HEAD, user=person('PH', 'PH'))
        DeptRole.objects.create(role=DeptRole.HR, user=person('HRX', 'HR'))
        r = client_for(who).post('/api/manpowerplan/requisitions/',
                                 {'departmentId': self.prd.pk, 'count': 2,
                                  'fromDate': timezone.localdate().isoformat(),
                                  'toDate': timezone.localdate().isoformat(),
                                  'justification': 'Borrowing from another department.'},
                                 content_type='application/json')
        self.assertEqual(r.status_code, 403)
        self.assertIn('your scope', r.json()['error'])

    def test_a_request_they_raised_stays_visible_after_they_move_department(self):
        who = person('E1', 'Moved on', level=Access.SUPERVISOR,
                     scope=Access.LISTED, departments=[self.qua])
        Requisition.objects.create(number='MPR-2627-9001', department=self.prd, count=1,
                                   from_date=timezone.localdate(), to_date=timezone.localdate(),
                                   justification='x', raised_by=who, raised_by_name=who.name)
        out = client_for(who).get('/api/manpowerplan/requisitions/').json()
        self.assertEqual([r['number'] for r in out['requisitions']], ['MPR-2627-9001'])


class BeingOnTheLadderIsAFloor(TestCase):
    def test_an_approver_with_no_row_can_still_read_and_raise(self):
        """A request is about to land on their desk. An approver who cannot
        open the plan cannot judge it."""
        dept = Department.objects.get(code='PRD')
        hod = person('E1', 'Production HOD')
        DeptRole.objects.create(role=DeptRole.HOD, department=dept, user=hod)
        got = R.rights_for(hod)
        self.assertTrue(got.may(R.RAISE))
        self.assertTrue(got.may(R.VIEW_PEOPLE))
        self.assertEqual(got.departments, {dept.pk})

    def test_it_adds_and_never_takes_away(self):
        """Somebody who is both an HR-level user and an RM keeps the wider set."""
        dept = Department.objects.get(code='PRD')
        who = person('E1', 'HR who is also an RM', level=Access.HR_LEVEL)
        DeptRole.objects.create(role=DeptRole.RM, department=dept, user=who)
        self.assertTrue(R.rights_for(who).may(R.MANAGE_BUDGET))

    def test_a_plant_wide_rung_sees_every_department(self):
        """A Plant Head is sent requests from departments that were never in
        anybody's idea of their scope."""
        who = person('E1', 'Plant Head', level=Access.VIEWER, scope=Access.OWN)
        DeptRole.objects.create(role=DeptRole.PLANT_HEAD, user=who)
        self.assertTrue(R.rights_for(who).plant_wide())

    def test_a_departmental_rung_does_not(self):
        who = person('E1', 'One HOD', level=Access.VIEWER, scope=Access.OWN)
        DeptRole.objects.create(role=DeptRole.HOD, department=Department.objects.get(code='QUA'),
                                user=who)
        self.assertFalse(R.rights_for(who).plant_wide())


class OverridesCannotMintAnAdministrator(TestCase):
    """The two MANAGE_* rights change what other people can see. Everything
    else about the override dict is a convenience; this part is not."""

    def test_an_override_cannot_grant_manage_access(self):
        who = person('E1', 'Ambitious', level=Access.MANAGER)
        Access.objects.filter(user=who).update(
            overrides={R.MANAGE_ACCESS: True, R.MANAGE_LADDER: True})
        got = R.rights_for(who)
        self.assertFalse(got.may(R.MANAGE_ACCESS))
        self.assertFalse(got.may(R.MANAGE_LADDER))

    def test_an_override_can_grant_an_ordinary_right(self):
        who = person('E1', 'One exception', level=Access.VIEWER)
        Access.objects.filter(user=who).update(overrides={R.VIEW_ATTENDANCE: True})
        self.assertTrue(R.rights_for(who).may(R.VIEW_ATTENDANCE))

    def test_an_override_can_take_a_right_away(self):
        who = person('E1', 'Manager minus', level=Access.MANAGER)
        Access.objects.filter(user=who).update(overrides={R.VIEW_ATTENDANCE: False})
        self.assertFalse(R.rights_for(who).may(R.VIEW_ATTENDANCE))

    def test_a_right_that_no_longer_exists_is_ignored_not_fatal(self):
        who = person('E1', 'Stale row', level=Access.MANAGER)
        Access.objects.filter(user=who).update(overrides={'view_payroll': True})
        self.assertTrue(R.rights_for(who).may(R.VIEW_PLAN))

    def test_a_super_admin_has_everything(self):
        boss = person('E1', 'Admin', superadmin=True)
        got = R.rights_for(boss)
        self.assertEqual(got.granted, set(R.ALL_RIGHTS))
        self.assertTrue(got.plant_wide())


class SettingSomebodysRights(TestCase):
    def setUp(self):
        self.boss = person('E1', 'Admin', superadmin=True)
        self.c = client_for(self.boss)
        self.who = person('E2', 'New supervisor', grant=False)

    def post(self, **over):
        body = {'userId': self.who.pk, 'level': Access.SUPERVISOR, 'scope': Access.OWN}
        body.update(over)
        return self.c.post('/api/manpowerplan/access/', body, content_type='application/json')

    def test_it_grants_the_tool_at_the_same_time(self):
        """Rights without the tool itself is a row nobody can use."""
        self.assertEqual(self.post().status_code, 201)
        self.who.refresh_from_db()
        self.assertTrue(self.who.can_open(AppKey.MANPOWER_PLAN))

    def test_a_second_post_updates_rather_than_duplicating(self):
        self.post()
        self.post(level=Access.MANAGER)
        self.assertEqual(Access.objects.filter(user=self.who).count(), 1)
        self.assertEqual(Access.objects.get(user=self.who).level, Access.MANAGER)

    def test_listed_departments_are_stored_and_cleared_again(self):
        qua = Department.objects.get(code='QUA')
        self.post(scope=Access.LISTED, departmentIds=[qua.pk])
        self.assertEqual([d.code for d in Access.objects.get(user=self.who).departments.all()],
                         ['QUA'])
        self.post(scope=Access.PLANT)
        self.assertEqual(Access.objects.get(user=self.who).departments.count(), 0)

    def test_an_ordinary_person_cannot_set_anybodys_rights(self):
        ordinary = person('E3', 'Ordinary', level=Access.MANAGER)
        r = client_for(ordinary).post('/api/manpowerplan/access/',
                                      {'userId': ordinary.pk, 'level': Access.ADMIN,
                                       'scope': Access.PLANT},
                                      content_type='application/json')
        self.assertEqual(r.status_code, 403)

    def test_an_ordinary_person_is_not_shown_the_list_of_everybodys_rights(self):
        ordinary = person('E3', 'Ordinary', level=Access.MANAGER)
        out = client_for(ordinary).get('/api/manpowerplan/access/').json()
        self.assertFalse(out['canManage'])
        self.assertEqual(out['rows'], [])
        # They are still told what they themselves may do.
        self.assertEqual(out['me']['level'], Access.MANAGER)

    def test_a_delegated_administrator_cannot_demote_themselves(self):
        """The screen they are standing on would lock behind them."""
        deputy = person('E3', 'Deputy', level=Access.ADMIN)
        r = client_for(deputy).post('/api/manpowerplan/access/',
                                    {'userId': deputy.pk, 'level': Access.VIEWER,
                                     'scope': Access.OWN}, content_type='application/json')
        self.assertEqual(r.status_code, 400)
        self.assertIn('another administrator', r.json()['error'])

    def test_removing_a_row_returns_that_person_to_viewer(self):
        self.post(level=Access.MANAGER)
        row = Access.objects.get(user=self.who)
        self.assertEqual(self.c.delete('/api/manpowerplan/access/', {'id': row.pk},
                                       content_type='application/json').status_code, 200)
        self.assertEqual(R.rights_for(self.who).level, Access.VIEWER)

    def test_the_list_reports_what_the_row_actually_works_out_to(self):
        """A level beside a ladder rung is not the same as the level alone."""
        self.post(level=Access.VIEWER)
        DeptRole.objects.create(role=DeptRole.HR, user=self.who)
        rows = self.c.get('/api/manpowerplan/access/').json()['rows']
        row = next(r for r in rows if r['user']['id'] == self.who.pk)
        self.assertEqual(row['level'], Access.VIEWER)
        self.assertIn(R.RAISE, row['effectiveRights'])
        self.assertTrue(row['effectivePlantWide'])


FEED = [
    {'EmployeeCode': 'P1', 'EmployeeName': 'Arun', 'Department': 'Production',
     'Designation': 'Operator', 'InTime': '09:12', 'OutTime': '18:05'},
    {'EmployeeCode': 'P2', 'EmployeeName': 'Babu', 'Department': 'Production',
     'Designation': 'Operator', 'InTime': '10:40', 'OutTime': '-'},
    {'EmployeeCode': 'P3', 'EmployeeName': 'Chandra', 'Department': 'Production',
     'Designation': 'Helper', 'InTime': 'Unswiped', 'OutTime': 'Unswiped'},
    {'EmployeeCode': 'Q1', 'EmployeeName': 'Deepa', 'Department': 'Quality Assurance',
     'Designation': 'Chemist', 'InTime': '09:00', 'OutTime': '17:40'},
    {'EmployeeCode': 'Z1', 'EmployeeName': 'Eshan', 'Department': 'Backfilling Unit 3',
     'Designation': 'Operator', 'InTime': '09:05', 'OutTime': '18:00'},
]


class TheWorkforceBoard(TestCase):
    def setUp(self):
        cache.clear()
        self.prd = Department.objects.get(code='PRD')

    def board(self):
        with mock.patch.object(workforce, '_fetch', return_value=FEED):
            return workforce.board(refresh=True)

    def test_a_department_it_cannot_match_is_kept_not_dropped(self):
        got = self.board()
        odd = next(p for p in got['people'] if p['code'] == 'Z1')
        self.assertIsNone(odd['departmentId'])
        self.assertEqual(got['unmatched'], [('Backfilling Unit 3', 1)])
        self.assertEqual(len(got['people']), 5)

    def test_unswiped_is_not_a_time(self):
        got = self.board()
        absent = next(p for p in got['people'] if p['code'] == 'P3')
        self.assertEqual(absent['inTime'], '')
        self.assertIsNone(absent['inMinutes'])
        self.assertFalse(absent['present'])

    def test_late_is_measured_against_half_past_nine(self):
        got = self.board()
        by_code = {p['code']: p for p in got['people']}
        self.assertFalse(by_code['P1']['late'])      # 09:12
        self.assertTrue(by_code['P2']['late'])       # 10:40

    def test_without_a_shift_column_lateness_is_marked_as_assumed(self):
        got = self.board()
        self.assertFalse(got['hasShiftColumn'])
        self.assertTrue(next(p for p in got['people'] if p['code'] == 'P2')['lateAssumed'])

    def test_a_night_shift_is_never_called_late(self):
        """A 21:50 punch on C shift is on time, and the feed is the only thing
        that can say which shift somebody is on."""
        feed = [{**FEED[0], 'EmployeeCode': 'N1', 'EmployeeName': 'Night',
                 'Shift': 'C shift', 'InTime': '21:50'},
                {**FEED[0], 'Shift': 'General'}]
        with mock.patch.object(workforce, '_fetch', return_value=feed):
            got = workforce.board(refresh=True)
        self.assertTrue(got['hasShiftColumn'])
        night = next(p for p in got['people'] if p['code'] == 'N1')
        self.assertFalse(night['late'])
        self.assertFalse(night['lateAssumed'])

    def test_the_directory_fallback_is_marked_partial_and_claims_nobody_absent(self):
        person('E1', 'On the directory only', department='Production')
        with mock.patch.object(workforce, '_fetch', side_effect=RuntimeError('down')):
            got = workforce.board(refresh=True)
        self.assertEqual(got['source'], 'directory')
        self.assertTrue(got['partial'])
        self.assertTrue(all(p['present'] is None for p in got['people']))

    def test_the_summary_adds_up_to_the_rows_it_was_given(self):
        people = self.board()['people']
        got = workforce.summarise(people, has_shift=False)
        self.assertEqual(got['total'], 5)
        self.assertEqual(got['present'], 4)
        self.assertEqual(got['absent'], 1)
        self.assertEqual(got['late'], 1)
        self.assertEqual(got['present'], sum(b['people'] for b in got['arrivals']))

    def test_arrivals_are_quarter_hour_buckets(self):
        got = workforce.summarise(self.board()['people'], has_shift=False)
        self.assertIn({'time': '09:00', 'people': 3}, got['arrivals'])   # 09:00, 09:05, 09:12
        self.assertIn({'time': '10:30', 'people': 1}, got['arrivals'])   # 10:40


class WhoSeesPunchTimes(TestCase):
    """The most sensitive thing in the tool. Two rights, not one."""

    def setUp(self):
        cache.clear()
        self.prd = Department.objects.get(code='PRD')

    def get(self, who, **params):
        with mock.patch.object(workforce, '_fetch', return_value=FEED):
            return client_for(who).get('/api/manpowerplan/workforce/', params)

    def test_a_supervisor_gets_the_roster_without_the_times_in_the_payload(self):
        who = person('E1', 'Supervisor', department='Production', level=Access.SUPERVISOR,
                     scope=Access.OWN)
        out = self.get(who).json()
        self.assertFalse(out['canSeeTimes'])
        self.assertTrue(out['people'])
        for row in out['people']:
            self.assertNotIn('inTime', row)
            self.assertNotIn('late', row)
        self.assertIsNone(out['summary'])

    def test_a_manager_gets_them(self):
        who = person('E1', 'Manager', department='Production', level=Access.MANAGER,
                     scope=Access.OWN)
        out = self.get(who).json()
        self.assertTrue(out['canSeeTimes'])
        self.assertIn('inTime', out['people'][0])
        self.assertEqual(out['summary']['total'], len(out['people']))

    def test_the_board_is_narrowed_to_the_scope(self):
        who = person('E1', 'Manager', department='Production', level=Access.MANAGER,
                     scope=Access.OWN)
        out = self.get(who).json()
        self.assertEqual(sorted(p['code'] for p in out['people']), ['P1', 'P2', 'P3'])
        # Including the person whose department matched nothing.
        self.assertNotIn('Z1', [p['code'] for p in out['people']])

    def test_a_plant_wide_manager_sees_everyone_including_the_unmatched(self):
        who = person('E1', 'Plant manager', level=Access.HEAD, scope=Access.PLANT)
        out = self.get(who).json()
        self.assertEqual(len(out['people']), 5)
        self.assertEqual(out['unmatched'], [{'department': 'Backfilling Unit 3', 'people': 1}])

    def test_the_summary_is_of_what_they_can_see_and_not_of_the_plant(self):
        """A supervisor must never learn a number he was not meant to have by
        reading a total computed over everybody."""
        who = person('E1', 'Manager', department='Production', level=Access.MANAGER,
                     scope=Access.OWN)
        out = self.get(who).json()
        self.assertEqual(out['summary']['total'], 3)
        self.assertEqual(out['summary']['absent'], 1)

    def test_a_future_day_is_refused_rather_than_answered_with_blanks(self):
        who = person('E1', 'Manager', level=Access.MANAGER, scope=Access.PLANT)
        day = (timezone.localdate() + timedelta(days=1)).isoformat()
        self.assertEqual(self.get(who, date=day).status_code, 400)


class RecordingWhoJoined(TestCase):
    def setUp(self):
        self.dept = Department.objects.get(code='PRD')
        self.hr = person('E1', 'HR')
        DeptRole.objects.create(role=DeptRole.HR, user=self.hr)
        self.raiser = person('E2', 'Raiser', level=Access.SUPERVISOR)
        self.req = Requisition.objects.create(
            number='MPR-2627-9100', department=self.dept, count=4,
            from_date=timezone.localdate(), to_date=timezone.localdate() + timedelta(days=30),
            justification='x', status=Requisition.APPROVED,
            raised_by=self.raiser, raised_by_name=self.raiser.name)

    def fill(self, who, n):
        return client_for(who).post(f'/api/manpowerplan/requisitions/{self.req.pk}/fill/',
                                    {'filled': n}, content_type='application/json')

    def test_hr_records_it(self):
        self.assertEqual(self.fill(self.hr, 3).status_code, 200)
        self.req.refresh_from_db()
        self.assertEqual(self.req.filled, 3)

    def test_the_department_that_asked_cannot_record_its_own_vacancy_filled(self):
        self.assertEqual(self.fill(self.raiser, 4).status_code, 403)

    def test_more_than_was_approved_is_refused(self):
        r = self.fill(self.hr, 5)
        self.assertEqual(r.status_code, 400)
        self.assertIn('approved for 4', r.json()['error'])

    def test_a_request_that_is_not_approved_cannot_be_filled(self):
        self.req.status = Requisition.PENDING
        self.req.save()
        self.assertEqual(self.fill(self.hr, 1).status_code, 403)

    def test_what_is_outstanding_is_reported(self):
        self.fill(self.hr, 1)
        out = client_for(self.hr).get('/api/manpowerplan/requisitions/').json()
        row = next(r for r in out['requisitions'] if r['number'] == self.req.number)
        self.assertEqual(row['outstanding'], 3)


class ChangingASignedBudgetRow(TestCase):
    def setUp(self):
        self.line = BudgetLine.objects.filter(department__code='QUA').first()
        self.hr = person('E1', 'HR', level=Access.HR_LEVEL, scope=Access.PLANT)

    def post(self, who=None, **over):
        body = {'id': self.line.pk, 'reason': 'Transcription error found in March.'}
        body.update(over)
        return client_for(who or self.hr).post('/api/manpowerplan/budget/', body,
                                               content_type='application/json')

    def test_a_manager_cannot_touch_it(self):
        who = person('E2', 'Manager', level=Access.MANAGER, scope=Access.PLANT)
        self.assertEqual(self.post(who, sanctioned=99).status_code, 403)

    def test_it_will_not_change_without_a_reason(self):
        r = self.post(reason='', sanctioned=99)
        self.assertEqual(r.status_code, 400)
        self.assertIn('signed sheet', r.json()['error'])

    def test_a_change_is_applied_and_reported_with_its_old_value(self):
        was = self.line.sanctioned
        out = self.post(sanctioned=was + 1).json()
        self.assertEqual(out['changed']['sanctioned'], [was, was + 1])
        self.line.refresh_from_db()
        self.assertEqual(self.line.sanctioned, was + 1)

    def test_a_row_that_no_longer_adds_up_says_so_rather_than_being_fixed(self):
        out = self.post(sanctioned=self.line.sanctioned + 5).json()
        self.assertFalse(out['addsUp'])

    def test_a_negative_headcount_is_refused(self):
        self.assertEqual(self.post(sanctioned=-1).status_code, 400)

    def test_a_department_outside_the_scope_is_refused(self):
        scoped = person('E2', 'Production HR', level=Access.HR_LEVEL, scope=Access.LISTED,
                        departments=[Department.objects.get(code='PRD')])
        self.assertEqual(self.post(scoped, sanctioned=1).status_code, 403)

    def test_nothing_to_change_is_said_rather_than_logged_as_a_change(self):
        self.assertEqual(self.post().status_code, 400)


class TheAnalytics(TestCase):
    def setUp(self):
        cache.clear()
        self.dept = Department.objects.get(code='PRD')
        self.head = person('E1', 'Plant view', level=Access.HEAD, scope=Access.PLANT)

    def get(self):
        with mock.patch.object(workforce, '_fetch', return_value=[]):
            return client_for(self.head).get('/api/manpowerplan/analytics/').json()

    def test_an_empty_system_answers_with_nothing_rather_than_a_zero_that_looks_measured(self):
        out = self.get()
        self.assertIsNone(out['endToEndHours'])
        self.assertTrue(all(row['averageHours'] is None for row in out['turnaround']))
        self.assertEqual(out['byMonth'], [])

    def test_the_funnel_names_every_status_even_at_zero(self):
        out = self.get()
        self.assertEqual([r['status'] for r in out['funnel']],
                         [v for v, _l in Requisition.STATUSES])

    def test_a_pending_request_is_reported_with_how_long_it_has_waited(self):
        Requisition.objects.create(
            number='MPR-2627-9200', department=self.dept, count=3,
            from_date=timezone.localdate(), to_date=timezone.localdate(),
            justification='x', status=Requisition.PENDING, stage=DeptRole.RM)
        out = self.get()
        self.assertEqual(out['stuck'][0]['number'], 'MPR-2627-9200')
        self.assertIsNotNone(out['stuck'][0]['hours'])

    def test_the_biggest_shortfalls_come_first(self):
        feed = [{'EmployeeCode': f'P{i}', 'EmployeeName': f'P{i}',
                 'Department': 'Production', 'InTime': '09:00', 'OutTime': '18:00'}
                for i in range(5)]
        with mock.patch.object(workforce, '_fetch', return_value=feed):
            from . import roster
            with mock.patch.object(roster, '_people_from_api',
                                   return_value=[(f'P{i}', f'P{i}', 'Production')
                                                 for i in range(5)]):
                out = client_for(self.head).get('/api/manpowerplan/analytics/').json()
        gaps = [r['gap'] for r in out['shortest']]
        self.assertEqual(gaps, sorted(gaps, reverse=True))

    def test_a_manager_without_the_right_is_refused(self):
        who = person('E2', 'Manager', level=Access.MANAGER, scope=Access.PLANT)
        self.assertEqual(client_for(who).get('/api/manpowerplan/analytics/').status_code, 403)


class TheExportIsScopedToo(TestCase):
    """The commonest hole in a tool with a download button."""

    def setUp(self):
        cache.clear()
        self.qua = Department.objects.get(code='QUA')

    def test_the_plan_export_carries_only_the_departments_in_scope(self):
        who = person('E1', 'Quality only', level=Access.MANAGER, scope=Access.LISTED,
                     departments=[self.qua])
        with mock.patch.object(workforce, '_fetch', return_value=[]):
            r = client_for(who).get('/api/manpowerplan/export/')
        self.assertEqual(r.status_code, 200)
        body = r.content.decode()
        self.assertIn('QUA', body)
        self.assertNotIn('PRD', body)

    def test_the_requests_export_carries_only_the_requests_in_scope(self):
        who = person('E1', 'Quality only', level=Access.MANAGER, scope=Access.LISTED,
                     departments=[self.qua])
        Requisition.objects.create(
            number='MPR-2627-9300', department=Department.objects.get(code='PRD'), count=1,
            from_date=timezone.localdate(), to_date=timezone.localdate(), justification='x')
        r = client_for(who).get('/api/manpowerplan/export/', {'what': 'requests'})
        self.assertNotIn('MPR-2627-9300', r.content.decode())

    def test_it_is_a_file_and_says_so(self):
        who = person('E1', 'Manager', level=Access.MANAGER, scope=Access.PLANT)
        with mock.patch.object(workforce, '_fetch', return_value=[]):
            r = client_for(who).get('/api/manpowerplan/export/')
        self.assertEqual(r['Content-Type'], 'text/csv; charset=utf-8')
        self.assertIn('attachment; filename=', r['Content-Disposition'])

    def test_it_starts_with_a_BOM_so_excel_reads_it_as_utf8(self):
        """Without it Excel on Windows decodes the bytes as Windows-1252 and
        anything non-ASCII arrives as a mess down whole columns. The charset
        on the content type is advisory and Excel ignores it."""
        who = person('E1', 'Manager', level=Access.MANAGER, scope=Access.PLANT)
        with mock.patch.object(workforce, '_fetch', return_value=[]):
            r = client_for(who).get('/api/manpowerplan/export/')
        self.assertTrue(r.content.startswith(b'\xef\xbb\xbf'))


class WhatTheToolTellsYouAboutYourself(TestCase):
    def test_me_names_the_rights_the_screens_are_drawn_from(self):
        who = person('E1', 'Manager', department='Production', level=Access.MANAGER,
                     scope=Access.OWN)
        out = client_for(who).get('/api/manpowerplan/me/').json()
        self.assertEqual(out['level'], Access.MANAGER)
        self.assertIn(R.VIEW_ATTENDANCE, out['rights'])
        self.assertEqual(out['scopeDepartments'], ['Production'])
        self.assertFalse(out['plantWide'])

    def test_it_lists_every_right_so_a_missing_one_can_be_drawn_unticked(self):
        who = person('E1', 'Viewer')
        out = client_for(who).get('/api/manpowerplan/me/').json()
        self.assertEqual([r['value'] for r in out['allRights']], R.ALL_RIGHTS)

    def test_it_names_the_rungs_this_person_holds(self):
        who = person('E1', 'HOD')
        DeptRole.objects.create(role=DeptRole.HOD, department=Department.objects.get(code='QUA'),
                                user=who)
        out = client_for(who).get('/api/manpowerplan/me/').json()
        self.assertEqual(out['rungs'], [{'role': DeptRole.HOD, 'roleLabel': 'HOD',
                                         'department': 'Quality'}])

    def test_a_plant_wide_rung_is_named_as_the_whole_plant(self):
        who = person('E1', 'Plant Head')
        DeptRole.objects.create(role=DeptRole.PLANT_HEAD, user=who)
        out = client_for(who).get('/api/manpowerplan/me/').json()
        self.assertEqual(out['rungs'][0]['department'], 'Whole plant')

    def test_it_needs_the_grant_like_everything_else(self):
        nobody = person('E1', 'Ungranted', grant=False)
        self.assertEqual(client_for(nobody).get('/api/manpowerplan/me/').status_code, 403)
