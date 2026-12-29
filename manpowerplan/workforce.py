"""Who is actually on the floor: one row per employee, with today's punch.

`roster.py` answers *how many* people a department has, for the gap against
the sanctioned number. This answers *who they are* -- the list a supervisor
opens to see that two of his eleven have not swiped in. Same feed, read a
second time with a shorter cache, because a headcount changes when somebody
joins and a punch changes all morning.

**Nothing here is guessed from a time.** The feed either has a shift column
or it does not; where it does not, the shift reads "not in the feed" and the
screen says so, rather than labelling a 05:40 punch as A shift because that
is what A shift usually looks like. The same goes for lateness: it is
measured against the 09:30 general-shift start, so it is reported only for
people the feed says are on general shift, or for everybody when the feed
carries no shift at all -- and in that second case it is marked assumed.

**It is read-only and it is rights-gated at the view.** The punch times of a
named person are the most sensitive thing this app touches, so the view asks
for `VIEW_ATTENDANCE` and narrows to the departments in scope before any of
it reaches a browser. This module does not know who is asking; it must not
be called without that check.
"""
import logging

import requests
from django.core.cache import cache
from django.utils import timezone

from attendance import hrms_attendance as hrms
from attendance import punch_today
from accounts.models import PortalUser

from .models import Department, key

log = logging.getLogger(__name__)

TTL = 10 * 60
TIMEOUT = 90
# 09:30, the general shift's start, from the one place it is already defined.
SHIFT_START = punch_today.SHIFT_START
SHIFT_MINUTES = punch_today.SHIFT_MINUTES

# The column names the feed might use for each thing, in the order they are
# tried. The feed's spelling differs between tenants and an empty answer is a
# person without that detail, not an error.
FIELDS = {
    'department': ('Department', 'DepartmentName', 'Dept'),
    'designation': ('Designation', 'DesignationName', 'Grade'),
    'shift': ('Shift', 'ShiftName', 'ShiftCode', 'ShiftIn'),
    'category': ('EmployeeType', 'Category', 'EmpType'),
}


def _first(row, names):
    for name in names:
        value = str(punch_today._field(row, name) or '').strip()
        if value and value != '-':
            return value
    return ''


def _bucket(minutes):
    """A punch-in time as a 15-minute bucket label, for the distribution."""
    if minutes is None:
        return ''
    slot = (minutes // 15) * 15
    return f'{slot // 60:02d}:{slot % 60:02d}'


def _fetch(day):
    url, api_key = punch_today._source()
    if not url:
        raise RuntimeError('not configured')
    r = requests.get(url, headers={'authorization': api_key},
                     params={'FromDate': day.isoformat(), 'ToDate': day.isoformat()},
                     timeout=TIMEOUT)
    if r.status_code != 200:
        raise RuntimeError(f'HTTP {r.status_code}')
    body = r.json()
    if isinstance(body, dict):
        body = next((v for v in body.values() if isinstance(v, list)), None)
    if not isinstance(body, list):
        raise RuntimeError('unexpected body')
    return [row for row in body if isinstance(row, dict)]


def _from_directory():
    """The fallback: names and departments only, no punch at all.

    Worse than the feed in the way that matters here -- it has no times, so
    everybody would read as absent. The rows come back with `punched: None`
    rather than False, and the caller marks the whole answer partial.
    """
    return [{'code': u.employee_code or '', 'name': u.name,
             'departmentText': u.department or '', 'designation': u.designation or '',
             'shift': '', 'category': '', 'inTime': '', 'outTime': '',
             'inMinutes': None, 'outMinutes': None}
            for u in PortalUser.objects.filter(is_active=True).order_by('name')]


def _people(day):
    seen, out = set(), []
    for row in _fetch(day):
        code = str(punch_today._field(row, 'EmployeeCode') or '').strip()
        name = str(punch_today._field(row, 'EmployeeName') or '').strip()
        if not code or not name or code.upper() in seen:
            continue
        seen.add(code.upper())
        in_time = hrms.clock(punch_today._field(row, 'InTime'))
        out_time = hrms.clock(punch_today._field(row, 'OutTime'))
        out.append({
            'code': code, 'name': name,
            'departmentText': _first(row, FIELDS['department']),
            'designation': _first(row, FIELDS['designation']),
            'shift': _first(row, FIELDS['shift']),
            'category': _first(row, FIELDS['category']),
            'inTime': in_time, 'outTime': out_time,
            'inMinutes': hrms.minutes(in_time),
            'outMinutes': hrms.minutes(out_time),
        })
    out.sort(key=lambda p: p['name'])
    return out


def _index():
    out = {}
    for d in Department.objects.filter(active=True):
        for k in d.match_keys():
            out.setdefault(k, (d.pk, d.code, d.name))
    return out


def board(day=None, refresh=False):
    """Every employee the feed knows about today, departments resolved.

    {'people': [...], 'date', 'source', 'partial', 'hasShiftColumn', 'unmatched'}

    Each person carries `departmentId` (None where the text matched nothing),
    `present`, `late` and `lateAssumed`. Nobody is dropped for not matching:
    an unmatched person is in the list with `departmentId: None`, and the
    count of them is in `unmatched`, because forty people quietly missing
    looks exactly like a department that is under strength.
    """
    day = day or timezone.localdate()
    cache_key = f'mpp:board:{day.isoformat()}'
    if not refresh:
        hit = cache.get(cache_key)
        if hit is not None:
            return hit

    source, partial = 'api', False
    try:
        people = _people(day)
        if not people:
            raise RuntimeError('no rows')
    except (requests.RequestException, ValueError, RuntimeError) as e:
        log.warning('manpowerplan board: punch api unusable: %s', type(e).__name__)
        people, source, partial = _from_directory(), 'directory', True

    index = _index()
    has_shift = any(p['shift'] for p in people)
    unmatched = {}
    for p in people:
        found = index.get(key(p['departmentText'])) if p['departmentText'] else None
        p['departmentId'] = found[0] if found else None
        p['departmentCode'] = found[1] if found else ''
        p['department'] = found[2] if found else p['departmentText']
        if p['departmentText'] and not found:
            unmatched[p['departmentText']] = unmatched.get(p['departmentText'], 0) + 1

        p['present'] = None if source == 'directory' else bool(p['inTime'])
        p['bucket'] = _bucket(p['inMinutes'])
        # Lateness only where it means something: the general shift starts at
        # 09:30 and A/B/C shifts do not. Marked assumed where the feed has no
        # shift column to tell us which this person is on.
        general = (not has_shift) or key(p['shift']).startswith('general')
        p['late'] = bool(p['inMinutes'] is not None and general
                         and p['inMinutes'] > SHIFT_START)
        p['lateAssumed'] = p['late'] and not has_shift
        if p['inMinutes'] is not None:
            begins = max(p['inMinutes'], SHIFT_START) if general else p['inMinutes']
            end = begins + SHIFT_MINUTES
            p['shiftEnd'] = f'{(end // 60) % 24:02d}:{end % 60:02d}'
            p['hours'] = (round((p['outMinutes'] - p['inMinutes']) / 60.0, 1)
                          if p['outMinutes'] is not None
                          and p['outMinutes'] > p['inMinutes'] else None)
        else:
            p['shiftEnd'], p['hours'] = '', None

    out = {'people': people, 'date': day.isoformat(), 'source': source,
           'partial': partial, 'hasShiftColumn': has_shift,
           'unmatched': sorted(unmatched.items(), key=lambda kv: (-kv[1], kv[0]))}
    cache.set(cache_key, out, TTL)
    return out


def summarise(people, has_shift=True):
    """Totals, the arrival distribution and the shift split for a list.

    Fed whatever the caller is allowed to see, so the figures on the screen
    always add up to the rows underneath them -- a summary computed over the
    whole plant beside a scoped list is how a supervisor learns a number he
    was not meant to have.
    """
    total = len(people)
    punched = [p for p in people if p['inMinutes'] is not None]
    late = [p for p in punched if p['late']]
    out_already = [p for p in punched if p['outMinutes'] is not None]

    arrivals = {}
    for p in punched:
        arrivals[p['bucket']] = arrivals.get(p['bucket'], 0) + 1

    shifts = {}
    for p in people:
        label = p['shift'] or ('Not in the feed' if not has_shift else 'Not set')
        shifts[label] = shifts.get(label, 0) + 1

    hours = [p['hours'] for p in out_already if p['hours'] is not None]
    return {
        'total': total,
        'present': len(punched),
        'absent': total - len(punched),
        'late': len(late),
        'onFloor': len(punched) - len(out_already),
        'completed': len(out_already),
        'averageHours': round(sum(hours) / len(hours), 1) if hours else None,
        'arrivals': [{'time': t, 'people': n} for t, n in sorted(arrivals.items()) if t],
        'shifts': [{'shift': s, 'people': n}
                   for s, n in sorted(shifts.items(), key=lambda kv: (-kv[1], kv[0]))],
    }
