"""Manpower Planning API.

    GET   /api/manpowerplan/me/                  my rights, my scope, my badges
    GET   /api/manpowerplan/overview/            sanctioned vs actual vs approved extras
    GET   /api/manpowerplan/departments/         the master, with its budget rows
    GET   /api/manpowerplan/workforce/           one row per employee, with today's punch
    GET   /api/manpowerplan/analytics/           turnaround, funnel, the biggest gaps
    GET   /api/manpowerplan/requisitions/        the requests this person may see
    POST  /api/manpowerplan/requisitions/        raise one
    POST  /api/manpowerplan/requisitions/<id>/act/       approve or reject the rung I hold
    POST  /api/manpowerplan/requisitions/<id>/withdraw/  the raiser takes it back
    POST  /api/manpowerplan/requisitions/<id>/fill/      HR records who has joined
    POST  /api/manpowerplan/budget/              change a signed budget row
    GET/POST/DELETE /api/manpowerplan/roles/     who approves for whom
    GET/POST/DELETE /api/manpowerplan/access/    what each person may do
    GET   /api/manpowerplan/people/?search=      directory, for the pickers
    GET   /api/manpowerplan/export/?what=        the figures as a CSV

**Every endpoint asks two questions and never one.** `require_app` says
whether this person may open the tool at all; `rights.rights_for` says what
they may do inside it and for which departments. A view that checked only the
first would hand a supervisor the whole plant's attendance, which is exactly
the thing the rights layer exists to prevent -- see `rights.py` for why a
missing row fails closed.

**The scope narrows the data, not only the screen.** Rows a person may not
see are filtered out of the queryset here; nothing is sent to the browser and
hidden there, because a hidden row is still a row somebody can read off the
network tab.
"""
import csv
import re

from django.db import models, transaction
from django.db.models import Q
from django.http import HttpResponse
from django.utils import timezone
from rest_framework import status as http
from rest_framework.response import Response

from accounts.auth import PortalScopedAPIView, require_app
from accounts.models import AppKey, PortalUser
from accounts.moderation import log_activity

from . import movement, notify, rights as R
from . import people, roster, workforce
from .models import (FY, Access, BudgetLine, Department, DeptRole, Requisition,
                     RequisitionStep, approvers, may_act, next_number, pending_for,
                     settle, start)

MAX_JUSTIFICATION = 2000
MAX_DAYS = 366
PAGE = 500


def _err(msg, code=http.HTTP_400_BAD_REQUEST):
    return Response({'error': msg}, status=code)


def _person(u):
    if not u:
        return None
    return {'id': u.pk, 'code': u.employee_code, 'name': u.name,
            'designation': u.designation or '', 'department': u.department or ''}


def _date(value):
    """A yyyy-mm-dd from the request, or None. Never a guessed format."""
    text = str(value or '').strip()
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', text):
        return None
    from datetime import date
    try:
        return date(*(int(p) for p in text.split('-')))
    except ValueError:
        return None


def _camel(snake):
    head, *rest = snake.split('_')
    return head + ''.join(w.title() for w in rest)


class Scoped(PortalScopedAPIView):
    """A view that resolves the grant and the rights together.

    `self.open(request, R.VIEW_PLAN)` returns `(user, rights, None)` or
    `(None, None, response)`. Having one helper means a new endpoint cannot
    be written that checks the grant and forgets the right -- the two arrive
    in the same line or not at all.
    """

    def open(self, request, right=None):
        user, err = require_app(request, AppKey.MANPOWER_PLAN)
        if err:
            return None, None, err
        rights = R.rights_for(user)
        if right and not rights.may(right):
            return None, None, _err(R.deny(right), http.HTTP_403_FORBIDDEN)
        return user, rights, None


# ---------------------------------------------------------------------------
# Serialisers
# ---------------------------------------------------------------------------

def _step(s):
    return {'order': s.order, 'role': s.role, 'roleLabel': s.get_role_display(),
            'decision': s.decision, 'by': s.by_name, 'note': s.note,
            'at': s.decided_at.isoformat() if s.decided_at else None}


def _waiting_hours(r):
    """How long it has sat on the rung it is on. The number a plant head
    actually asks for -- 'pending' alone does not say whether it is a day old
    or five weeks old."""
    if r.status != Requisition.PENDING:
        return None
    last = max([s.decided_at for s in r.steps.all() if s.decided_at] or [r.created_at])
    return round((timezone.now() - last).total_seconds() / 3600.0, 1)


def _may_fill(r, user, rights):
    """Who records that people have joined: whoever holds the HR rung, or
    anybody who may change the budget. Not the raiser -- a department saying
    its own vacancy is filled is the one claim HR needs to own."""
    if r.status != Requisition.APPROVED:
        return False
    if rights and rights.may(R.MANAGE_BUDGET):
        return True
    return any(u.pk == user.pk for u in approvers(DeptRole.HR))


REMIND_COOLDOWN_HOURS = 12


def _may_remind(r, user, rights):
    """Who may nudge the rung holding a request: the person who raised it,
    and anybody who can see the whole plant's requests (a plant head or HR
    chasing their own ladder). Not an approver nudging themselves."""
    if r.status != Requisition.PENDING or not r.stage:
        return False
    if r.raised_by_id == user.pk:
        return True
    return bool(rights and (rights.may(R.MANAGE_BUDGET) or rights.plant_wide()))


def _nudged_recently(r):
    """A follow-up button with no cooldown is a way to mail a plant head
    eleven times in a morning, which is how a mail rule gets written and the
    whole tool stops being read."""
    if not r.reminded_at:
        return False
    hours = (timezone.now() - r.reminded_at).total_seconds() / 3600.0
    return hours < REMIND_COOLDOWN_HOURS


def _requisition(r, viewer=None, rights=None):
    out = {
        'id': r.pk, 'number': r.number,
        'department': r.department.name, 'departmentCode': r.department.code,
        'departmentId': r.department_id, 'subDept': r.sub_dept,
        'kind': r.kind, 'kindLabel': r.get_kind_display(), 'count': r.count,
        'priority': r.priority, 'shift': r.shift,
        'shiftLabel': dict(Requisition.SHIFTS).get(r.shift, ''),
        'filled': r.filled, 'outstanding': max(r.count - r.filled, 0),
        'fromDate': r.from_date.isoformat(), 'toDate': r.to_date.isoformat(), 'days': r.days,
        'justification': r.justification,
        'raisedBy': r.raised_by_name, 'raisedById': r.raised_by_id,
        'status': r.status, 'statusLabel': r.get_status_display(),
        'stage': r.stage, 'stageLabel': dict(DeptRole.ROLES).get(r.stage, ''),
        'createdAt': r.created_at.isoformat(),
        'closedAt': r.closed_at.isoformat() if r.closed_at else None,
        'live': r.is_live(),
        'expired': r.is_expired(),
        'filledAt': r.filled_at.isoformat() if r.filled_at else None,
        'remindedAt': r.reminded_at.isoformat() if r.reminded_at else None,
        'waitingHours': _waiting_hours(r),
        'steps': [_step(s) for s in r.steps.all()],
    }
    if viewer:
        out['canAct'] = may_act(r, viewer) is not None
        out['canWithdraw'] = (r.raised_by_id == viewer.pk and r.status == Requisition.PENDING)
        out['canFill'] = _may_fill(r, viewer, rights)
        out['canRemind'] = _may_remind(r, viewer, rights) and not _nudged_recently(r)
    return out


# ---------------------------------------------------------------------------
# Me
# ---------------------------------------------------------------------------

class MeView(Scoped):
    """Everything the browser needs to draw the right screens for this person.

    Fetched once when the tool opens. Without it the front end would have to
    guess which tabs to show, and a guessed tab is a 403 the user reads as a
    broken page.
    """

    def get(self, request):
        user, rights, err = self.open(request)
        if err:
            return err
        scope_names = []
        if not rights.plant_wide() and rights.departments:
            scope_names = list(Department.objects.filter(pk__in=rights.departments)
                               .values_list('name', flat=True))
        rungs = [{'role': r.role, 'roleLabel': r.get_role_display(),
                  'department': r.department.name if r.department else 'Whole plant'}
                 for r in DeptRole.objects.filter(user=user).select_related('department')]
        return Response({
            'me': _person(user),
            'isSuperadmin': user.is_superadmin,
            **rights.as_json(),
            'scopeDepartments': sorted(scope_names),
            'rungs': rungs,
            'waitingOnMe': pending_for(user).count(),
            'myOpen': Requisition.objects.filter(raised_by=user,
                                                 status=Requisition.PENDING).count(),
            'fy': FY,
            'today': timezone.localdate().isoformat(),
        })


# ---------------------------------------------------------------------------
# The plan
# ---------------------------------------------------------------------------

def _overview_rows(rights, refresh=False):
    today = timezone.localdate()
    counts = roster.headcount(refresh=refresh)
    extra, pending, filled = {}, {}, {}
    live = (Requisition.objects.filter(status=Requisition.APPROVED,
                                       from_date__lte=today, to_date__gte=today)
            .values_list('department_id', 'count', 'filled'))
    for dept_id, n, got in live:
        extra[dept_id] = extra.get(dept_id, 0) + n
        filled[dept_id] = filled.get(dept_id, 0) + got
    for dept_id, n in (Requisition.objects.filter(status=Requisition.PENDING)
                       .values_list('department_id', 'count')):
        pending[dept_id] = pending.get(dept_id, 0) + n

    rows = []
    depts = rights.filter(Department.objects.filter(active=True), 'pk')
    for d in depts.prefetch_related('budget_lines'):
        lines = [b for b in d.budget_lines.all() if b.fy == FY]
        if not lines and not extra.get(d.pk) and not pending.get(d.pk):
            # A department with no budget row and nothing asked for is not
            # news; the Departments screen still lists it.
            continue
        sanctioned = sum(b.sanctioned for b in lines)
        approved_extra = extra.get(d.pk, 0)
        actual = counts['byDepartment'].get(d.pk, 0)
        rows.append({
            'id': d.pk, 'code': d.code, 'name': d.name, 'inHrms': d.in_hrms,
            'sanctioned': sanctioned,
            'approvedExtra': approved_extra,
            'effective': sanctioned + approved_extra,
            'actual': actual,
            # Positive = room to hire, negative = over the sanctioned number.
            'vacancies': sanctioned + approved_extra - actual,
            'pendingRequests': pending.get(d.pk, 0),
            'joinedAgainstRequests': filled.get(d.pk, 0),
            'fillRate': (round(100.0 * actual / (sanctioned + approved_extra))
                         if sanctioned + approved_extra else None),
            'onRoll': {
                'staff': sum(b.on_roll_staff for b in lines),
                'worker': sum(b.on_roll_worker for b in lines),
                'contractWorker': sum(b.contract_worker for b in lines),
                'contractStaff': sum(b.contract_staff for b in lines),
                'upcomingStaff': sum(b.upcoming_staff for b in lines),
            },
            'subDepartments': [{
                'id': b.pk, 'subDept': b.sub_dept, 'sanctioned': b.sanctioned,
                'onRollStaff': b.on_roll_staff, 'onRollWorker': b.on_roll_worker,
                'contractWorker': b.contract_worker, 'contractStaff': b.contract_staff,
                'upcomingStaff': b.upcoming_staff,
                'addsUp': b.adds_up, 'note': b.note,
            } for b in sorted(lines, key=lambda x: (x.sr_no or 0))],
        })
    return rows, counts, today


class OverviewView(Scoped):
    """Sanctioned, actual and approved-extra for every department in scope."""

    def get(self, request):
        user, rights, err = self.open(request, R.VIEW_PLAN)
        if err:
            return err
        rows, counts, today = _overview_rows(rights, request.GET.get('refresh') == '1')
        return Response({
            'fy': FY, 'today': today.isoformat(),
            'departments': rows,
            'totals': {
                'sanctioned': sum(r['sanctioned'] for r in rows),
                'approvedExtra': sum(r['approvedExtra'] for r in rows),
                'actual': sum(r['actual'] for r in rows),
                'vacancies': sum(r['vacancies'] for r in rows),
                'pendingRequests': sum(r['pendingRequests'] for r in rows),
                'departments': len(rows),
            },
            # Everything the actual column cannot account for, said out loud.
            # Only on a plant-wide scope: the unmatched list is every other
            # department's spelling, which is not a scoped person's business.
            'headcount': {
                'source': counts['source'], 'partial': counts['partial'],
                'total': counts['total'], 'matched': counts['matched'],
                'noDepartment': counts['noDepartment'],
                'unmatched': ([{'department': t, 'people': n} for t, n in counts['unmatched']]
                              if rights.plant_wide() else []),
            },
            'myPending': pending_for(user).count(),
            'scopeIsPlant': rights.plant_wide(),
        })


class DepartmentsView(Scoped):
    """The master list, for the pickers and the Departments screen."""

    def get(self, request):
        user, rights, err = self.open(request, R.VIEW_PLAN)
        if err:
            return err
        out = []
        for d in rights.filter(Department.objects.all(), 'pk').prefetch_related(
                'budget_lines', 'roles__user'):
            lines = [b for b in d.budget_lines.all() if b.fy == FY]
            out.append({
                'id': d.pk, 'code': d.code, 'name': d.name, 'roName': d.ro_name,
                'inHrms': d.in_hrms, 'active': d.active,
                'sanctioned': sum(b.sanctioned for b in lines),
                'subDepartments': [b.sub_dept for b in sorted(lines, key=lambda x: (x.sr_no or 0))],
                'rm': [_person(r.user) for r in d.roles.all() if r.role == DeptRole.RM],
                'hod': [_person(r.user) for r in d.roles.all() if r.role == DeptRole.HOD],
            })
        return Response({
            'fy': FY,
            'departments': out,
            'plantHead': [_person(u) for u in approvers(DeptRole.PLANT_HEAD)],
            'hr': [_person(u) for u in approvers(DeptRole.HR)],
            'canManageLadder': rights.may(R.MANAGE_LADDER),
            'canManageBudget': rights.may(R.MANAGE_BUDGET),
        })


class BudgetView(Scoped):
    """Change one signed budget row.

    The sanctioned figure is the signed sheet, so every change is logged with
    the old value beside the new one. It is a correction mechanism -- a
    transcription caught in March -- and not the way extra people are granted;
    that is what a requisition is for, and `effective_for` adds those on top
    without touching this number.
    """

    COLUMNS = ['on_roll_staff', 'on_roll_worker', 'contract_worker',
               'contract_staff', 'upcoming_staff', 'sanctioned']

    def post(self, request):
        user, rights, err = self.open(request, R.MANAGE_BUDGET)
        if err:
            return err
        line = (BudgetLine.objects.filter(pk=request.data.get('id'))
                .select_related('department').first())
        if not line:
            return _err('That budget row no longer exists.', http.HTTP_404_NOT_FOUND)
        if not rights.sees(line.department_id):
            return _err('That department is not in your scope.', http.HTTP_403_FORBIDDEN)
        why = str(request.data.get('reason') or '').strip()
        if len(why) < 5:
            return _err('Say why the signed figure is being changed — it is a signed sheet.')

        before = {c: getattr(line, c) for c in self.COLUMNS}
        for c in self.COLUMNS:
            if c in request.data or _camel(c) in request.data:
                raw = request.data.get(c, request.data.get(_camel(c)))
                try:
                    value = int(raw)
                except (TypeError, ValueError):
                    return _err(f'{_camel(c)} must be a whole number.')
                if value < 0:
                    return _err('A headcount cannot be negative.')
                setattr(line, c, value)
        after = {c: getattr(line, c) for c in self.COLUMNS}
        changed = {c: [before[c], after[c]] for c in self.COLUMNS if before[c] != after[c]}
        if not changed:
            return _err('Nothing was changed.')
        if 'note' in request.data:
            line.note = str(request.data.get('note') or '')[:300]
        line.save()
        log_activity(user, 'updated',
                     summary=f'Manpower budget {line.department.code} / {line.sub_dept} changed',
                     detail={'reason': why, 'changed': changed, 'fy': line.fy},
                     object_type='manpower_budget', request=request)
        return Response({'id': line.pk, 'changed': changed, 'addsUp': line.adds_up})


# ---------------------------------------------------------------------------
# The workforce
# ---------------------------------------------------------------------------

class WorkforceView(Scoped):
    """One row per employee in scope, with today's punch where allowed.

    Two rights, not one. `VIEW_PEOPLE` gets the roster -- name, department,
    designation, shift. `VIEW_ATTENDANCE` adds the punch times, who is late
    and who has not swiped in. A supervisor with only the first sees his
    line's list; the punch columns are not in the payload at all, rather
    than present and hidden by the browser.
    """

    def get(self, request):
        user, rights, err = self.open(request, R.VIEW_PEOPLE)
        if err:
            return err
        day = _date(request.GET.get('date')) or timezone.localdate()
        if day > timezone.localdate():
            return _err('That day has not happened yet.')
        board = workforce.board(day, refresh=request.GET.get('refresh') == '1')
        times = rights.may(R.VIEW_ATTENDANCE)

        people = board['people']
        if not rights.plant_wide():
            allowed = rights.departments or set()
            people = [p for p in people if p['departmentId'] in allowed]
        search = str(request.GET.get('search') or '').strip().lower()
        if search:
            people = [p for p in people
                      if search in p['name'].lower() or search in (p['code'] or '').lower()]
        try:
            want = int(request.GET.get('departmentId') or 0)
        except (TypeError, ValueError):
            want = 0
        if want:
            people = [p for p in people if p['departmentId'] == want]

        # The summary is computed over exactly the rows going back, so the
        # tiles always add up to the list underneath them.
        summary = workforce.summarise(people, board['hasShiftColumn']) if times else None
        return Response({
            'date': board['date'],
            'source': board['source'], 'partial': board['partial'],
            'hasShiftColumn': board['hasShiftColumn'],
            'canSeeTimes': times,
            'people': [self._row(p, times) for p in people[:2000]],
            'count': len(people),
            'summary': summary,
            'unmatched': ([{'department': t, 'people': n} for t, n in board['unmatched']]
                          if rights.plant_wide() else []),
        })

    @staticmethod
    def _row(p, times):
        out = {'code': p['code'], 'name': p['name'],
               'department': p['department'], 'departmentId': p['departmentId'],
               'departmentCode': p['departmentCode'],
               'designation': p['designation'], 'shift': p['shift'],
               'category': p['category']}
        if times:
            out.update({'inTime': p['inTime'], 'outTime': p['outTime'],
                        'shiftEnd': p['shiftEnd'], 'hours': p['hours'],
                        'present': p['present'], 'late': p['late'],
                        'lateAssumed': p['lateAssumed']})
        return out


# ---------------------------------------------------------------------------
# Analytics
# ---------------------------------------------------------------------------

class AnalyticsView(Scoped):
    """How the plan and the ladder are actually behaving.

    Three things, each of which somebody has asked a question about: where
    the biggest gaps are, how long each rung takes to decide, and how many
    requests end up approved. All of it over the departments in scope, so
    the figures match the lists elsewhere on the screen.
    """

    def get(self, request):
        user, rights, err = self.open(request, R.VIEW_ANALYTICS)
        if err:
            return err
        rows, counts, today = _overview_rows(rights)
        reqs = list(rights.filter(Requisition.objects.all())
                    .select_related('department').prefetch_related('steps'))

        funnel = {}
        for r in reqs:
            funnel[r.status] = funnel.get(r.status, 0) + 1

        # Turnaround per rung: from the moment the request reached that rung
        # to the moment it was decided. Measured from the step before it, not
        # from when the request was raised, or the last rung would always
        # look like the slow one.
        per_role, decided = {}, []
        for r in reqs:
            arrived = r.created_at
            for s in sorted(r.steps.all(), key=lambda s: s.order):
                if not s.decided_at:
                    continue
                if s.decision in (RequisitionStep.APPROVED, RequisitionStep.REJECTED):
                    hours = (s.decided_at - arrived).total_seconds() / 3600.0
                    per_role.setdefault(s.role, []).append(max(hours, 0))
                arrived = s.decided_at
            if r.status in (Requisition.APPROVED, Requisition.REJECTED) and r.closed_at:
                decided.append((r.closed_at - r.created_at).total_seconds() / 3600.0)

        months = {}
        for r in reqs:
            m = timezone.localtime(r.created_at).strftime('%Y-%m')
            bucket = months.setdefault(m, {'month': m, 'raised': 0, 'people': 0, 'approved': 0})
            bucket['raised'] += 1
            bucket['people'] += r.count
            if r.status == Requisition.APPROVED:
                bucket['approved'] += 1

        stuck = sorted([r for r in reqs if r.status == Requisition.PENDING],
                       key=lambda r: -(_waiting_hours(r) or 0))[:10]

        # How long the open ones have been open, in bands rather than an
        # average: one request parked for six weeks and nine decided the
        # same day average out to "about five days", which is a sentence
        # about nothing. The last band is the one anybody acts on.
        ageing = [{'slug': 'd0', 'label': 'Under 2 days', 'count': 0},
                  {'slug': 'd2', 'label': '2 to 7 days', 'count': 0},
                  {'slug': 'd7', 'label': '1 to 2 weeks', 'count': 0},
                  {'slug': 'd14', 'label': 'Over 2 weeks', 'count': 0}]
        for r in reqs:
            if r.status != Requisition.PENDING:
                continue
            days = (_waiting_hours(r) or 0) / 24.0
            idx = 0 if days < 2 else 1 if days < 7 else 2 if days < 14 else 3
            ageing[idx]['count'] += 1

        # An approval whose period has run out with people still unhired is
        # the one a department has to ask for again, and on a screen that
        # only knows the four statuses it reads exactly like a live one.
        expired = [r for r in reqs if r.is_expired(today)]
        # From the signature to somebody actually starting. Only requests
        # where HR has recorded a joiner can answer it, and a request with
        # nobody recorded is not a slow fill -- it is an unanswered question.
        fill_days = [(r.filled_at.date() - r.closed_at.date()).days
                     for r in reqs
                     if r.filled_at and r.closed_at and r.filled
                     and r.filled_at >= r.closed_at]
        short = sorted([r for r in rows if r['vacancies'] > 0],
                       key=lambda r: -r['vacancies'])[:10]
        over = sorted([r for r in rows if r['vacancies'] < 0],
                      key=lambda r: r['vacancies'])[:10]

        return Response({
            'fy': FY, 'today': today.isoformat(),
            'funnel': [{'status': v, 'label': l, 'count': funnel.get(v, 0)}
                       for v, l in Requisition.STATUSES],
            'turnaround': [
                {'role': role, 'label': dict(DeptRole.ROLES)[role],
                 'decisions': len(per_role.get(role, [])),
                 'averageHours': (round(sum(per_role[role]) / len(per_role[role]), 1)
                                  if per_role.get(role) else None)}
                for role in Requisition.LADDER],
            'endToEndHours': round(sum(decided) / len(decided), 1) if decided else None,
            'byMonth': [months[m] for m in sorted(months)][-12:],
            'stuck': [{'number': r.number, 'department': r.department.name,
                       'stage': dict(DeptRole.ROLES).get(r.stage, ''),
                       'count': r.count, 'hours': _waiting_hours(r)} for r in stuck],
            'shortest': [{'code': r['code'], 'name': r['name'], 'gap': r['vacancies'],
                          'sanctioned': r['sanctioned'], 'actual': r['actual']} for r in short],
            'over': [{'code': r['code'], 'name': r['name'], 'gap': r['vacancies'],
                      'sanctioned': r['sanctioned'], 'actual': r['actual']} for r in over],
            'peopleAsked': sum(r.count for r in reqs),
            'peopleApproved': sum(r.count for r in reqs if r.status == Requisition.APPROVED),
            'peopleJoined': sum(r.filled for r in reqs),
            'ageing': ageing,
            'expired': {
                'requests': len(expired),
                'people': sum(max(r.count - r.filled, 0) for r in expired),
            },
            'urgentPending': sum(1 for r in reqs if r.status == Requisition.PENDING
                                 and r.priority == Requisition.URGENT),
            'daysToFill': (round(sum(fill_days) / len(fill_days), 1) if fill_days else None),
            'fillsMeasured': len(fill_days),
            'headcountPartial': counts['partial'],
        })


class MovementView(Scoped):
    """Who joined, and how long people stay -- over the departments in scope.

    Behind the analytics right rather than the people right: it is counts
    per month and per tenure band, not a named list of who is on the floor.
    The recent-joiners list it carries is names and joining dates, which is
    the one thing on the celebrations card every employee already sees.
    """

    def get(self, request):
        user, rights, err = self.open(request, R.VIEW_ANALYTICS)
        if err:
            return err
        data = movement.read(refresh=request.GET.get('refresh') == '1')
        if rights.plant_wide():
            scope = None
        else:
            scope = sorted(rights.departments or [])
        out = movement.summarise(data, scope)
        out['scopeIsPlant'] = rights.plant_wide()
        # Only a plant-wide reader is shown the spellings nobody could be
        # filed under -- the same rule the Overview's unmatched list follows.
        out['unmatched'] = ([{'department': t, 'people': n} for t, n in data['unmatched']]
                            if rights.plant_wide() else [])
        return Response(out)


# ---------------------------------------------------------------------------
# Requisitions
# ---------------------------------------------------------------------------

class RequisitionsView(Scoped):
    """List what this person may see; raise a new request."""

    @staticmethod
    def _visible(user, rights):
        """In-scope departments, plus anything of their own, plus anything
        waiting on a rung they hold.

        The last two are additions and not exceptions: a person who moved
        department still raised the request, and a plant-wide approver is
        sent requests from departments that were never in their scope.
        """
        qs = Requisition.objects.select_related('department').prefetch_related('steps')
        if rights.plant_wide():
            return qs
        mine = Q(raised_by=user) | Q(pk__in=pending_for(user).values_list('pk', flat=True))
        if rights.departments:
            mine |= Q(department_id__in=sorted(rights.departments))
        return qs.filter(mine).distinct()

    def get(self, request):
        user, rights, err = self.open(request, R.VIEW_PLAN)
        if err:
            return err
        rows = self._visible(user, rights)
        state = request.GET.get('status') or ''
        if state in dict(Requisition.STATUSES):
            rows = rows.filter(status=state)
        elif state == 'expired':
            # Not a stored status and deliberately not one: expiry is a fact
            # about today's date, so it is asked as a date filter and never
            # written into a column something would have to come along and
            # change. Outstanding people only -- an approval that ran out
            # with everybody hired is a finished job, not a loose end.
            rows = rows.filter(status=Requisition.APPROVED,
                               to_date__lt=timezone.localdate()).exclude(
                                   filled__gte=models.F('count'))
        elif state == 'urgent':
            rows = rows.filter(priority=Requisition.URGENT, status=Requisition.PENDING)
        if request.GET.get('mine') == '1':
            rows = rows.filter(raised_by=user)
        if request.GET.get('waitingOnMe') == '1':
            rows = rows.filter(pk__in=pending_for(user).values_list('pk', flat=True))
        try:
            want = int(request.GET.get('departmentId') or 0)
        except (TypeError, ValueError):
            want = 0
        if want:
            rows = rows.filter(department_id=want)
        return Response({
            'requisitions': [_requisition(r, user, rights) for r in rows[:PAGE]],
            'myPending': pending_for(user).count(),
            'canRaise': rights.may(R.RAISE),
            'kinds': [{'value': v, 'label': l} for v, l in Requisition.KINDS],
            'shifts': [{'value': v, 'label': l} for v, l in Requisition.SHIFTS],
            'priorities': [{'value': v, 'label': l} for v, l in Requisition.PRIORITIES],
            'remindCooldownHours': REMIND_COOLDOWN_HOURS,
            'ladder': [{'role': r, 'label': dict(DeptRole.ROLES)[r]} for r in Requisition.LADDER],
        })

    def post(self, request):
        user, rights, err = self.open(request, R.RAISE)
        if err:
            return err
        data = request.data
        dept = Department.objects.filter(pk=data.get('departmentId'), active=True).first()
        if not dept:
            return _err('Pick a department.')
        if not rights.sees(dept.pk):
            return _err('You can only raise a request for a department in your scope.',
                        http.HTTP_403_FORBIDDEN)
        try:
            count = int(data.get('count') or 0)
        except (TypeError, ValueError):
            return _err('How many people are needed?')
        if count < 1:
            return _err('How many people are needed?')
        start_date, end_date = _date(data.get('fromDate')), _date(data.get('toDate'))
        if not start_date or not end_date:
            return _err('Give the dates it is needed from and to, as yyyy-mm-dd.')
        if end_date < start_date:
            return _err('The "to" date is before the "from" date.')
        if (end_date - start_date).days + 1 > MAX_DAYS:
            return _err('A request cannot cover more than a year.')
        why = str(data.get('justification') or '').strip()
        if len(why) < 10:
            return _err('Say why the extra people are needed — a line at least.')
        kind = (data.get('kind') if data.get('kind') in dict(Requisition.KINDS)
                else Requisition.ADDITIONAL)
        shift = data.get('shift') if data.get('shift') in dict(Requisition.SHIFTS) else 'any'
        priority = (data.get('priority') if data.get('priority') in dict(Requisition.PRIORITIES)
                    else Requisition.NORMAL)

        # A request nobody can approve is worse than a refused one: it sits
        # on the list looking live. Say so at the moment it would be raised.
        empty = [dict(DeptRole.ROLES)[role] for role in Requisition.LADDER
                 if not approvers(role, dept)]
        if empty:
            return _err('Nobody is set up to approve this yet — ' + ', '.join(empty)
                        + ' for ' + dept.name
                        + '. Ask an administrator to set the approvers first.')

        with transaction.atomic():
            req = Requisition.objects.create(
                number=next_number(), department=dept,
                sub_dept=str(data.get('subDept') or '').strip()[:120],
                kind=kind, count=count, shift=shift, priority=priority,
                from_date=start_date, to_date=end_date,
                justification=why[:MAX_JUSTIFICATION],
                raised_by=user, raised_by_name=user.name)
            start(req, user)
        log_activity(user, 'created',
                     summary=f'Manpower request {req.number}: {count} for {dept.name}',
                     detail={'number': req.number, 'department': dept.code, 'count': count,
                             'from': start_date.isoformat(), 'to': end_date.isoformat(),
                             'shift': shift, 'priority': priority},
                     object_type='manpower_requisition', request=request)
        req.refresh_from_db()
        # After the commit and the log, never before: a mail about a request
        # that then failed to save is worse than no mail.
        notify.raised(req, user)
        return Response(_requisition(req, user, rights), status=http.HTTP_201_CREATED)


class RequisitionActView(Scoped):
    """Approve or reject the rung this person holds."""

    def post(self, request, pk):
        user, rights, err = self.open(request)
        if err:
            return err
        req = Requisition.objects.filter(pk=pk).select_related('department').first()
        if not req:
            return _err('That request no longer exists.', http.HTTP_404_NOT_FOUND)
        step = may_act(req, user)
        if not step:
            return _err('This request is not waiting on you.', http.HTTP_403_FORBIDDEN)
        decision = request.data.get('decision')
        if decision not in (RequisitionStep.APPROVED, RequisitionStep.REJECTED):
            return _err('Approve or reject?')
        note = str(request.data.get('note') or '').strip()[:600]
        if decision == RequisitionStep.REJECTED and len(note) < 3:
            return _err('Say why it is being rejected — the person who raised it will read it.')

        with transaction.atomic():
            step.decision = decision
            step.by, step.by_name = user, user.name
            step.note, step.decided_at = note, timezone.now()
            step.save(update_fields=['decision', 'by', 'by_name', 'note', 'decided_at'])
            settle(req)
        log_activity(user, 'updated',
                     summary=f'Manpower request {req.number} {decision} at {step.get_role_display()}',
                     detail={'number': req.number, 'role': step.role, 'decision': decision,
                             'status': req.status}, object_type='manpower_requisition',
                     request=request)
        notify.decided(req, step, user)
        return Response(_requisition(req, user, rights))


class RequisitionWithdrawView(Scoped):
    """The person who raised it takes it back."""

    def post(self, request, pk):
        user, rights, err = self.open(request)
        if err:
            return err
        req = Requisition.objects.filter(pk=pk).select_related('department').first()
        if not req:
            return _err('That request no longer exists.', http.HTTP_404_NOT_FOUND)
        if req.raised_by_id != user.pk:
            return _err('Only the person who raised it can withdraw it.', http.HTTP_403_FORBIDDEN)
        if req.status != Requisition.PENDING:
            return _err('It has already been decided.')
        # Read before it is cleared: the people to tell are the ones who
        # were holding it, and `stage` is about to be emptied.
        was_with = req.stage
        req.status, req.stage = Requisition.WITHDRAWN, ''
        req.closed_at = timezone.now()
        req.save(update_fields=['status', 'stage', 'closed_at', 'updated_at'])
        log_activity(user, 'updated', summary=f'Manpower request {req.number} withdrawn',
                     detail={'number': req.number}, object_type='manpower_requisition',
                     request=request)
        notify.withdrawn(req, was_with, user)
        return Response(_requisition(req, user, rights))


class RequisitionRemindView(Scoped):
    """Nudge whoever is holding this request.

    The honest reason this exists: the ladder has four rungs and a request
    that reaches a rung on a Friday can sit there until somebody asks. The
    tool already measures that on the Analytics screen; this is the part
    that does something about it, without turning into a scheduled nag --
    one person asks, once, and the mail says who asked.
    """

    def post(self, request, pk):
        user, rights, err = self.open(request)
        if err:
            return err
        req = Requisition.objects.filter(pk=pk).select_related('department').first()
        if not req:
            return _err('That request no longer exists.', http.HTTP_404_NOT_FOUND)
        if req.status != Requisition.PENDING:
            return _err('It has already been decided, so there is nobody to remind.')
        if not _may_remind(req, user, rights):
            return _err('Only the person who raised it, or HR, can send a reminder.',
                        http.HTTP_403_FORBIDDEN)
        if _nudged_recently(req):
            return _err(f'A reminder was already sent for {req.number}. '
                        f'It can be sent again after {REMIND_COOLDOWN_HOURS} hours.')
        holders = [u for u in approvers(req.stage, req.department) if u.pk != user.pk]
        if not holders:
            return _err(f'Nobody holds the {dict(DeptRole.ROLES).get(req.stage, "rung")} '
                        f'for {req.department.name}, so the request is stuck rather than '
                        'waiting. An administrator has to name somebody under Setup.')
        req.reminded_at = timezone.now()
        req.save(update_fields=['reminded_at', 'updated_at'])
        notify.reminded(req, user)
        log_activity(user, 'updated', summary=f'Manpower request {req.number}: reminder sent',
                     detail={'number': req.number, 'role': req.stage,
                             'people': [u.name for u in holders]},
                     object_type='manpower_requisition', request=request)
        return Response({'ok': True, 'reminded': [u.name for u in holders],
                         'requisition': _requisition(req, user, rights)})


class RequisitionFillView(Scoped):
    """HR records how many of the approved people have actually joined.

    Capped at the approved count: an approval for four people cannot be used
    to put five on the roll, which is the whole reason the sanctioned figure
    is worth keeping.
    """

    def post(self, request, pk):
        user, rights, err = self.open(request)
        if err:
            return err
        req = Requisition.objects.filter(pk=pk).select_related('department').first()
        if not req:
            return _err('That request no longer exists.', http.HTTP_404_NOT_FOUND)
        if not _may_fill(req, user, rights):
            return _err('Only HR records who has joined against an approved request.',
                        http.HTTP_403_FORBIDDEN)
        try:
            filled = int(request.data.get('filled'))
        except (TypeError, ValueError):
            return _err('How many have joined?')
        if filled < 0:
            return _err('How many have joined?')
        if filled > req.count:
            return _err(f'{req.number} was approved for {req.count}. '
                        f'Raise another request rather than recording more than that.')
        was, req.filled = req.filled, filled
        # Dated only when somebody has actually joined. Recording nil is a
        # correction, and stamping it would date the hire to the day the
        # mistake was fixed.
        req.filled_at = timezone.now() if filled else None
        req.save(update_fields=['filled', 'filled_at', 'updated_at'])
        log_activity(user, 'updated', summary=f'Manpower request {req.number}: {filled} joined',
                     detail={'number': req.number, 'was': was, 'now': filled},
                     object_type='manpower_requisition', request=request)
        if filled != was:
            notify.filled(req, was, filled, user)
        return Response(_requisition(req, user, rights))


# ---------------------------------------------------------------------------
# The masters
# ---------------------------------------------------------------------------

class RolesView(Scoped):
    """Who approves for whom. The approval ladder itself."""

    def get(self, request):
        user, rights, err = self.open(request)
        if err:
            return err
        return Response({'roles': self._list(), 'canManage': rights.may(R.MANAGE_LADDER),
                         'roleChoices': [{'value': v, 'label': l} for v, l in DeptRole.ROLES],
                         'plantWide': list(DeptRole.PLANT_WIDE)})

    @staticmethod
    def _list():
        return [{'id': r.pk, 'role': r.role, 'roleLabel': r.get_role_display(),
                 'departmentId': r.department_id,
                 'department': r.department.name if r.department else '',
                 'user': _person(r.user)}
                for r in DeptRole.objects.select_related('user', 'department')]

    def post(self, request):
        user, rights, err = self.open(request, R.MANAGE_LADDER)
        if err:
            return err
        role = request.data.get('role')
        if role not in dict(DeptRole.ROLES):
            return _err('Pick a role.')
        dept = None
        if role not in DeptRole.PLANT_WIDE:
            dept = Department.objects.filter(pk=request.data.get('departmentId')).first()
            if not dept:
                return _err('Reporting Manager and HOD are set per department — pick one.')
        who = PortalUser.objects.filter(pk=request.data.get('userId'), is_active=True).first()
        if not who:
            return _err('Pick somebody from the directory.')
        if not who.can_open(AppKey.MANPOWER_PLAN):
            # An approver who cannot open the tool can never approve. Grant
            # it here rather than leaving a request stuck on a rung whose
            # holder gets "you do not have access" when they click the link.
            who.app_access = [*(who.app_access or []), AppKey.MANPOWER_PLAN]
            who.save(update_fields=['app_access'])
            log_activity(user, 'updated', who,
                         summary=f'Manpower Planning granted to {who.name} (named as an approver)',
                         object_type='portal_user', request=request)
        row, made = DeptRole.objects.get_or_create(role=role, department=dept, user=who,
                                                   defaults={'added_by': user.name})
        if made:
            log_activity(user, 'created',
                         summary=f'Manpower approver: {who.name} as {row.get_role_display()}'
                                 + (f' for {dept.name}' if dept else ''),
                         object_type='manpower_role', request=request)
        return Response({'roles': self._list()},
                        status=http.HTTP_201_CREATED if made else http.HTTP_200_OK)

    def delete(self, request):
        user, rights, err = self.open(request, R.MANAGE_LADDER)
        if err:
            return err
        row = DeptRole.objects.filter(pk=request.data.get('id')).select_related('user').first()
        if not row:
            return Response({'roles': self._list()})
        # Taking away the last holder of a rung strands every request on it.
        others = DeptRole.objects.filter(role=row.role, department=row.department).exclude(pk=row.pk)
        stuck = Requisition.objects.filter(status=Requisition.PENDING, stage=row.role)
        if row.department:
            stuck = stuck.filter(department=row.department)
        if not others.exists() and stuck.exists():
            return _err(f'{stuck.count()} request(s) are waiting at this rung and '
                        f'{row.user.name} is the only person who can act on them. '
                        f'Name somebody else first.')
        name, label = row.user.name, row.get_role_display()
        row.delete()
        log_activity(user, 'deleted', summary=f'Manpower approver removed: {name} as {label}',
                     object_type='manpower_role', request=request)
        return Response({'roles': self._list()})


class AccessView(Scoped):
    """What each person may do inside the tool.

    Only an administrator reaches the write side. The read side is open to
    anybody with the tool, deliberately: a supervisor who can see that he is
    a Supervisor over Production stops asking IT why a tab is missing.
    """

    def get(self, request):
        user, rights, err = self.open(request)
        if err:
            return err
        mine = rights.may(R.MANAGE_ACCESS)
        return Response({
            'canManage': mine,
            'levels': [{'value': v, 'label': l,
                        'rights': sorted(R.LEVEL_RIGHTS.get(v, set()))}
                       for v, l in Access.LEVELS],
            'scopes': [{'value': v, 'label': l} for v, l in Access.SCOPES],
            'allRights': [{'value': r, 'label': R.LABELS[r]} for r in R.ALL_RIGHTS],
            'rows': self._list() if mine else [],
            'defaults': {'level': R.DEFAULT_LEVEL, 'scope': R.DEFAULT_SCOPE,
                         'rights': sorted(R.LEVEL_RIGHTS[R.DEFAULT_LEVEL])},
            'me': rights.as_json(),
        })

    @staticmethod
    def _list():
        out = []
        for a in Access.objects.select_related('user').prefetch_related('departments'):
            effective = R.rights_for(a.user)
            out.append({
                'id': a.pk, 'user': _person(a.user),
                'level': a.level, 'levelLabel': a.get_level_display(),
                'scope': a.scope, 'scopeLabel': a.get_scope_display(),
                'departments': [{'id': d.pk, 'name': d.name} for d in a.departments.all()],
                'overrides': a.overrides or {},
                'note': a.note, 'updatedBy': a.updated_by,
                'updatedAt': a.updated_at.isoformat(),
                # What the row actually works out to, ladder rungs included.
                'effectiveRights': sorted(effective.granted),
                'effectivePlantWide': effective.plant_wide(),
            })
        return out

    def post(self, request):
        user, rights, err = self.open(request, R.MANAGE_ACCESS)
        if err:
            return err
        who = PortalUser.objects.filter(pk=request.data.get('userId'), is_active=True).first()
        if not who:
            return _err('Pick somebody from the directory.')
        level = request.data.get('level')
        if level not in dict(Access.LEVELS):
            return _err('Pick a level.')
        scope = request.data.get('scope')
        if scope not in dict(Access.SCOPES):
            return _err('Pick how much of the plant they see.')
        if who.pk == user.pk and level != Access.ADMIN:
            # Demoting yourself out of MANAGE_ACCESS locks the screen you are
            # standing on. Super admins keep their rights whatever this row
            # says, so this only ever bites a delegated administrator.
            return _err('You cannot take your own administrator level away here. '
                        'Ask another administrator to do it.')
        overrides = request.data.get('overrides') or {}
        if not isinstance(overrides, dict):
            return _err('Overrides must be a set of rights.')
        clean = {k: bool(v) for k, v in overrides.items() if k in R.ALL_RIGHTS}

        with transaction.atomic():
            row, made = Access.objects.update_or_create(
                user=who,
                defaults={'level': level, 'scope': scope, 'overrides': clean,
                          'note': str(request.data.get('note') or '')[:300],
                          'updated_by': user.name})
            if scope == Access.LISTED:
                ids = request.data.get('departmentIds') or []
                row.departments.set(Department.objects.filter(pk__in=ids))
            else:
                row.departments.clear()
            if not who.can_open(AppKey.MANPOWER_PLAN):
                # Rights without the tool itself is a row nobody can use.
                who.app_access = [*(who.app_access or []), AppKey.MANPOWER_PLAN]
                who.save(update_fields=['app_access'])
        log_activity(user, 'created' if made else 'updated', who,
                     summary=f'Manpower Planning access for {who.name}: '
                             f'{row.get_level_display()} / {row.get_scope_display()}',
                     detail={'level': level, 'scope': scope, 'overrides': clean},
                     object_type='manpower_access', request=request)
        return Response({'rows': self._list()},
                        status=http.HTTP_201_CREATED if made else http.HTTP_200_OK)

    def delete(self, request):
        user, rights, err = self.open(request, R.MANAGE_ACCESS)
        if err:
            return err
        row = Access.objects.filter(pk=request.data.get('id')).select_related('user').first()
        if not row:
            return Response({'rows': self._list()})
        if row.user_id == user.pk:
            return _err('You cannot remove your own access row.')
        name = row.user.name
        row.delete()
        log_activity(user, 'deleted',
                     summary=f'Manpower Planning access removed for {name} '
                             f'(back to viewer of their own department)',
                     object_type='manpower_access', request=request)
        return Response({'rows': self._list()})


class PeopleView(Scoped):
    """The directory, for the approver and access pickers."""

    def get(self, request):
        user, rights, err = self.open(request)
        if err:
            return err
        if not (rights.may(R.MANAGE_LADDER) or rights.may(R.MANAGE_ACCESS)):
            return _err('Only an administrator can set the approvers.', http.HTTP_403_FORBIDDEN)
        search = str(request.GET.get('search') or '').strip()
        rows = PortalUser.objects.filter(is_active=True)
        if search:
            rows = rows.filter(Q(name__icontains=search) | Q(employee_code__icontains=search)
                               | Q(department__icontains=search))
        return Response([_person(u) for u in rows.order_by('name')[:50]])


class ExportView(Scoped):
    """The figures as a CSV, over the departments in scope.

    Scoped like every other read, so an export is never the way round the
    rights -- the commonest hole in a tool that has a download button.
    """

    def get(self, request):
        user, rights, err = self.open(request, R.EXPORT)
        if err:
            return err
        what = request.GET.get('what') or 'plan'
        # The export right says a download may happen; it does not widen what
        # may be in it. A board of named people needs the people right, and
        # the punch columns need the attendance right on top of that -- the
        # same two questions the Workforce screen asks.
        if what == 'workforce' and not rights.may(R.VIEW_PEOPLE):
            return _err(R.deny(R.VIEW_PEOPLE), http.HTTP_403_FORBIDDEN)
        today = timezone.localdate()
        response = HttpResponse(content_type='text/csv; charset=utf-8')
        name = f'manpower-{what}-{today.isoformat()}.csv'
        response['Content-Disposition'] = f'attachment; filename="{name}"'
        # Excel on Windows decodes a CSV as Windows-1252 unless the file
        # starts with a UTF-8 BOM -- the charset above is advisory and it
        # ignores it. Without this an em-dash arrives as a three-character
        # mess down whole columns, which is how the attendance exports were
        # fixed and is worth doing the same way here.
        response.write('\ufeff')
        writer = csv.writer(response)

        if what == 'requests':
            writer.writerow(['Number', 'Department', 'Sub-department', 'Kind', 'People',
                             'Shift', 'From', 'To', 'Status', 'Waiting on', 'Joined',
                             'Raised by', 'Raised on', 'Justification'])
            for r in RequisitionsView._visible(user, rights).order_by('number'):
                writer.writerow([r.number, r.department.name, r.sub_dept, r.get_kind_display(),
                                 r.count, r.get_shift_display(), r.from_date, r.to_date,
                                 r.get_status_display(), dict(DeptRole.ROLES).get(r.stage, ''),
                                 r.filled, r.raised_by_name,
                                 r.created_at.date(), r.justification])
        elif what == 'workforce':
            day = _date(request.GET.get('date')) or today
            board = workforce.board(day)
            times = rights.may(R.VIEW_ATTENDANCE)
            people = board['people']
            if not rights.plant_wide():
                allowed = rights.departments or set()
                people = [p for p in people if p['departmentId'] in allowed]
            head = ['Employee code', 'Name', 'Department', 'Designation', 'Shift']
            if times:
                head += ['In', 'Out', 'Hours', 'Late']
            writer.writerow(head)
            for p in people:
                row = [p['code'], p['name'], p['department'], p['designation'], p['shift']]
                if times:
                    # Blank where there is nothing, never an em-dash: a dash
                    # is text sitting in a numeric column and SUM over it
                    # answers #VALUE!. Same rule as the attendance exports.
                    row += [p['inTime'] or '', p['outTime'] or '',
                            p['hours'] if p['hours'] is not None else '',
                            'Yes' if p['late'] else '']
                writer.writerow(row)
        else:
            rows, _counts, _today = _overview_rows(rights)
            writer.writerow(['Code', 'Department', 'Sub-department', 'On-roll staff',
                             'On-roll worker', 'Contract worker', 'Contract staff',
                             'Upcoming staff', 'Sanctioned'])
            for row in rows:
                for sub in row['subDepartments']:
                    writer.writerow([row['code'], row['name'], sub['subDept'],
                                     sub['onRollStaff'], sub['onRollWorker'],
                                     sub['contractWorker'], sub['contractStaff'],
                                     sub['upcomingStaff'], sub['sanctioned']])
        log_activity(user, 'viewed', summary=f'Manpower Planning export ({what})',
                     object_type='manpower_export', request=request)
        return response


class RosterView(Scoped):
    """Who the signed headcount is made of, by name, against today's punches.

    `/overview/` answers how many people a department is *allowed*; this
    answers which people those are and which of them swiped in. It needs
    `VIEW_PEOPLE`, because that is the right that governs a named list --
    the same right the workforce board asks for.

    The punch times are **not** gated on `VIEW_ATTENDANCE` here, unlike the
    board: this returns a present/absent fact for the day, not a clock time
    against a shift. Where the feed could not be read every `present` is
    `None` and `punchFeedPartial` is true, and the screen says so rather
    than drawing four hundred absentees.
    """

    def get(self, request):
        user, rights, err = self.open(request, R.VIEW_PEOPLE)
        if err:
            return err
        dept_ids = None if rights.departments is None else sorted(rights.departments)
        data = people.summarise(
            fy=FY, department_ids=dept_ids,
            refresh=request.GET.get('refresh') in ('1', 'true', 'yes'))
        # Only an administrator is shown the sheet-vs-directory disagreements:
        # it is a data-quality list for whoever fixes HRMS, not something a
        # supervisor can act on.
        if rights.may(R.MANAGE_BUDGET):
            data['conflicts'] = people.conflicts(fy=FY)
        return Response(data)
