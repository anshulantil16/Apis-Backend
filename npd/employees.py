"""Every employee, for the Rights picker -- read from the punch-in API.

The punch API (API_URL + API_KEY in .env, falling back to Pocket HRMS: the
same source as attendance/punch_today.py) answers a day with NO employee
code by returning a row for every employee: code, name, designation. That
row list is the roster the NPD HOD picks from when giving rights.

It is cached for ROSTER_TTL: the roster changes when somebody joins or
leaves, not minute to minute. The key never leaves the server and is never
logged. If the API cannot be read, the picker falls back to the intranet
directory (accounts.PortalUser), so giving rights still works.
"""
import logging

import requests
from django.core.cache import cache
from django.utils import timezone

from accounts.models import PortalUser
from attendance import punch_today

log = logging.getLogger(__name__)

ROSTER_TTL = 6 * 60 * 60
CACHE_KEY = 'npd:roster'
TIMEOUT = 60


def _field(row, name):
    return punch_today._field(row, name)


def _from_api():
    url, key = punch_today._source()
    if not url:
        raise RuntimeError('not configured')
    day = timezone.localdate().isoformat()
    r = requests.get(url, headers={'authorization': key},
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
        code = str(_field(row, 'EmployeeCode') or '').strip()
        name = str(_field(row, 'EmployeeName') or '').strip()
        if not code or not name or code.upper() in seen:
            continue
        seen.add(code.upper())
        desig = str(_field(row, 'Designation') or '').strip()
        out.append({'code': code, 'name': name, 'designation': '' if desig == '-' else desig})
    return out


def roster():
    """[{code, name, designation}] for every employee, and where it came from."""
    hit = cache.get(CACHE_KEY)
    if hit is not None:
        return hit, 'api'
    try:
        rows = _from_api()
        if rows:
            cache.set(CACHE_KEY, rows, ROSTER_TTL)
            return rows, 'api'
    except (requests.RequestException, ValueError, RuntimeError) as e:
        log.warning('npd roster: punch api unusable: %s', type(e).__name__)
    rows = [{'code': u.employee_code or '', 'name': u.name, 'designation': u.designation or ''}
            for u in PortalUser.objects.filter(is_active=True).order_by('name')]
    return rows, 'directory'


def account_for(code):
    """The active intranet account with this employee code, or None."""
    code = str(code or '').strip()
    if not code:
        return None
    return PortalUser.objects.filter(is_active=True, employee_code__iexact=code).first()
