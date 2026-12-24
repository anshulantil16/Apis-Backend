"""Manpower Planning: the budget transcription, the ladder, and who may act."""
from datetime import timedelta
from unittest import mock

from django.test import Client, TestCase
from django.utils import timezone

from accounts.models import AppKey, PortalSession, PortalUser

from . import roster
from . import rights as R
from .models import (FY, Access, BudgetLine, Department, DeptRole, Requisition,
                     RequisitionStep, effective_for, key, may_act, next_number, pending_for)
from .seed import BUDGET_2627, SIGNED_TOTALS, check_budget


def person(code, name, grant=True, superadmin=False, department='',
           level=None, scope=Access.PLANT, departments=()):
    """Somebody on the directory, optionally with rights inside the tool.

    `level=None` is the real default a new person has: the tool granted and
    no access row, which `rights.py` treats as a viewer. Every test that
    raises or reads has to say what it gave them, which is the point.
    """
    who = PortalUser.objects.create(
        employee_code=code, name=name, email=f'{code.lower()}@apisindia.com',
        department=department, is_superadmin=superadmin,
        app_access=[AppKey.MANPOWER_PLAN.value] if grant else [])
    if level:
        row = Access.objects.create(user=who, level=level, scope=scope)
        if departments:
            row.departments.set(departments)
    return who


def client_for(user):
    c = Client()
    c.defaults['HTTP_AUTHORIZATION'] = f'Bearer {PortalSession.start(user)}'
    return c


class TheSignedBudget(TestCase):
    """The sheet was typed in by hand. These are the checks that catch a typo."""

    def test_the_transcription_reconciles_with_the_signed_sheet(self):
        self.assertEqual(check_budget(), [])

    def test_every_column_total_matches_the_signed_total(self):
        for name, expected in SIGNED_TOTALS.items():
            got = sum(getattr(b, name) for b in BudgetLine.objects.filter(fy=FY))
            self.assertEqual(got, expected, f'{name} should total {expected}')

    def test_the_grand_total_is_367(self):
        self.assertEqual(sum(b.sanctioned for b in BudgetLine.objects.filter(fy=FY)), 367)

    def test_check_budget_actually_catches_a_typo(self):
        """A guard nothing can fail is not a guard."""
        bad = list(BUDGET_2627)
        sr, code, sub, staff, w, cw, cs, up, total, note = bad[0]
        bad[0] = (sr, code, sub, staff + 1, w, cw, cs, up, total, note)
        found = check_budget(bad)
        self.assertTrue(found)
        self.assertIn('columns add to', found[0])

    def test_every_row_is_seeded_and_adds_up(self):
        self.assertEqual(BudgetLine.objects.filter(fy=FY).count(), len(BUDGET_2627))
        for b in BudgetLine.objects.filter(fy=FY):
            self.assertTrue(b.adds_up, f'{b} does not add up')

    def test_the_department_the_hrms_master_is_missing_is_marked_as_such(self):
        """Operation is on the budget and not in HRMS. That is a fact about
        HRMS, and the screen has to be able to say so."""
        self.assertFalse(Department.objects.get(code='OPS').in_hrms)
        self.assertTrue(Department.objects.get(code='PRD').in_hrms)

    def test_both_blow_moulding_codes_are_kept(self):
        rows = Department.objects.filter(name='Blow Moulding Machine')
        self.assertEqual(sorted(r.code for r in rows), ['BBM', 'PBM'])


class DepartmentMatching(TestCase):
    def test_the_ampersand_and_the_word_and_are_the_same_department(self):
        """HRMS writes one, the budget sheet writes the other."""
        self.assertEqual(key('Filling & Packaging'), key('Filling and Packaging'))
        self.assertEqual(key('FG & Export'), key('FG and Export'))

    def test_case_spacing_and_punctuation_do_not_matter(self):
        self.assertEqual(key('HR'), key('h.r.'))
        self.assertEqual(key(' Quality  Assurance '), key('quality assurance'))
        self.assertEqual(key('HR/Admin/IT'), key('HR Admin IT'))

    def test_an_alias_lands_on_the_right_department(self):
        index = roster._index()
        self.assertEqual(index[key('Filling')], Department.objects.get(code='FLPCK').pk)
        self.assertEqual(index[key('People & Culture')], Department.objects.get(code='HRD').pk)


class HeadcountNeverGuesses(TestCase):
    def setUp(self):
        from django.core.cache import cache
        cache.clear()

    def _count(self, people):
        with mock.patch.object(roster, '_people_from_api', return_value=people):
            return roster.headcount(refresh=True)

    def test_a_department_it_cannot_place_is_reported_not_dropped(self):
        out = self._count([('C1', 'A', 'Production'), ('C2', 'B', 'Blending Hall'),
                           ('C3', 'C', 'Blending Hall')])
        self.assertEqual(out['matched'], 1)
        self.assertEqual(out['unmatched'], [('Blending Hall', 2)])
        self.assertEqual(out['total'], 3)

    def test_somebody_with_no_department_is_counted_separately(self):
        out = self._count([('C1', 'A', ''), ('C2', 'B', 'Quality')])
        self.assertEqual(out['noDepartment'], 1)
        self.assertEqual(out['matched'], 1)

    def test_the_directory_fallback_says_it_is_incomplete(self):
        person('RK1', 'Someone', department='Quality')
        with mock.patch.object(roster, '_people_from_api', side_effect=RuntimeError('down')):
            out = roster.headcount(refresh=True)
        self.assertEqual(out['source'], 'directory')
        self.assertTrue(out['partial'])


class TheLadder(TestCase):
    def setUp(self):
        self.dept = Department.objects.get(code='PRD')
        self.raiser = person('E1', 'Raiser', department='Production',
                             level=Access.SUPERVISOR, scope=Access.OWN)
        self.rm = person('E2', 'The RM')
        self.hod = person('E3', 'The HOD')
        self.plant = person('E4', 'Plant Head')
        self.hr = person('E5', 'HR')
        DeptRole.objects.create(role=DeptRole.RM, department=self.dept, user=self.rm)
        DeptRole.objects.create(role=DeptRole.HOD, department=self.dept, user=self.hod)
        DeptRole.objects.create(role=DeptRole.PLANT_HEAD, user=self.plant)
        DeptRole.objects.create(role=DeptRole.HR, user=self.hr)

    def raise_one(self, who=None, count=5):
        c = client_for(who or self.raiser)
        today = timezone.localdate()
        r = c.post('/api/manpowerplan/requisitions/', {
            'departmentId': self.dept.pk, 'count': count,
            'fromDate': today.isoformat(), 'toDate': (today + timedelta(days=30)).isoformat(),
            'justification': 'Festive season volumes on the filling line.',
        }, content_type='application/json')
        return r

    def approve(self, who, pk, decision='approved', note='ok'):
        return client_for(who).post(f'/api/manpowerplan/requisitions/{pk}/act/',
                                    {'decision': decision, 'note': note},
                                    content_type='application/json')

    def test_a_new_request_waits_on_the_reporting_manager(self):
        r = self.raise_one()
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(r.json()['stage'], DeptRole.RM)
        self.assertEqual(len(r.json()['steps']), 4)

    def test_it_climbs_all_four_rungs_in_order(self):
        pk = self.raise_one().json()['id']
        for who, expect_next in ((self.rm, DeptRole.HOD), (self.hod, DeptRole.PLANT_HEAD),
                                 (self.plant, DeptRole.HR)):
            out = self.approve(who, pk).json()
            self.assertEqual(out['stage'], expect_next)
            self.assertEqual(out['status'], Requisition.PENDING)
        out = self.approve(self.hr, pk).json()
        self.assertEqual(out['status'], Requisition.APPROVED)
        self.assertEqual(out['stage'], '')

    def test_only_the_holder_of_the_current_rung_may_act(self):
        pk = self.raise_one().json()['id']
        # The HOD is on the ladder, but it is not their turn yet.
        self.assertEqual(self.approve(self.hod, pk).status_code, 403)
        self.assertEqual(self.approve(self.raiser, pk).status_code, 403)
        self.assertEqual(self.approve(self.rm, pk).status_code, 200)

    def test_a_super_admin_cannot_approve(self):
        """Approving headcount is a line-management act, not an IT one."""
        boss = person('E9', 'Admin', superadmin=True)
        pk = self.raise_one().json()['id']
        self.assertEqual(self.approve(boss, pk).status_code, 403)

    def test_a_rejection_at_any_rung_ends_it(self):
        pk = self.raise_one().json()['id']
        self.approve(self.rm, pk)
        out = self.approve(self.hod, pk, 'rejected', 'Not this quarter').json()
        self.assertEqual(out['status'], Requisition.REJECTED)
        self.assertEqual(out['stage'], '')
        self.assertEqual(self.approve(self.plant, pk).status_code, 403)

    def test_a_rejection_must_say_why(self):
        pk = self.raise_one().json()['id']
        self.assertEqual(self.approve(self.rm, pk, 'rejected', '').status_code, 400)

    def test_the_raisers_own_rung_is_skipped_not_approved(self):
        """An HOD raising a request does not approve their own request; they
        are simply not asked. The trail has to show which of the two it was."""
        pk = self.raise_one(who=self.hod).json()['id']
        req = Requisition.objects.get(pk=pk)
        hod_step = req.steps.get(role=DeptRole.HOD)
        self.assertEqual(hod_step.decision, RequisitionStep.SKIPPED)
        self.assertEqual(req.stage, DeptRole.RM, 'the RM rung is still theirs to sign')

    def test_a_request_raised_by_the_rm_starts_at_the_hod(self):
        pk = self.raise_one(who=self.rm).json()['id']
        self.assertEqual(Requisition.objects.get(pk=pk).stage, DeptRole.HOD)

    def test_a_request_raised_by_everyone_on_the_ladder_is_approved_at_once(self):
        solo = person('E8', 'Wears every hat')
        for role in (DeptRole.RM, DeptRole.HOD):
            DeptRole.objects.create(role=role, department=self.dept, user=solo)
        for role in (DeptRole.PLANT_HEAD, DeptRole.HR):
            DeptRole.objects.create(role=role, user=solo)
        out = self.raise_one(who=solo).json()
        self.assertEqual(out['status'], Requisition.APPROVED)

    def test_a_ladder_with_an_empty_rung_refuses_the_request_up_front(self):
        """Better a refusal than a request parked forever on a role nobody holds."""
        DeptRole.objects.filter(role=DeptRole.PLANT_HEAD).delete()
        r = self.raise_one()
        self.assertEqual(r.status_code, 400)
        self.assertIn('Plant Head', r.json()['error'])

    def test_the_raiser_can_withdraw_and_nobody_else_can(self):
        pk = self.raise_one().json()['id']
        other = client_for(self.rm).post(f'/api/manpowerplan/requisitions/{pk}/withdraw/')
        self.assertEqual(other.status_code, 403)
        mine = client_for(self.raiser).post(f'/api/manpowerplan/requisitions/{pk}/withdraw/')
        self.assertEqual(mine.json()['status'], Requisition.WITHDRAWN)

    def test_a_decided_request_cannot_be_withdrawn(self):
        pk = self.raise_one().json()['id']
        for who in (self.rm, self.hod, self.plant, self.hr):
            self.approve(who, pk)
        r = client_for(self.raiser).post(f'/api/manpowerplan/requisitions/{pk}/withdraw/')
        self.assertEqual(r.status_code, 400)

    def test_waiting_on_me_is_per_role_and_per_department(self):
        self.raise_one()
        self.assertEqual(pending_for(self.rm).count(), 1)
        self.assertEqual(pending_for(self.hod).count(), 0, 'not their turn')
        other = person('E7', 'Another RM')
        DeptRole.objects.create(role=DeptRole.RM, department=Department.objects.get(code='QUA'),
                                user=other)
        self.assertEqual(pending_for(other).count(), 0, 'different department')


class TheSanctionedNumberIsNeverEdited(TestCase):
    """An approval adds to today's effective headcount and leaves the signed
    budget alone, so the sheet still reads 367 in March."""

    def setUp(self):
        self.dept = Department.objects.get(code='PRD')
        self.before = sum(b.sanctioned for b in BudgetLine.objects.filter(department=self.dept))

    def _approved(self, count, start_days, end_days):
        today = timezone.localdate()
        return Requisition.objects.create(
            number=next_number(), department=self.dept, count=count,
            from_date=today + timedelta(days=start_days),
            to_date=today + timedelta(days=end_days),
            justification='x', status=Requisition.APPROVED)

    def test_an_approved_request_adds_to_effective_but_not_to_budget(self):
        self._approved(6, 0, 10)
        base, extra = effective_for(self.dept)
        self.assertEqual(base, self.before)
        self.assertEqual(extra, 6)
        self.assertEqual(sum(b.sanctioned for b in BudgetLine.objects.filter(department=self.dept)),
                         self.before)

    def test_a_request_that_has_not_started_or_has_ended_does_not_count(self):
        self._approved(6, 5, 10)
        self._approved(4, -20, -2)
        self.assertEqual(effective_for(self.dept)[1], 0)

    def test_a_pending_request_does_not_count(self):
        r = self._approved(6, 0, 10)
        r.status = Requisition.PENDING
        r.save()
        self.assertEqual(effective_for(self.dept)[1], 0)

    def test_the_grand_total_is_still_367_after_an_approval(self):
        self._approved(25, 0, 30)
        self.assertEqual(sum(b.sanctioned for b in BudgetLine.objects.filter(fy=FY)), 367)


class WhoCanSeeWhat(TestCase):
    def test_the_tool_needs_its_grant(self):
        nobody = person('E1', 'Ungranted', grant=False)
        self.assertEqual(client_for(nobody).get('/api/manpowerplan/overview/').status_code, 403)

    def test_a_signed_out_caller_gets_nothing(self):
        self.assertEqual(Client().get('/api/manpowerplan/overview/').status_code, 401)

    def test_only_a_super_admin_may_name_approvers(self):
        ordinary = person('E1', 'Ordinary')
        r = client_for(ordinary).post('/api/manpowerplan/roles/',
                                      {'role': DeptRole.HR, 'userId': ordinary.pk},
                                      content_type='application/json')
        self.assertEqual(r.status_code, 403)

    def test_naming_an_approver_grants_them_the_tool(self):
        boss = person('E1', 'Admin', superadmin=True)
        who = person('E2', 'New HR', grant=False)
        r = client_for(boss).post('/api/manpowerplan/roles/',
                                  {'role': DeptRole.HR, 'userId': who.pk},
                                  content_type='application/json')
        self.assertEqual(r.status_code, 201)
        who.refresh_from_db()
        self.assertTrue(who.can_open(AppKey.MANPOWER_PLAN))

    def test_the_last_approver_of_a_busy_rung_cannot_be_removed(self):
        boss = person('E1', 'Admin', superadmin=True)
        dept = Department.objects.get(code='PRD')
        raiser = person('E2', 'Raiser', level=Access.SUPERVISOR)
        rm = person('E3', 'RM')
        DeptRole.objects.create(role=DeptRole.RM, department=dept, user=rm)
        for role in (DeptRole.HOD,):
            DeptRole.objects.create(role=role, department=dept, user=person('E4', 'HOD'))
        DeptRole.objects.create(role=DeptRole.PLANT_HEAD, user=person('E5', 'PH'))
        row = DeptRole.objects.create(role=DeptRole.HR, user=person('E6', 'HR'))
        today = timezone.localdate()
        client_for(raiser).post('/api/manpowerplan/requisitions/', {
            'departmentId': dept.pk, 'count': 2, 'fromDate': today.isoformat(),
            'toDate': today.isoformat(), 'justification': 'Short one shift.'},
            content_type='application/json')
        # The HR rung is not the one it is waiting on, so removing is fine...
        self.assertEqual(client_for(boss).delete('/api/manpowerplan/roles/', {'id': row.pk},
                                                 content_type='application/json').status_code, 200)
        # ...but the RM rung is.
        r = client_for(boss).delete('/api/manpowerplan/roles/',
                                    {'id': DeptRole.objects.get(role=DeptRole.RM, user=rm).pk},
                                    content_type='application/json')
        self.assertEqual(r.status_code, 400)
        self.assertIn('only person', r.json()['error'])


class RaisingIsChecked(TestCase):
    def setUp(self):
        self.dept = Department.objects.get(code='QUA')
        self.me = person('E1', 'Me', level=Access.SUPERVISOR)
        for role in (DeptRole.RM, DeptRole.HOD):
            DeptRole.objects.create(role=role, department=self.dept, user=person(f'X{role}', role))
        DeptRole.objects.create(role=DeptRole.PLANT_HEAD, user=person('XP', 'PH'))
        DeptRole.objects.create(role=DeptRole.HR, user=person('XH', 'HR'))
        self.c = client_for(self.me)

    def post(self, **over):
        today = timezone.localdate()
        body = {'departmentId': self.dept.pk, 'count': 3, 'fromDate': today.isoformat(),
                'toDate': (today + timedelta(days=7)).isoformat(),
                'justification': 'Extra sampling load this month.'}
        body.update(over)
        return self.c.post('/api/manpowerplan/requisitions/', body,
                           content_type='application/json')

    def test_a_good_one_is_accepted(self):
        self.assertEqual(self.post().status_code, 201)

    def test_dates_the_wrong_way_round_are_refused(self):
        today = timezone.localdate()
        r = self.post(fromDate=(today + timedelta(days=5)).isoformat(), toDate=today.isoformat())
        self.assertEqual(r.status_code, 400)

    def test_a_date_that_is_not_a_date_is_refused_not_guessed(self):
        self.assertEqual(self.post(fromDate='12/11/2026').status_code, 400)

    def test_zero_people_is_refused(self):
        self.assertEqual(self.post(count=0).status_code, 400)

    def test_a_justification_is_required(self):
        self.assertEqual(self.post(justification='na').status_code, 400)

    def test_longer_than_a_year_is_refused(self):
        today = timezone.localdate()
        self.assertEqual(self.post(toDate=(today + timedelta(days=400)).isoformat()).status_code, 400)

    def test_the_number_runs_within_the_financial_year(self):
        first = self.post().json()['number']
        second = self.post().json()['number']
        self.assertTrue(first.startswith('MPR-'))
        self.assertEqual(int(second.rsplit('-', 1)[1]), int(first.rsplit('-', 1)[1]) + 1)


class TheOverview(TestCase):
    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.me = person('E1', 'Me', level=Access.MANAGER)

    def test_it_reports_sanctioned_actual_and_the_gap(self):
        with mock.patch.object(roster, '_people_from_api',
                               return_value=[(f'C{i}', f'P{i}', 'Production') for i in range(30)]):
            out = client_for(self.me).get('/api/manpowerplan/overview/').json()
        prd = next(r for r in out['departments'] if r['code'] == 'PRD')
        self.assertEqual(prd['sanctioned'], 43)      # Production 35 + Molding 8
        self.assertEqual(prd['actual'], 30)
        self.assertEqual(prd['vacancies'], 13)
        self.assertEqual(out['totals']['sanctioned'], 367)

    def test_it_says_when_the_actual_column_is_incomplete(self):
        with mock.patch.object(roster, '_people_from_api', side_effect=RuntimeError('down')):
            out = client_for(self.me).get('/api/manpowerplan/overview/').json()
        self.assertTrue(out['headcount']['partial'])
        self.assertEqual(out['headcount']['source'], 'directory')
