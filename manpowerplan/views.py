"""Manpower Planning API.

    GET   /api/manpowerplan/overview/            budget vs actual vs approved extras, per department
    GET   /api/manpowerplan/requisitions/        the requests this person may see
    POST  /api/manpowerplan/requisitions/        raise one
    POST  /api/manpowerplan/requisitions/<id>/act/      approve or reject the rung I hold
    POST  /api/manpowerplan/requisitions/<id>/withdraw/ the raiser takes it back
    GET   /api/manpowerplan/departments/         the master, with its budget rows
    GET/POST/DELETE /api/manpowerplan/roles/     who approves for whom (super admin)
    GET   /api/manpowerplan/people/?search=      directory, for picking an approver

Every endpoint is behind `AppKey.MANPOWER_PLAN`. Who may *do* what is then a
second question answered per request, never by the grant:

- **Anyone granted the tool may see the overview and raise a request for their
  own department.** The budget is a plan, not a secret, and a supervisor who
  cannot see the sanctioned number cannot tell whether they need to ask.
- **Only the holder of the current rung may approve it** (`models.may_act`).
  A super admin is deliberately excluded: approving headcount is a
  line-management act and the intranet's administrator is not in that line.
- **Only a super admin edits the masters** — the department list, the budget
  and who holds which role. Those are the signed sheet and the org chart.
"""
import re

from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework import status as http
from rest_framework.response import Response

from accounts.auth import PortalScopedAPIView, require_app
from accounts.models import AppKey, PortalUser
from accounts.moderation import log_activity

from . import roster
from .models import (FY, BudgetLine, Department, DeptRole, Requisition, RequisitionStep,
                     approvers, may_act, next_number, settle, start)

MAX_JUSTIFICATION = 2000
MAX_DAYS = 366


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


def _step(s):
    return {'order': s.order, 'role': s.role, 'roleLabel': s.get_role_display(),
            'decision': s.decision, 'by': s.by_name, 'note': s.note,
            'at': s.decided_at.isoformat() if s.decided_at else None}


def _requisition(r, viewer=None):
    out = {
        'id': r.pk, 'number': r.number,
        'department': r.department.name, 'departmentCode': r.department.code,
        'departmentId': r.department_id, 'subDept': r.sub_dept,
        'kind': r.kind, 'kindLabel': r.get_kind_display(), 'count': r.count,
        'fromDate': r.from_date.isoformat(), 'toDate': r.to_date.isoformat(), 'days': r.days,
        'justification': r.justification,
        'raisedBy': r.raised_by_name, 'raisedById': r.raised_by_id,
        'status': r.status, 'statusLabel': r.get_status_display(),
        'stage': r.stage, 'stageLabel': dict(DeptRole.ROLES).get(r.stage, ''),
        'createdAt': r.created_at.isoformat(),
        'closedAt': r.closed_at.isoformat() if r.closed_at else None,
        'live': r.is_live(),
        'steps': [_step(s) for s in r.steps.all()],
    }
    if viewer:
        out['canAct'] = may_act(r, viewer) is not None
        out['canWithdraw'] = (r.raised_by_id == viewer.pk and r.status == Requisition.PENDING)
    return out


class OverviewView(PortalScopedAPIView):
    """Sanctioned, actual and approved-extra for every department."""

    def get(self, request):
        user, err = require_app(request, AppKey.MANPOWER_PLAN)
        if err:
            return err
        today = timezone.localdate()
        counts = roster.headcount(refresh=request.GET.get('refresh') == '1')
        live = (Requisition.objects.filter(status=Requisition.APPROVED,
                                           from_date__lte=today, to_date__gte=today)
                .values_list('department_id', 'count'))
        extra = {}
        for dept_id, n in live:
            extra[dept_id] = extra.get(dept_id, 0) + n

        rows, pending = [], {}
        for dept_id, n in (Requisition.objects.filter(status=Requisition.PENDING)
                           .values_list('department_id', 'count')):
            pending[dept_id] = pending.get(dept_id, 0) + n

        for d in Department.objects.filter(active=True).prefetch_related('budget_lines'):
            lines = [b for b in d.budget_lines.all() if b.fy == FY]
            if not lines and not extra.get(d.pk) and not pending.get(d.pk):
                # A department with no budget row and nothing asked for is
                # not news; the Departments screen still lists it.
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
                # Positive = room to hire, negative = over the sanctioned
                # number. Named for what it is, not "variance".
                'vacancies': sanctioned + approved_extra - actual,
                'pendingRequests': pending.get(d.pk, 0),
                'subDepartments': [{
                    'subDept': b.sub_dept, 'sanctioned': b.sanctioned,
                    'onRollStaff': b.on_roll_staff, 'onRollWorker': b.on_roll_worker,
                    'contractWorker': b.contract_worker, 'contractStaff': b.contract_staff,
                    'upcomingStaff': b.upcoming_staff,
                    'addsUp': b.adds_up, 'note': b.note,
                } for b in sorted(lines, key=lambda x: (x.sr_no or 0))],
            })

        return Response({
            'fy': FY, 'today': today.isoformat(),
            'departments': rows,
            'totals': {
                'sanctioned': sum(r['sanctioned'] for r in rows),
                'approvedExtra': sum(r['approvedExtra'] for r in rows),
                'actual': sum(r['actual'] for r in rows),
                'vacancies': sum(r['vacancies'] for r in rows),
            },
            # Everything the actual column cannot account for, said out loud.
            'headcount': {
                'source': counts['source'], 'partial': counts['partial'],
                'total': counts['total'], 'matched': counts['matched'],
                'noDepartment': counts['noDepartment'],
                'unmatched': [{'department': t, 'people': n} for t, n in counts['unmatched']],
            },
            'myPending': RequisitionsView._pending_count(user),
        })


class DepartmentsView(PortalScopedAPIView):
    """The master list, for the pickers and the Departments screen."""

    def get(self, request):
        user, err = require_app(request, AppKey.MANPOWER_PLAN)
        if err:
            return err
        out = []
        for d in Department.objects.prefetch_related('budget_lines', 'roles__user'):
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
            'canManage': user.is_superadmin,
        })


class RequisitionsView(PortalScopedAPIView):
    """List what this person may see; raise a new request."""

    @staticmethod
    def _pending_count(user):
        from .models import pending_for
        return pending_for(user).count()

    @staticmethod
    def _visible(user):
        """Mine, my department's, and anything waiting on a rung I hold.

        A super admin sees everything: they cannot approve, but somebody has
        to be able to answer "where has this got stuck".
        """
        qs = Requisition.objects.select_related('department').prefetch_related('steps')
        if user.is_superadmin:
            return qs
        from .models import pending_for
        mine = Q(raised_by=user)
        roles = DeptRole.objects.filter(user=user).values_list('department_id', flat=True)
        depts = [d for d in roles if d]
        if depts:
            mine |= Q(department_id__in=depts)
        mine |= Q(pk__in=pending_for(user).values_list('pk', flat=True))
        return qs.filter(mine).distinct()

    def get(self, request):
        user, err = require_app(request, AppKey.MANPOWER_PLAN)
        if err:
            return err
        rows = self._visible(user)
        state = request.GET.get('status') or ''
        if state in dict(Requisition.STATUSES):
            rows = rows.filter(status=state)
        if request.GET.get('mine') == '1':
            rows = rows.filter(raised_by=user)
        if request.GET.get('waitingOnMe') == '1':
            from .models import pending_for
            rows = rows.filter(pk__in=pending_for(user).values_list('pk', flat=True))
        return Response({
            'requisitions': [_requisition(r, user) for r in rows[:500]],
            'myPending': self._pending_count(user),
            'kinds': [{'value': v, 'label': l} for v, l in Requisition.KINDS],
            'ladder': [{'role': r, 'label': dict(DeptRole.ROLES)[r]} for r in Requisition.LADDER],
        })

    def post(self, request):
        user, err = require_app(request, AppKey.MANPOWER_PLAN)
        if err:
            return err
        data = request.data
        dept = Department.objects.filter(pk=data.get('departmentId'), active=True).first()
        if not dept:
            return _err('Pick a department.')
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
        kind = data.get('kind') if data.get('kind') in dict(Requisition.KINDS) else Requisition.ADDITIONAL

        # A request nobody can approve is worse than a refused one: it sits
        # on the list looking live. Say so at the moment it would be raised.
        empty = [dict(DeptRole.ROLES)[role] for role in Requisition.LADDER
                 if not approvers(role, dept)
                 and not (user and any(u.pk == user.pk for u in approvers(role, dept)))]
        if empty:
            return _err('Nobody is set up to approve this yet — ' + ', '.join(empty)
                        + ' for ' + dept.name
                        + '. Ask an administrator to set the approvers first.')

        with transaction.atomic():
            req = Requisition.objects.create(
                number=next_number(), department=dept,
                sub_dept=str(data.get('subDept') or '').strip()[:120],
                kind=kind, count=count, from_date=start_date, to_date=end_date,
                justification=why[:MAX_JUSTIFICATION],
                raised_by=user, raised_by_name=user.name)
            start(req, user)
        log_activity(user, 'created', summary=f'Manpower request {req.number}: {count} for {dept.name}',
                     detail={'number': req.number, 'department': dept.code, 'count': count,
                             'from': start_date.isoformat(), 'to': end_date.isoformat()},
                     object_type='manpower_requisition', request=request)
        req.refresh_from_db()
        return Response(_requisition(req, user), status=http.HTTP_201_CREATED)


class RequisitionActView(PortalScopedAPIView):
    """Approve or reject the rung this person holds."""

    def post(self, request, pk):
        user, err = require_app(request, AppKey.MANPOWER_PLAN)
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
        return Response(_requisition(req, user))


class RequisitionWithdrawView(PortalScopedAPIView):
    """The person who raised it takes it back."""

    def post(self, request, pk):
        user, err = require_app(request, AppKey.MANPOWER_PLAN)
        if err:
            return err
        req = Requisition.objects.filter(pk=pk).select_related('department').first()
        if not req:
            return _err('That request no longer exists.', http.HTTP_404_NOT_FOUND)
        if req.raised_by_id != user.pk:
            return _err('Only the person who raised it can withdraw it.', http.HTTP_403_FORBIDDEN)
        if req.status != Requisition.PENDING:
            return _err('It has already been decided.')
        req.status, req.stage = Requisition.WITHDRAWN, ''
        req.closed_at = timezone.now()
        req.save(update_fields=['status', 'stage', 'closed_at', 'updated_at'])
        log_activity(user, 'updated', summary=f'Manpower request {req.number} withdrawn',
                     detail={'number': req.number}, object_type='manpower_requisition',
                     request=request)
        return Response(_requisition(req, user))


class RolesView(PortalScopedAPIView):
    """Who approves for whom. Super admin only — this is the approval ladder."""

    def _guard(self, request):
        user, err = require_app(request, AppKey.MANPOWER_PLAN)
        if err:
            return None, err
        if not user.is_superadmin:
            return None, _err('Only an administrator can set the approvers.',
                              http.HTTP_403_FORBIDDEN)
        return user, None

    def get(self, request):
        user, err = require_app(request, AppKey.MANPOWER_PLAN)
        if err:
            return err
        return Response({'roles': self._list(), 'canManage': user.is_superadmin,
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
        user, err = self._guard(request)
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
        return Response({'roles': self._list()}, status=http.HTTP_201_CREATED if made else http.HTTP_200_OK)

    def delete(self, request):
        user, err = self._guard(request)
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


class PeopleView(PortalScopedAPIView):
    """The directory, for picking an approver. Super admin only — it is the
    only screen that needs it, and a people search is not part of this tool."""

    def get(self, request):
        user, err = require_app(request, AppKey.MANPOWER_PLAN)
        if err:
            return err
        if not user.is_superadmin:
            return _err('Only an administrator can set the approvers.', http.HTTP_403_FORBIDDEN)
        search = str(request.GET.get('search') or '').strip()
        rows = PortalUser.objects.filter(is_active=True)
        if search:
            rows = rows.filter(Q(name__icontains=search) | Q(employee_code__icontains=search)
                               | Q(department__icontains=search))
        return Response([_person(u) for u in rows.order_by('name')[:50]])
