"""How the headcount got to where it is: who joined, and how long people stay.

Every other figure in this tool is about today — sanctioned today, on the
floor today, waiting on a rung today. A plan is about movement, and none of
it could be read anywhere: whether a department filled its ten vacancies
last month or has been ten short since April are the same number on the
Overview screen.

This reads `accounts.PortalUser.date_of_joining`, which HRMS fills, and
answers three things per department: who joined in each of the last N
months, how long the people there now have been here, and the most recent
joiners by name.

**It counts joiners and it does not count leavers, and that is a statement
about the data, not an omission.** `sync_employees` asks HRMS with
`EmpStatus: Active`, so a person who leaves simply stops arriving and is
marked inactive by the pass at the end of the sync. There is **no date of
leaving anywhere in the portal** — `updated_at` moves whenever any field
changes, so dating an exit from it would put departures in whichever month
HRMS last corrected somebody's designation. An attrition figure built that
way would be wrong in a way nobody could see, so there is none, and the
screen says why instead of showing an empty chart.

**The directory is not the plant.** Only people with an intranet account are
in `PortalUser`, and most of the 271 contract workers in the signed budget
have none, so these counts describe the on-roll population and understate
the floor. Every answer carries `basis: 'directory'` and the screen prints
the caveat — the same rule `roster.py` follows for a partial headcount.
"""
from django.core.cache import cache
from django.utils import timezone

from accounts.models import PortalUser

from .models import Department, key

TTL = 30 * 60
CACHE_KEY = 'mpp:movement'
MONTHS = 18
RECENT = 12

# How long people have been here. The bands are the ones a plant actually
# talks in: the first six months is the one that predicts an early exit, and
# everything past five years is one band because the difference between
# seven and nine years is nobody's planning question.
BANDS = [
    ('under6m', 'Under 6 months', 0, 183),
    ('6to12m', '6 to 12 months', 183, 366),
    ('1to3y', '1 to 3 years', 366, 1096),
    ('3to5y', '3 to 5 years', 1096, 1826),
    ('over5y', 'Over 5 years', 1826, None),
]


def _index():
    """{comparable department text: department id}, same matching the
    headcount uses. First row wins — BBM and PBM share a name in HRMS and
    letting the later one take the key would move a whole department's
    joiners onto the other."""
    out = {}
    for d in Department.objects.filter(active=True):
        for k in d.match_keys():
            out.setdefault(k, d.pk)
    return out


def _months_back(today, n):
    """['2026-07', ...] ending at the month `today` is in."""
    out, y, m = [], today.year, today.month
    for _ in range(n):
        out.append(f'{y:04d}-{m:02d}')
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    return list(reversed(out))


def _band(days):
    for slug, _label, lo, hi in BANDS:
        if days >= lo and (hi is None or days < hi):
            return slug
    return BANDS[0][0]


def read(today=None, refresh=False):
    """Everything, per department id, unscoped. The view narrows it.

    Shape:
        {'months': ['2026-01', ...],
         'byDepartment': {dept_id or None: {'joiners': {month: n},
                                            'bands': {slug: n},
                                            'people': n,
                                            'noJoiningDate': n}},
         'recent': [{'name', 'code', 'department', 'departmentId', 'date'}],
         'unmatched': [(text, n)], 'basis': 'directory'}

    `None` as a department id is everybody the directory has but this tool's
    master cannot place — kept rather than dropped, exactly as the headcount
    keeps them, because a department quietly missing its joiners reads like
    a department nobody joined.
    """
    today = today or timezone.localdate()
    if not refresh:
        hit = cache.get(CACHE_KEY)
        if hit is not None and hit.get('asOf') == today.isoformat():
            return hit

    months = _months_back(today, MONTHS)
    window = set(months)
    index = _index()
    by_dept, unknown, recent = {}, {}, []

    rows = PortalUser.objects.filter(is_active=True).only(
        'name', 'employee_code', 'department', 'date_of_joining')
    for u in rows:
        text = (u.department or '').strip()
        pk = index.get(key(text)) if text else None
        if text and pk is None:
            unknown[text] = unknown.get(text, 0) + 1
        bucket = by_dept.setdefault(pk, {'joiners': {}, 'bands': {}, 'people': 0,
                                         'noJoiningDate': 0})
        bucket['people'] += 1

        doj = u.date_of_joining
        if not doj:
            # Counted, never guessed. A blank joining date is 5% of the
            # directory and dropping those rows would quietly shrink every
            # tenure band on the screen.
            bucket['noJoiningDate'] += 1
            continue
        if doj > today:
            # A future joining date is somebody HR has entered ahead of
            # time; they are not on the floor and have no tenure yet.
            continue
        month = f'{doj.year:04d}-{doj.month:02d}'
        if month in window:
            bucket['joiners'][month] = bucket['joiners'].get(month, 0) + 1
            recent.append({'name': u.name, 'code': u.employee_code,
                           'department': text, 'departmentId': pk,
                           'date': doj.isoformat()})
        slug = _band((today - doj).days)
        bucket['bands'][slug] = bucket['bands'].get(slug, 0) + 1

    recent.sort(key=lambda r: r['date'], reverse=True)
    out = {
        'asOf': today.isoformat(),
        'months': months,
        'byDepartment': by_dept,
        'recent': recent,
        'unmatched': sorted(unknown.items(), key=lambda kv: (-kv[1], kv[0])),
        'basis': 'directory',
    }
    cache.set(CACHE_KEY, out, TTL)
    return out


def summarise(data, department_ids=None):
    """Fold `read()` down to the departments asked for.

    `department_ids` of None means every department, including the people
    the master could not place. A scoped caller passes a list and gets only
    those — the unplaceable rows are nobody's business but a plant-wide
    reader's, the same rule the unmatched list follows on the Overview.
    """
    keys = (list(data['byDepartment'].keys()) if department_ids is None
            else [pk for pk in data['byDepartment'] if pk in set(department_ids)])

    joiners = {m: 0 for m in data['months']}
    bands = {slug: 0 for slug, _l, _lo, _hi in BANDS}
    people = missing = 0
    for pk in keys:
        b = data['byDepartment'][pk]
        for m, n in b['joiners'].items():
            joiners[m] = joiners.get(m, 0) + n
        for slug, n in b['bands'].items():
            bands[slug] = bands.get(slug, 0) + n
        people += b['people']
        missing += b['noJoiningDate']

    allowed = None if department_ids is None else set(department_ids)
    recent = [r for r in data['recent']
              if allowed is None or r['departmentId'] in allowed][:RECENT]

    # Per department, over the window — who has been growing and who has not.
    per_dept = []
    names = {d.pk: (d.code, d.name) for d in Department.objects.all()}
    for pk in keys:
        if pk is None:
            continue
        b = data['byDepartment'][pk]
        total = sum(b['joiners'].values())
        if not total:
            continue
        code, name = names.get(pk, ('', 'Unknown'))
        per_dept.append({'id': pk, 'code': code, 'name': name, 'joiners': total,
                         'people': b['people']})
    per_dept.sort(key=lambda r: (-r['joiners'], r['name']))

    return {
        'basis': data['basis'],
        'asOf': data['asOf'],
        'months': [{'month': m, 'joiners': joiners.get(m, 0)} for m in data['months']],
        'bands': [{'slug': slug, 'label': label, 'people': bands.get(slug, 0)}
                  for slug, label, _lo, _hi in BANDS],
        'people': people,
        'noJoiningDate': missing,
        'joinersInWindow': sum(joiners.values()),
        'monthsCovered': len(data['months']),
        'byDepartment': per_dept[:15],
        'recent': recent,
        # Said on the screen, every time, for the reason in the module
        # docstring: there is no exit date anywhere in the portal.
        'leaversKnown': False,
    }
