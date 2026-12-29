"""How many people a department actually has, today.

The sanctioned number comes from a signed sheet; the actual number has to come
from somewhere live, or the gap between them is a figure about last quarter.
It is read from the same punch-in feed the punch popup and the NPD rights
picker use (`attendance/punch_today._source`), asked for today with no employee
code, which answers with one row per employee.

**Three rules, and the first two are the whole point of this module.**

**A person whose department cannot be matched is counted as unmatched, never
dropped and never guessed into the nearest department.** The feed's Department
column is free text typed into HRMS; the budget's departments are codes. They
mostly agree and sometimes do not, and a headcount quietly missing forty
contract workers reads exactly like a department that is under strength. The
`unmatched` list goes back with every answer and the screen prints it.

**The directory is the fallback, and it is a worse one — it says so.** Only
people with an intranet account are in `accounts.PortalUser`, and most of the
271 contract workers in the budget have none. When the feed cannot be reached
the answer is marked `source: 'directory'` and `partial: True`, so a screen can
say the actual column is incomplete rather than drawing a gap that is really a
missing data source.

**Nothing here writes anything.** Headcount is read and cached for
`TTL`; it is never stored against a `BudgetLine`, because a stored actual is
wrong from the moment somebody joins.
"""
import logging

import requests
from django.core.cache import cache

from accounts.models import PortalUser
from attendance import punch_today

from .models import Department, key

log = logging.getLogger(__name__)

TTL = 30 * 60          # the roster changes when somebody joins, not minute to minute
CACHE_KEY = 'mpp:headcount'
TIMEOUT = 60


def _people_from_api():
    """[(code, name, department text)] for every employee the feed knows."""
    url, api_key = punch_today._source()
    if not url:
        raise RuntimeError('not configured')
    from django.utils import timezone
    day = timezone.localdate().isoformat()
    r = requests.get(url, headers={'authorization': api_key},
                     params={'FromDate': day, 'ToDate': day}, timeout=TIMEOUT)
    if r.status_code != 200:
        raise RuntimeError(f'HTTP {r.status_code}')
    body = r.json()
    if isinstance(body, dict):
        body = next((v for v in body.values() if isinstance(v, list)), None)
    if not isinstance(body, list):
        raise RuntimeError('unexpected body')
    seen, out = set(), []
    for row in body:
        if not isinstance(row, dict):
            continue
        code = str(punch_today._field(row, 'EmployeeCode') or '').strip()
        name = str(punch_today._field(row, 'EmployeeName') or '').strip()
        if not code or not name or code.upper() in seen:
            continue
        seen.add(code.upper())
        # The feed spells the column differently between tenants, and an
        # empty string is a person with no department rather than an error.
        dept = ''
        for field in ('Department', 'DepartmentName', 'Dept'):
            value = str(punch_today._field(row, field) or '').strip()
            if value and value != '-':
                dept = value
                break
        out.append((code, name, dept))
    return out


def _people_from_directory():
    return [(u.employee_code or '', u.name, u.department or '')
            for u in PortalUser.objects.filter(is_active=True)]


def _index():
    """{comparable department text: department id} over every master row."""
    out = {}
    for d in Department.objects.filter(active=True):
        for k in d.match_keys():
            # First one wins: BBM and PBM share a name in HRMS, and silently
            # letting the later row take the key would move a headcount.
            out.setdefault(k, d.pk)
    return out


def headcount(refresh=False):
    """{'byDepartment': {id: n}, 'total', 'unmatched', 'source', 'partial'}.

    `unmatched` is [(department text, how many)], commonest first — the list
    somebody fixes in HRMS to make the actual column complete.
    """
    if not refresh:
        hit = cache.get(CACHE_KEY)
        if hit is not None:
            return hit

    source, partial = 'api', False
    try:
        people = _people_from_api()
        if not people:
            raise RuntimeError('no rows')
    except (requests.RequestException, ValueError, RuntimeError) as e:
        log.warning('manpowerplan headcount: punch api unusable: %s', type(e).__name__)
        people, source, partial = _people_from_directory(), 'directory', True

    index = _index()
    by_dept, unknown, blank = {}, {}, 0
    for _code, _name, text in people:
        if not text:
            blank += 1
            continue
        pk = index.get(key(text))
        if pk is None:
            unknown[text] = unknown.get(text, 0) + 1
        else:
            by_dept[pk] = by_dept.get(pk, 0) + 1

    out = {'byDepartment': by_dept, 'total': len(people),
           'matched': sum(by_dept.values()),
           'noDepartment': blank,
           'unmatched': sorted(unknown.items(), key=lambda kv: (-kv[1], kv[0])),
           'source': source, 'partial': partial}
    cache.set(CACHE_KEY, out, TTL)
    return out
