"""Manpower Planning: the sanctioned headcount, and requests to go past it.

Three things live here, and the order matters because each rests on the one
before it.

1. **The masters.** `Department` is the plant's own department list, codes and
   all, as HRMS holds it (ACC, PRD, QUA ...). It is not derived from anything:
   HRMS is where a department is created, and a code typed twice here would
   quietly split a department's headcount in two.

2. **The budget.** `BudgetLine` is one row of the signed Manpower Budget --
   a department's sub-department, with the five kinds of person counted
   separately and a sanctioned total. The 2026-27 sheet is seeded in
   migration 0002 exactly as it was signed, including the two rows whose
   printed figures disagree with a handwritten amendment (see that file).

3. **The requests.** A `Requisition` asks for people *above* the sanctioned
   number, for a period, with a justification, and climbs a fixed ladder:
   Reporting Manager -> HOD -> Plant Head -> HR. Each rung is a
   `RequisitionStep` row, written when the request is raised, so the whole
   ladder is visible from the first moment rather than appearing one rung at
   a time.

**The sanctioned number is never edited by an approval.** A department's
effective headcount today is its budget plus whatever approved requests cover
today, computed when asked (`effective_for`). Writing the extra people back
into `BudgetLine` would destroy the thing the budget is for: the signed
figure, which must still read 367 in March whatever happened in between. It
would also make a request impossible to withdraw or expire.
"""
from datetime import date

from django.db import models
from django.utils import timezone

FY = '2026-27'


class Department(models.Model):
    """A department as HRMS lists it. `code` is HRMS's own, and is the join."""
    code = models.CharField(max_length=20, unique=True)
    name = models.CharField(max_length=120)
    # The Reporting Officer HRMS names against the department. Kept as text,
    # because HRMS gives a name and not an employee code, and a name resolved
    # to the wrong account would route approvals to the wrong person.
    ro_name = models.CharField(max_length=200, blank=True)
    # Other spellings of this department that turn up in the directory, so a
    # person filed under "Filling & Packaging" still counts against FLPCK.
    aliases = models.JSONField(default=list, blank=True)
    in_hrms = models.BooleanField(default=True)
    active = models.BooleanField(default=True)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return f'{self.code} {self.name}'

    def match_keys(self):
        return {key(self.name), key(self.code), *(key(a) for a in self.aliases or [])} - {''}


def key(text):
    """A department name reduced to something comparable.

    Case, punctuation and spacing vary between HRMS, the budget sheet and the
    directory, so all of it goes. **The connector is dropped, not normalised**:
    "Filling & Packaging" and "Filling and Packaging" are the same department
    and must produce the same key, which they do not if `&` is turned into a
    space while "and" survives as a word -- the first spelling of that pair is
    the one HRMS actually uses, so getting this wrong loses 100 people.
    """
    text = str(text or '').replace('.', '')   # I.T. is IT, not "i t"
    out = ''.join(c.lower() if c.isalnum() else ' ' for c in text)
    return ' '.join(w for w in out.split() if w != 'and')


class BudgetLine(models.Model):
    """One signed row of the Manpower Budget: a sub-department's headcount.

    The five counts are kept apart rather than summed on the way in, because
    the sheet is signed per column and a plant head asking "how many contract
    workers is Filling allowed" cannot be answered from a total.
    """
    fy = models.CharField(max_length=9, default=FY)
    department = models.ForeignKey(Department, on_delete=models.PROTECT, related_name='budget_lines')
    sub_dept = models.CharField(max_length=120)
    sr_no = models.PositiveIntegerField(null=True, blank=True)

    on_roll_staff = models.PositiveIntegerField(default=0)
    on_roll_worker = models.PositiveIntegerField(default=0)
    contract_worker = models.PositiveIntegerField(default=0)
    contract_staff = models.PositiveIntegerField(default=0)
    upcoming_staff = models.PositiveIntegerField(default=0)

    # The Total column as signed. Kept as its own field, not computed, so a
    # row whose columns do not add up is visible instead of silently fixed.
    sanctioned = models.PositiveIntegerField(default=0)
    hod_signed = models.BooleanField(default=False)
    note = models.CharField(max_length=300, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['sr_no', 'department__name', 'sub_dept']
        constraints = [models.UniqueConstraint(fields=['fy', 'department', 'sub_dept'],
                                               name='mpp_budget_line_once')]

    def __str__(self):
        return f'{self.department.code} / {self.sub_dept} ({self.sanctioned})'

    @property
    def column_total(self):
        return (self.on_roll_staff + self.on_roll_worker + self.contract_worker
                + self.contract_staff + self.upcoming_staff)

    @property
    def adds_up(self):
        """False where the signed Total is not the sum of its own columns."""
        return self.column_total == self.sanctioned


class DeptRole(models.Model):
    """Who approves for whom.

    RM and HOD are per department. Plant Head and HR are plant-wide, so their
    rows carry no department -- one person signs for every department, which
    is how the paper slip works (Supervisor / HOD / HR signatures).
    """
    RM, HOD, PLANT_HEAD, HR = 'rm', 'hod', 'plant_head', 'hr'
    ROLES = [(RM, 'Reporting Manager'), (HOD, 'HOD'),
             (PLANT_HEAD, 'Plant Head'), (HR, 'HR')]
    PLANT_WIDE = (PLANT_HEAD, HR)

    role = models.CharField(max_length=12, choices=ROLES)
    department = models.ForeignKey(Department, on_delete=models.CASCADE,
                                   null=True, blank=True, related_name='roles')
    user = models.ForeignKey('accounts.PortalUser', on_delete=models.CASCADE, related_name='+')
    added_by = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['role', 'department__name', 'user__name']
        constraints = [models.UniqueConstraint(fields=['role', 'department', 'user'],
                                               name='mpp_role_once')]

    def __str__(self):
        where = self.department.code if self.department else 'plant'
        return f'{self.get_role_display()} {where}: {self.user.name}'


def approvers(role, department=None):
    """Everyone who may sign this rung. More than one is allowed and any of
    them can act -- a single named approver on leave stops the plant."""
    rows = DeptRole.objects.filter(role=role).select_related('user')
    if role not in DeptRole.PLANT_WIDE:
        rows = rows.filter(department=department)
    return [r.user for r in rows if r.user.is_active]


class Requisition(models.Model):
    """A request for people above the sanctioned headcount, for a period."""
    ADDITIONAL, REPLACEMENT = 'additional', 'replacement'
    KINDS = [(ADDITIONAL, 'Additional manpower'), (REPLACEMENT, 'Replacement')]

    PENDING, APPROVED, REJECTED, WITHDRAWN = 'pending', 'approved', 'rejected', 'withdrawn'
    STATUSES = [(PENDING, 'Pending'), (APPROVED, 'Approved'),
                (REJECTED, 'Rejected'), (WITHDRAWN, 'Withdrawn')]

    # The ladder, in order. A request sits on exactly one rung until it is
    # finished; `LADDER` is the only place the order is written down.
    LADDER = [DeptRole.RM, DeptRole.HOD, DeptRole.PLANT_HEAD, DeptRole.HR]

    NORMAL, URGENT = 'normal', 'urgent'
    PRIORITIES = [(NORMAL, 'Normal'), (URGENT, 'Urgent')]

    # The shift the people are wanted on, exactly as the paper slip asks it.
    # 'any' is a real answer and the default: most requests are for a head,
    # not for a head on B shift, and forcing a choice would get a guess.
    SHIFTS = [('any', 'Any shift'), ('general', 'General'),
              ('a', 'A shift'), ('b', 'B shift'), ('c', 'C shift')]

    number = models.CharField(max_length=24, unique=True)
    department = models.ForeignKey(Department, on_delete=models.PROTECT, related_name='requisitions')
    sub_dept = models.CharField(max_length=120, blank=True)
    kind = models.CharField(max_length=12, choices=KINDS, default=ADDITIONAL)
    count = models.PositiveIntegerField()
    priority = models.CharField(max_length=8, choices=PRIORITIES, default=NORMAL)
    shift = models.CharField(max_length=8, choices=SHIFTS, default='any')
    # How many of the approved people have actually joined. HR's column, and
    # the only number in this app that moves after approval -- without it an
    # approved request looks the same on the day it is signed and six weeks
    # later when nobody has been hired.
    filled = models.PositiveIntegerField(default=0)
    # When HR last recorded a joiner against it. Kept so "how long from a
    # signature to somebody actually starting" can be answered -- the figure
    # everybody assumes the approval ladder is about.
    filled_at = models.DateTimeField(null=True, blank=True)
    # When somebody last nudged the rung holding it. The cooldown is read
    # off this, so a follow-up button cannot become a way to mail a plant
    # head eleven times in a morning.
    reminded_at = models.DateTimeField(null=True, blank=True)
    from_date = models.DateField()
    to_date = models.DateField()
    justification = models.TextField()

    raised_by = models.ForeignKey('accounts.PortalUser', on_delete=models.SET_NULL,
                                  null=True, blank=True, related_name='+')
    raised_by_name = models.CharField(max_length=200, blank=True)

    status = models.CharField(max_length=12, choices=STATUSES, default=PENDING)
    # The rung it is waiting on; empty once it is finished.
    stage = models.CharField(max_length=12, choices=DeptRole.ROLES, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.number}: {self.count} for {self.department.code}'

    @property
    def days(self):
        return (self.to_date - self.from_date).days + 1

    def covers(self, on=None):
        on = on or timezone.localdate()
        return self.from_date <= on <= self.to_date

    def is_live(self, on=None):
        """Approved and covering the day asked about -- the only requests that
        add to a department's effective headcount."""
        return self.status == self.APPROVED and self.covers(on)

    def is_expired(self, on=None):
        """Approved, but its period has passed.

        A separate question from `is_live`, which is also false for a request
        whose period has not started yet. An approval that ran out with
        people still unhired is the one a department needs to raise again,
        and it reads identically to a live one on a screen that only knows
        the four statuses -- there is no EXPIRED status and there must not
        be one, because expiry is a fact about today's date and a stored
        status would need something to come along and change it.
        """
        on = on or timezone.localdate()
        return self.status == self.APPROVED and self.to_date < on


class RequisitionStep(models.Model):
    """One rung of one request's ladder. Written up front, decided later."""
    WAITING, APPROVED, REJECTED, SKIPPED = 'waiting', 'approved', 'rejected', 'skipped'
    DECISIONS = [(WAITING, 'Waiting'), (APPROVED, 'Approved'),
                 (REJECTED, 'Rejected'), (SKIPPED, 'Skipped')]

    requisition = models.ForeignKey(Requisition, on_delete=models.CASCADE, related_name='steps')
    order = models.PositiveSmallIntegerField()
    role = models.CharField(max_length=12, choices=DeptRole.ROLES)
    decision = models.CharField(max_length=10, choices=DECISIONS, default=WAITING)
    by = models.ForeignKey('accounts.PortalUser', on_delete=models.SET_NULL,
                           null=True, blank=True, related_name='+')
    by_name = models.CharField(max_length=200, blank=True)
    note = models.CharField(max_length=600, blank=True)
    decided_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['requisition_id', 'order']
        constraints = [models.UniqueConstraint(fields=['requisition', 'order'],
                                               name='mpp_step_once')]

    def __str__(self):
        return f'{self.requisition.number} {self.role}: {self.decision}'


def next_number(today=None):
    """MPR-2627-0001, counted within the financial year the request is raised
    in. The year is taken from the date, never from a stored counter, so two
    installs of this code produce the same number for the same day."""
    today = today or timezone.localdate()
    start = today.year if today.month >= 4 else today.year - 1
    tag = f'{start % 100:02d}{(start + 1) % 100:02d}'
    prefix = f'MPR-{tag}-'
    last = (Requisition.objects.filter(number__startswith=prefix)
            .order_by('-number').values_list('number', flat=True).first())
    seq = int(last.rsplit('-', 1)[1]) + 1 if last else 1
    return f'{prefix}{seq:04d}'


def effective_for(department, on=None):
    """Sanctioned + every approved request covering the day: the number the
    department may actually employ today. Computed, never stored."""
    on = on or timezone.localdate()
    base = (BudgetLine.objects.filter(fy=FY, department=department)
            .aggregate(n=models.Sum('sanctioned'))['n'] or 0)
    extra = (Requisition.objects
             .filter(department=department, status=Requisition.APPROVED,
                     from_date__lte=on, to_date__gte=on)
             .aggregate(n=models.Sum('count'))['n'] or 0)
    return base, extra


def start(req, raiser):
    """Build the ladder for a new request and put it on its first open rung.

    A rung the raiser themselves holds is marked SKIPPED, not approved: they
    did not approve anything, they are simply not asked to approve their own
    request. A rung with nobody assigned is left WAITING and the request
    stops there -- better a request visibly stuck on an empty role than one
    that sails through because no one was named.
    """
    for i, role in enumerate(Requisition.LADDER):
        holders = approvers(role, req.department)
        mine = raiser and any(u.pk == raiser.pk for u in holders)
        RequisitionStep.objects.create(
            requisition=req, order=i, role=role,
            decision=RequisitionStep.SKIPPED if mine else RequisitionStep.WAITING,
            by=raiser if mine else None,
            by_name=(raiser.name if mine and raiser else ''),
            note='Raised by the holder of this role' if mine else '',
            decided_at=timezone.now() if mine else None)
    settle(req)


def settle(req):
    """Move the request to its first undecided rung, or finish it."""
    waiting = req.steps.filter(decision=RequisitionStep.WAITING).order_by('order').first()
    if req.steps.filter(decision=RequisitionStep.REJECTED).exists():
        req.status, req.stage = Requisition.REJECTED, ''
        req.closed_at = req.closed_at or timezone.now()
    elif waiting is None:
        req.status, req.stage = Requisition.APPROVED, ''
        req.closed_at = req.closed_at or timezone.now()
    else:
        req.status, req.stage = Requisition.PENDING, waiting.role
    req.save(update_fields=['status', 'stage', 'closed_at', 'updated_at'])
    return req


def may_act(req, user):
    """The step this user can decide right now, or None.

    A super admin is deliberately NOT given this: approving headcount is a
    line-management act, and an intranet administrator is not in that line.
    """
    if req.status != Requisition.PENDING or not req.stage:
        return None
    step = req.steps.filter(role=req.stage, decision=RequisitionStep.WAITING).first()
    if not step:
        return None
    return step if any(u.pk == user.pk for u in approvers(req.stage, req.department)) else None


def pending_for(user):
    """Every request waiting on a rung this user holds."""
    roles = DeptRole.objects.filter(user=user)
    if not roles:
        return Requisition.objects.none()
    q = models.Q(pk__in=[])
    for r in roles:
        if r.role in DeptRole.PLANT_WIDE:
            q |= models.Q(stage=r.role)
        else:
            q |= models.Q(stage=r.role, department=r.department)
    return Requisition.objects.filter(q, status=Requisition.PENDING).select_related('department')


__all__ = ['FY', 'Department', 'BudgetLine', 'DeptRole', 'Requisition', 'RequisitionStep',
           'approvers', 'effective_for', 'key', 'may_act', 'next_number', 'pending_for',
           'settle', 'start', 'date']


# ---------------------------------------------------------------------------
# Who may do what inside the tool
# ---------------------------------------------------------------------------

class Access(models.Model):
    """One person's rights inside Manpower Planning.

    The portal's `AppKey` grant answers *whether* somebody can open the tool.
    It cannot answer what they may do once inside, and in a plant those are
    very different questions: a shift supervisor raises requests and looks at
    his own line's punches, a plant head reads every department, and only a
    couple of people touch the signed budget. One grant for all of that would
    mean either nobody can work or everybody can edit the budget.

    So: **a row here is the only thing that widens anybody.** Somebody with
    the tool granted and no row is a VIEWER over their own department -- they
    can read the plan and nothing else. That is deliberate; a missing row
    must fail closed, because rows get forgotten and grants get copied.

    `level` is the preset, `overrides` is the exception. Presets are what an
    administrator actually thinks in ("make her a manager"), and the override
    dict is for the one person who is a viewer everywhere but must also see
    attendance. Storing only the overrides, rather than a flat list of
    rights, means a change to what "manager" means reaches everybody who is
    one, instead of leaving a hundred stale copies behind.
    """
    VIEWER, SUPERVISOR, MANAGER, HEAD, HR_LEVEL, ADMIN = (
        'viewer', 'supervisor', 'manager', 'head', 'hr', 'admin')
    LEVELS = [(VIEWER, 'Viewer'), (SUPERVISOR, 'Supervisor'), (MANAGER, 'Manager'),
              (HEAD, 'Department Head'), (HR_LEVEL, 'HR'), (ADMIN, 'Administrator')]

    OWN, LISTED, PLANT = 'own', 'listed', 'plant'
    SCOPES = [(OWN, 'Their own department'), (LISTED, 'Named departments'),
              (PLANT, 'The whole plant')]

    user = models.OneToOneField('accounts.PortalUser', on_delete=models.CASCADE,
                                related_name='manpower_access')
    level = models.CharField(max_length=12, choices=LEVELS, default=VIEWER)
    scope = models.CharField(max_length=8, choices=SCOPES, default=OWN)
    departments = models.ManyToManyField(Department, blank=True, related_name='access_rows')
    # {right: True/False}. A right absent here follows the level.
    overrides = models.JSONField(default=dict, blank=True)
    note = models.CharField(max_length=300, blank=True)
    updated_by = models.CharField(max_length=200, blank=True)
    updated_at = models.DateTimeField(auto_now=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['user__name']
        verbose_name_plural = 'access rows'

    def __str__(self):
        return f'{self.user.name}: {self.get_level_display()} / {self.get_scope_display()}'


__all__ += ['Access']


class RosterEntry(models.Model):
    """One named person the signed Manpower Budget is made of.

    `BudgetLine` says a sub-department is allowed nine contract workers.
    This says which nine, by employee code -- and that is a different kind
    of fact, which is why it is a different table. A budget line is a number
    somebody signed; a roster entry is a person who either is or is not on
    the floor this morning, and the whole value of holding it is being able
    to ask the punch feed that question.

    **Most of these people are invisible to every other tool here.** The
    portal directory carries 664 accounts, of which 50 are the plant's RK
    codes; the signed sheet carries those plus roughly four hundred C-coded
    contract workers who have no intranet account, no email and no HRMS
    record this portal can see. They are the majority of the plant and until
    now the tool could only say how many of them were *allowed*.

    Two sources, kept apart on purpose:

    - `DIRECTORY` rows are generated from `accounts.PortalUser` and can be
      regenerated at will. They are the part we can be certain of today.
    - `SHEET` rows come from the signed budget workbook. They are the only
      record of the contract workers, and they are also a point-in-time
      document somebody put their signature on -- so they are never
      overwritten by a directory sync, and a disagreement between the two is
      something to show a human, not something to resolve automatically.

    `name` is what the source called this person. Where the code matches a
    directory account, the screen prefers the directory's spelling, because
    that one is maintained and the sheet is a scan of a printout.
    """

    DIRECTORY = 'directory'
    SHEET = 'sheet'
    MANUAL = 'manual'
    SOURCES = [
        (DIRECTORY, 'Intranet directory'),
        (SHEET, 'Signed budget sheet'),
        (MANUAL, 'Entered by hand'),
    ]

    ON_ROLL = 'on'
    OFF_ROLL = 'off'
    ROLLS = [(ON_ROLL, 'On roll'), (OFF_ROLL, 'Off roll / contract')]

    fy = models.CharField(max_length=9, default=FY)
    department = models.ForeignKey(Department, on_delete=models.CASCADE,
                                   related_name='roster')
    # Free text rather than a FK to BudgetLine: the sheet files some people
    # under a sub-department that has no budget row of its own, and dropping
    # them would make the roster quietly smaller than the sheet.
    sub_dept = models.CharField(max_length=120, blank=True)

    # The employee code as the source gives it. Indexed because every join
    # this table exists for -- directory, punch feed, the other sheet -- is on
    # the code. **NULL, not blank, where there is no code**, and that is not a
    # style choice: a few sheet rows carry a name and nothing else, and NULL is
    # the only way to let those rows past a unique index that MySQL will
    # actually build. See the constraint below.
    code = models.CharField(max_length=40, blank=True, null=True, db_index=True)
    name = models.CharField(max_length=200, blank=True)
    designation = models.CharField(max_length=120, blank=True)
    roll = models.CharField(max_length=4, choices=ROLLS, default=ON_ROLL)

    source = models.CharField(max_length=12, choices=SOURCES, default=SHEET)
    # False where the name came off the scanned sheet and nothing has
    # confirmed it since. The screen says so rather than presenting a
    # half-read name as a colleague's record.
    name_confirmed = models.BooleanField(default=False)
    note = models.CharField(max_length=300, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['department__name', 'sub_dept', 'name']
        indexes = [models.Index(fields=['fy', 'department'])]
        constraints = [
            # One code, once a year. A code-less row carries NULL and every
            # NULL is distinct to a unique index, so the three Pooja and two
            # Rekha on the Filling list all fit -- which is the whole reason
            # the field is nullable.
            #
            # **This was a conditional constraint (`condition=~Q(code='')`)
            # and MySQL silently did not build it.** QA said so on the way in:
            # `models.W036, MySQL does not support unique constraints with
            # conditions. A constraint won't be created.` It worked on SQLite
            # here and protected nothing on either server, which is the worst
            # shape this class of bug comes in -- a green local test run
            # standing in for a constraint that does not exist in production.
            # NULL does the same job and is built everywhere.
            models.UniqueConstraint(fields=['fy', 'code'], name='mpp_roster_code_once'),
        ]

    def __str__(self):
        return f'{self.code or "?"} {self.name} ({self.department.code})'

    @property
    def is_contract(self):
        return self.roll == self.OFF_ROLL


__all__ += ['RosterEntry']
