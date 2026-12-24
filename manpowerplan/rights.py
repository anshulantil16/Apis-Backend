"""What a signed-in person may do inside Manpower Planning, and over whom.

Two questions, asked in this order, and never collapsed into one:

1. **May they open the tool at all?** `require_app(request, AppKey.MANPOWER_PLAN)`
   answers that, as it does for every other tool on the portal.
2. **What may they do once inside, and for which departments?** Answered here,
   per request, from the `Access` row -- or, when there is none, from the
   closed default below.

`rights_for(user)` is the single answer. Every view calls it and nothing in
this app decides permission any other way, so there is one place to read when
somebody asks "why can he see that".

Three rules worth stating, because each of them is a decision and not an
accident:

**No row means viewer over their own department.** Not "no access" (a person
who was granted the tool is meant to use it) and emphatically not "whatever
the last admin assumed" (the failure that puts a plant's attendance on a
supervisor's screen). The closed default is the thing that makes forgetting
a row harmless.

**Holding a rung implies the department, never the rights.** Somebody named
as HOD of Production can obviously see Production -- a request is about to
land on their desk. It does not follow that they may read attendance or edit
the budget; those are separate rights and stay separate.

**A super admin gets everything except the ladder.** They administer the
intranet, so they set rights and masters and read anything. They still
cannot approve a requisition: `models.may_act` excludes them on purpose,
because approving headcount is a line-management act. Both halves of that
are needed -- an administrator who cannot see is useless, and one who can
sign for a plant head is a hole in the approval chain.
"""
from .models import Access, Department, DeptRole, key

# The rights, named once. The strings go to the browser, which hides screens
# by them, so they are part of the API and are not renamed lightly.
VIEW_PLAN = 'view_plan'                 # the budget, the overview, the gaps
RAISE = 'raise_request'                 # ask for people above the sanction
VIEW_PEOPLE = 'view_people'             # who is on the roll, in scope
VIEW_ATTENDANCE = 'view_attendance'     # their punch in / punch out
VIEW_ANALYTICS = 'view_analytics'       # turnaround, funnel, the plant view
MANAGE_BUDGET = 'manage_budget'         # change a signed budget row
MANAGE_LADDER = 'manage_ladder'         # who approves for whom
MANAGE_ACCESS = 'manage_access'         # these rights, for other people
EXPORT = 'export'                       # take the figures out as a file

ALL_RIGHTS = [VIEW_PLAN, RAISE, VIEW_PEOPLE, VIEW_ATTENDANCE, VIEW_ANALYTICS,
              MANAGE_BUDGET, MANAGE_LADDER, MANAGE_ACCESS, EXPORT]

LABELS = {
    VIEW_PLAN: 'See the plan',
    RAISE: 'Raise a request',
    VIEW_PEOPLE: 'See who is on the roll',
    VIEW_ATTENDANCE: 'See punch in and punch out',
    VIEW_ANALYTICS: 'See plant analytics',
    MANAGE_BUDGET: 'Change the budget',
    MANAGE_LADDER: 'Set the approvers',
    MANAGE_ACCESS: 'Set what people may do',
    EXPORT: 'Export figures',
}

# What each preset means. Read these as a ladder of trust: every level has
# everything the one above it had, plus its own. The two MANAGE_* rights at
# the bottom are the only ones that change what other people see, which is
# why only ADMIN carries them.
LEVEL_RIGHTS = {
    Access.VIEWER:     {VIEW_PLAN},
    Access.SUPERVISOR: {VIEW_PLAN, RAISE, VIEW_PEOPLE},
    Access.MANAGER:    {VIEW_PLAN, RAISE, VIEW_PEOPLE, VIEW_ATTENDANCE, EXPORT},
    Access.HEAD:       {VIEW_PLAN, RAISE, VIEW_PEOPLE, VIEW_ATTENDANCE, VIEW_ANALYTICS, EXPORT},
    # HR owns the budget sheet and the hiring that follows an approval, so it
    # is the one non-administrator level that may change a budget row.
    Access.HR_LEVEL:   {VIEW_PLAN, RAISE, VIEW_PEOPLE, VIEW_ATTENDANCE, VIEW_ANALYTICS,
                        EXPORT, MANAGE_BUDGET},
    Access.ADMIN:      set(ALL_RIGHTS),
}

# What somebody with the tool granted and no row of their own gets.
DEFAULT_LEVEL = Access.VIEWER
DEFAULT_SCOPE = Access.OWN


def own_department(user):
    """The department id matching the text on this person's own account.

    HRMS's free text against the master's codes, by the same comparison the
    headcount uses. No match is None, and None means a scope of OWN sees no
    department at all rather than, say, the first one in the list.
    """
    text = key(getattr(user, 'department', '') or '')
    if not text:
        return None
    for d in Department.objects.filter(active=True):
        if text in d.match_keys():
            return d.pk
    return None


def _ladder_departments(user):
    """Departments this person holds a rung for.

    `None` where they hold a plant-wide rung (Plant Head or HR): a request
    from any department reaches them, so a scope that hid departments would
    hide requests they are the approver of.
    """
    rows = list(DeptRole.objects.filter(user=user).values_list('role', 'department_id'))
    if any(role in DeptRole.PLANT_WIDE for role, _ in rows):
        return None
    return {dept for _role, dept in rows if dept}


class Rights:
    """One person's answer. Truthy checks read as English: `r.may(RAISE)`."""

    def __init__(self, user, level, scope, granted, departments, source):
        self.user = user
        self.level = level
        self.scope = scope
        self.granted = granted              # set of right strings
        # None == every department. A set otherwise, possibly empty.
        self.departments = departments
        self.source = source                # 'superadmin' | 'row' | 'default'

    def may(self, right):
        return right in self.granted

    def sees(self, department_id):
        return self.departments is None or department_id in self.departments

    def plant_wide(self):
        return self.departments is None

    def filter(self, queryset, field='department_id'):
        """Narrow a queryset to the departments in scope."""
        if self.departments is None:
            return queryset
        return queryset.filter(**{f'{field}__in': sorted(self.departments)})

    def as_json(self):
        return {
            'level': self.level,
            'levelLabel': dict(Access.LEVELS).get(self.level, self.level),
            'scope': self.scope,
            'scopeLabel': dict(Access.SCOPES).get(self.scope, self.scope),
            'plantWide': self.plant_wide(),
            'departments': None if self.departments is None else sorted(self.departments),
            'rights': sorted(self.granted),
            'source': self.source,
            # Everything, so the browser can draw an unchecked box for a
            # right somebody does not have instead of hiding its existence.
            'allRights': [{'value': r, 'label': LABELS[r]} for r in ALL_RIGHTS],
        }


def rights_for(user):
    if getattr(user, 'is_superadmin', False):
        return Rights(user, Access.ADMIN, Access.PLANT, set(ALL_RIGHTS), None, 'superadmin')

    row = (Access.objects.filter(user=user).prefetch_related('departments').first())
    level = row.level if row else DEFAULT_LEVEL
    scope = row.scope if row else DEFAULT_SCOPE

    granted = set(LEVEL_RIGHTS.get(level, set()))
    # Somebody named on the ladder is at least a supervisor, whatever their
    # row says or whether they have one. A request is about to land on their
    # desk, and an approver who cannot open the plan cannot judge it -- nor
    # raise the request their own department needs. It is a floor and not a
    # level: it adds the supervisor rights and takes nothing away from a row
    # that is already wider.
    if DeptRole.objects.filter(user=user).exists():
        granted |= LEVEL_RIGHTS[Access.SUPERVISOR]
    for right, on in (row.overrides if row else {}).items():
        if right not in ALL_RIGHTS:
            continue        # a right that was renamed; ignore, never crash
        granted.add(right) if on else granted.discard(right)
    # Only an administrator hands out rights, whatever an override says. A
    # stale override must not be a way to mint a second administrator.
    if level != Access.ADMIN:
        granted.discard(MANAGE_ACCESS)
        granted.discard(MANAGE_LADDER)

    if scope == Access.PLANT:
        departments = None
    else:
        departments = set()
        if scope == Access.LISTED and row:
            departments |= {d.pk for d in row.departments.all()}
        if scope == Access.OWN:
            mine = own_department(user)
            if mine:
                departments.add(mine)
        rungs = _ladder_departments(user)
        if rungs is None:
            departments = None      # plant-wide rung: sees every department
        else:
            departments |= rungs

    return Rights(user, level, scope, granted, departments,
                  'row' if row else 'default')


def deny(right):
    """The sentence a person reads when a right is missing. Says what is
    missing and who fixes it -- 'Forbidden' tells somebody nothing."""
    return (f'You do not have the "{LABELS.get(right, right)}" right in Manpower '
            f'Planning. An administrator can give it to you under Access.')
