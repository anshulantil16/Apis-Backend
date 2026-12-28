"""What the tool does when a request moves, and what it can say about time.

Three things are tested here and they are all about the same weakness: the
first version of this tool could describe a moment and nothing else. It knew
who was waiting and not who had been told, it knew today's headcount and not
last month's, and it called an approval that ran out in September "approved"
for the rest of the year.

- **The mails.** Who is told, who is deliberately not told, and that a dead
  mail server cannot fail a request that has already been approved.
- **The nudge.** Who may send one, who it reaches, and that it cannot be
  pressed eleven times in a morning.
- **Time.** An expired approval, how long the open ones have been open, and
  how long people take to actually join.

The movement figures are tested for the two things that would make them a
lie: a blank joining date counted as a joiner, and leavers invented out of
`updated_at`.
"""
from datetime import timedelta
from unittest import mock

from django.core import mail
from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone

from accounts.models import PortalUser

from . import movement, notify, workforce
from .models import (Access, Department, DeptRole, Requisition, RequisitionStep,
                     next_number, start)
from .tests import client_for, person


def ladder(dept, rm, hod, head, hr):
    DeptRole.objects.create(role=DeptRole.RM, department=dept, user=rm)
    DeptRole.objects.create(role=DeptRole.HOD, department=dept, user=hod)
    DeptRole.objects.create(role=DeptRole.PLANT_HEAD, user=head)
    DeptRole.objects.create(role=DeptRole.HR, user=hr)


def raise_one(dept, by, **kw):
    today = timezone.localdate()
    req = Requisition.objects.create(
        number=next_number(), department=dept, count=kw.pop('count', 2),
        from_date=kw.pop('from_date', today),
        to_date=kw.pop('to_date', today + timedelta(days=30)),
        justification='Two more on the night line for the festive run.',
        raised_by=by, raised_by_name=by.name, **kw)
    start(req, by)
    return req


class WhoIsToldARequestIsWaiting(TestCase):
    """The reason this module exists: a request used to reach a rung and the
    holder of that rung learned nothing about it."""

    def setUp(self):
        mail.outbox = []
        self.prd = Department.objects.get(code='PRD')
        self.raiser = person('E1', 'Supervisor Singh', department='Production',
                             level=Access.SUPERVISOR, scope=Access.OWN)
        self.rm = person('E2', 'Manager Mehta')
        self.hod = person('E3', 'Head Of Production')
        self.head = person('E4', 'Plant Head')
        self.hr = person('E5', 'HR Person')
        ladder(self.prd, self.rm, self.hod, self.head, self.hr)

    def test_raising_tells_the_first_rung_and_acknowledges_the_raiser(self):
        req = raise_one(self.prd, self.raiser)
        notify.raised(req, self.raiser)
        to = sorted(sum((m.to for m in mail.outbox), []))
        self.assertEqual(to, ['e1@apisindia.com', 'e2@apisindia.com'])

    def test_the_mail_carries_the_justification(self):
        """A notification that a notification exists is not worth sending --
        an approver should be able to decide from the mail."""
        req = raise_one(self.prd, self.raiser)
        notify.raised(req, self.raiser)
        asked = [m for m in mail.outbox if m.to == ['e2@apisindia.com']][0]
        self.assertIn('festive run', asked.body)
        self.assertIn(req.number, asked.subject)
        self.assertIn('Production', asked.body)

    def test_nobody_is_mailed_about_their_own_decision(self):
        req = raise_one(self.prd, self.raiser)
        mail.outbox = []
        step = req.steps.get(role=DeptRole.RM)
        step.decision, step.by, step.by_name = RequisitionStep.APPROVED, self.rm, self.rm.name
        step.decided_at = timezone.now()
        step.save()
        from .models import settle
        settle(req)
        notify.decided(req, step, self.rm)
        to = sorted(sum((m.to for m in mail.outbox), []))
        self.assertNotIn('e2@apisindia.com', to)       # the person who just signed
        self.assertIn('e1@apisindia.com', to)          # the raiser
        self.assertIn('e3@apisindia.com', to)          # the rung it moved to

    def test_a_rejection_carries_the_reason(self):
        req = raise_one(self.prd, self.raiser)
        mail.outbox = []
        step = req.steps.get(role=DeptRole.RM)
        step.decision, step.by, step.by_name = RequisitionStep.REJECTED, self.rm, self.rm.name
        step.note, step.decided_at = 'The line is already over its number.', timezone.now()
        step.save()
        from .models import settle
        settle(req)
        notify.decided(req, step, self.rm)
        told = [m for m in mail.outbox if m.to == ['e1@apisindia.com']][0]
        self.assertIn('already over its number', told.body)

    def test_a_dead_mail_server_cannot_fail_a_request_that_has_been_approved(self):
        """The whole contract of this module. The request has already been
        committed by the time anything here runs."""
        req = raise_one(self.prd, self.raiser)
        with mock.patch.object(notify, '_deliver', side_effect=RuntimeError('smtp down')):
            notify.raised(req, self.raiser)   # must not raise

    def test_a_person_with_no_email_is_skipped_rather_than_crashing(self):
        """Roughly fifty people on the directory have no address at all."""
        silent = PortalUser.objects.create(employee_code='E9', name='No Address',
                                           email=None, department='Production')
        DeptRole.objects.create(role=DeptRole.RM, department=self.prd, user=silent)
        req = raise_one(self.prd, self.raiser)
        mail.outbox = []
        notify.raised(req, self.raiser)
        self.assertNotIn(None, sum((m.to for m in mail.outbox), []))


class NudgingTheRungThatIsHoldingIt(TestCase):
    def setUp(self):
        mail.outbox = []
        self.prd = Department.objects.get(code='PRD')
        self.raiser = person('E1', 'Supervisor Singh', department='Production',
                             level=Access.SUPERVISOR, scope=Access.OWN)
        self.rm = person('E2', 'Manager Mehta')
        self.hod = person('E3', 'Head Of Production')
        self.head = person('E4', 'Plant Head')
        self.hr = person('E5', 'HR Person')
        ladder(self.prd, self.rm, self.hod, self.head, self.hr)
        self.req = raise_one(self.prd, self.raiser)
        mail.outbox = []

    def url(self):
        return f'/api/manpowerplan/requisitions/{self.req.pk}/remind/'

    def test_the_raiser_can_nudge_and_it_reaches_the_current_rung(self):
        r = client_for(self.raiser).post(self.url())
        self.assertEqual(r.status_code, 200)
        self.assertEqual(sum((m.to for m in mail.outbox), []), ['e2@apisindia.com'])
        self.assertIn('Manager Mehta', r.json()['reminded'])

    def test_the_mail_says_who_asked(self):
        client_for(self.raiser).post(self.url())
        self.assertIn('Supervisor Singh', mail.outbox[0].body)

    def test_it_cannot_be_pressed_twice_in_a_morning(self):
        client_for(self.raiser).post(self.url())
        mail.outbox = []
        again = client_for(self.raiser).post(self.url())
        self.assertEqual(again.status_code, 400)
        self.assertIn('already been sent', again.json()['error'].lower()
                      .replace('was already sent', 'already been sent'))
        self.assertEqual(mail.outbox, [])

    def test_the_cooldown_lets_go_after_its_window(self):
        client_for(self.raiser).post(self.url())
        self.req.refresh_from_db()
        Requisition.objects.filter(pk=self.req.pk).update(
            reminded_at=timezone.now() - timedelta(hours=13))
        mail.outbox = []
        self.assertEqual(client_for(self.raiser).post(self.url()).status_code, 200)
        self.assertEqual(len(mail.outbox), 1)

    def test_an_unrelated_colleague_cannot_nudge(self):
        other = person('E8', 'Somebody Else', department='Quality',
                       level=Access.SUPERVISOR, scope=Access.OWN)
        self.assertEqual(client_for(other).post(self.url()).status_code, 403)

    def test_a_decided_request_has_nobody_to_remind(self):
        self.req.status, self.req.stage = Requisition.APPROVED, ''
        self.req.save()
        r = client_for(self.raiser).post(self.url())
        self.assertEqual(r.status_code, 400)
        self.assertEqual(mail.outbox, [])

    def test_the_flag_on_the_row_goes_false_while_it_is_cooling_down(self):
        """The button is drawn from this, so it has to agree with the view
        that refuses the second press."""
        out = client_for(self.raiser).get('/api/manpowerplan/requisitions/').json()
        row = [r for r in out['requisitions'] if r['number'] == self.req.number][0]
        self.assertTrue(row['canRemind'])
        client_for(self.raiser).post(self.url())
        out = client_for(self.raiser).get('/api/manpowerplan/requisitions/').json()
        row = [r for r in out['requisitions'] if r['number'] == self.req.number][0]
        self.assertFalse(row['canRemind'])


class AnApprovalThatRanOut(TestCase):
    """An approval whose period has passed reads exactly like a live one on a
    screen that only knows the four statuses."""

    def setUp(self):
        cache.clear()
        self.prd = Department.objects.get(code='PRD')
        self.me = person('E1', 'Department Head', level=Access.HEAD, scope=Access.PLANT)
        self.old = raise_one(
            self.prd, self.me,
            from_date=timezone.localdate() - timedelta(days=90),
            to_date=timezone.localdate() - timedelta(days=30))
        self.old.status, self.old.stage = Requisition.APPROVED, ''
        self.old.save()

    def test_expired_is_computed_from_the_date_and_not_stored(self):
        self.assertTrue(self.old.is_expired())
        self.assertFalse(self.old.is_live())
        self.assertEqual(self.old.status, Requisition.APPROVED)

    def test_the_row_says_so(self):
        out = client_for(self.me).get('/api/manpowerplan/requisitions/').json()
        row = [r for r in out['requisitions'] if r['number'] == self.old.number][0]
        self.assertTrue(row['expired'])

    def test_the_filter_finds_the_ones_with_people_still_unhired(self):
        out = client_for(self.me).get('/api/manpowerplan/requisitions/?status=expired').json()
        self.assertEqual([r['number'] for r in out['requisitions']], [self.old.number])

    def test_an_expired_approval_everybody_joined_against_is_not_a_loose_end(self):
        self.old.filled = self.old.count
        self.old.save()
        out = client_for(self.me).get('/api/manpowerplan/requisitions/?status=expired').json()
        self.assertEqual(out['requisitions'], [])

    def test_the_analytics_counts_the_people_it_left_unhired(self):
        with mock.patch.object(workforce, '_fetch', return_value=[]):
            out = client_for(self.me).get('/api/manpowerplan/analytics/').json()
        self.assertEqual(out['expired']['requests'], 1)
        self.assertEqual(out['expired']['people'], self.old.count)


class HowLongThingsHaveBeenSitting(TestCase):
    def setUp(self):
        cache.clear()
        self.prd = Department.objects.get(code='PRD')
        self.me = person('E1', 'Department Head', level=Access.HEAD, scope=Access.PLANT)
        self.rm = person('E2', 'Manager Mehta')
        ladder(self.prd, self.rm, person('E3', 'Hod'), person('E4', 'Head'),
               person('E5', 'Hr'))

    def analytics(self):
        with mock.patch.object(workforce, '_fetch', return_value=[]):
            return client_for(self.me).get('/api/manpowerplan/analytics/').json()

    def test_the_bands_are_counted_not_averaged(self):
        """One request parked for six weeks and nine decided the same day
        average out to 'about five days', which says nothing."""
        fresh = raise_one(self.prd, self.me)
        stale = raise_one(self.prd, self.me)
        Requisition.objects.filter(pk=stale.pk).update(
            created_at=timezone.now() - timedelta(days=20))
        stale.steps.update(decided_at=None, decision=RequisitionStep.WAITING)
        bands = {b['slug']: b['count'] for b in self.analytics()['ageing']}
        self.assertEqual(bands['d14'], 1)
        self.assertEqual(bands['d0'], 1)
        self.assertEqual(fresh.status, Requisition.PENDING)

    def test_days_to_fill_is_absent_until_somebody_has_actually_joined(self):
        req = raise_one(self.prd, self.me)
        req.status, req.stage, req.closed_at = Requisition.APPROVED, '', timezone.now()
        req.save()
        self.assertIsNone(self.analytics()['daysToFill'])
        Requisition.objects.filter(pk=req.pk).update(
            filled=1, filled_at=timezone.now() + timedelta(days=6))
        out = self.analytics()
        self.assertEqual(out['daysToFill'], 6.0)
        self.assertEqual(out['fillsMeasured'], 1)

    def test_recording_nil_joiners_does_not_date_the_hire(self):
        """Recording nought is a correction, and stamping it would date the
        hire to the day somebody fixed a typo."""
        req = raise_one(self.prd, self.me)
        req.status, req.stage, req.closed_at = Requisition.APPROVED, '', timezone.now()
        req.save()
        hr = person('E7', 'HR Lead', level=Access.HR_LEVEL, scope=Access.PLANT)
        c = client_for(hr)
        c.post(f'/api/manpowerplan/requisitions/{req.pk}/fill/', {'filled': 2},
               content_type='application/json')
        req.refresh_from_db()
        self.assertIsNotNone(req.filled_at)
        c.post(f'/api/manpowerplan/requisitions/{req.pk}/fill/', {'filled': 0},
               content_type='application/json')
        req.refresh_from_db()
        self.assertIsNone(req.filled_at)


class WhoJoinedAndHowLongPeopleStay(TestCase):
    """`movement.py`. The two ways these figures could be a lie are a blank
    joining date counted as a joiner, and leavers invented from `updated_at`."""

    def setUp(self):
        cache.clear()
        self.today = timezone.localdate()
        self.prd = Department.objects.get(code='PRD')
        PortalUser.objects.create(employee_code='J1', name='Joined Last Month',
                                  email='j1@apisindia.com', department='Production',
                                  date_of_joining=self.today - timedelta(days=40))
        PortalUser.objects.create(employee_code='J2', name='Here For Years',
                                  email='j2@apisindia.com', department='Production',
                                  date_of_joining=self.today - timedelta(days=2200))
        PortalUser.objects.create(employee_code='J3', name='No Joining Date',
                                  email='j3@apisindia.com', department='Production')
        PortalUser.objects.create(employee_code='J4', name='Starts Next Month',
                                  email='j4@apisindia.com', department='Production',
                                  date_of_joining=self.today + timedelta(days=30))
        PortalUser.objects.create(employee_code='J5', name='Left The Company',
                                  email='j5@apisindia.com', department='Production',
                                  is_active=False,
                                  date_of_joining=self.today - timedelta(days=50))

    def read(self):
        return movement.summarise(movement.read(self.today, refresh=True),
                                  [self.prd.pk])

    def test_a_blank_joining_date_is_counted_separately_never_as_a_joiner(self):
        out = self.read()
        self.assertEqual(out['noJoiningDate'], 1)
        self.assertEqual(out['joinersInWindow'], 1)

    def test_somebody_starting_next_month_is_not_on_the_floor_yet(self):
        bands = {b['slug']: b['people'] for b in self.read()['bands']}
        self.assertEqual(sum(bands.values()), 2)   # J1 and J2; not J3, J4, J5

    def test_somebody_who_has_left_is_not_counted(self):
        self.assertNotIn('Left The Company', [r['name'] for r in self.read()['recent']])

    def test_the_tenure_bands_put_people_where_they_belong(self):
        bands = {b['slug']: b['people'] for b in self.read()['bands']}
        self.assertEqual(bands['under6m'], 1)
        self.assertEqual(bands['over5y'], 1)

    def test_it_says_out_loud_that_leavers_are_not_knowable(self):
        """HRMS is asked for active people only and the portal holds no exit
        date, so an attrition figure here would be invented."""
        self.assertFalse(self.read()['leaversKnown'])
        self.assertEqual(self.read()['basis'], 'directory')

    def test_a_scoped_person_gets_only_their_own_departments_movement(self):
        PortalUser.objects.create(employee_code='Q1', name='Quality Joiner',
                                  email='q1@apisindia.com', department='Quality',
                                  date_of_joining=self.today - timedelta(days=10))
        who = person('E1', 'Production only', department='Production',
                     level=Access.HEAD, scope=Access.OWN)
        out = client_for(who).get('/api/manpowerplan/movement/').json()
        self.assertFalse(out['scopeIsPlant'])
        self.assertNotIn('Quality Joiner', [r['name'] for r in out['recent']])
        self.assertEqual(out['unmatched'], [])

    def test_a_viewer_cannot_read_it_at_all(self):
        who = person('E2', 'Just a viewer', department='Production')
        self.assertEqual(client_for(who).get('/api/manpowerplan/movement/').status_code, 403)


class TheWorkforceExport(TestCase):
    """A download button is the commonest way round a permission layer, so
    the CSV asks the same two questions the screen does."""

    FEED = [{'EmployeeCode': 'P1', 'EmployeeName': 'Punched In',
             'Department': 'Production', 'Designation': 'Operator',
             'InTime': '09:12', 'OutTime': '18:05'}]

    def setUp(self):
        cache.clear()

    def body(self, who):
        with mock.patch.object(workforce, '_fetch', return_value=self.FEED):
            r = client_for(who).get('/api/manpowerplan/export/', {'what': 'workforce'})
        return r

    def test_the_export_right_alone_does_not_buy_a_list_of_named_people(self):
        who = person('E1', 'Viewer who can export', department='Production')
        Access.objects.create(user=who, level=Access.VIEWER, scope=Access.PLANT,
                              overrides={'export': True})
        r = self.body(who)
        self.assertEqual(r.status_code, 403)

    def test_without_the_attendance_right_there_are_no_punch_columns(self):
        who = person('E2', 'Supervisor', department='Production',
                     level=Access.SUPERVISOR, scope=Access.PLANT)
        Access.objects.filter(user=who).update(overrides={'export': True,
                                                          'view_attendance': False})
        text = self.body(who).content.decode('utf-8-sig')
        self.assertIn('Punched In', text)
        self.assertNotIn('09:12', text)

    def test_with_it_the_punches_are_there(self):
        who = person('E3', 'HR', level=Access.HR_LEVEL, scope=Access.PLANT)
        text = self.body(who).content.decode('utf-8-sig')
        self.assertIn('09:12', text)
        self.assertIn('18:05', text)
