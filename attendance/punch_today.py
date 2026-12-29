"""Today's punch-in for the signed-in employee, for the intranet popup.

  GET /api/attendance/my-punch/

Answers ONLY for the caller: the employee code comes from their portal
session, never from the request, so nobody can ask for someone else's
punch. The API key stays on the server -- it is never sent to the browser,
never written to a log, and never echoed in an error message.

Where the punches come from
---------------------------
`API_URL` + `API_KEY` in the environment (.env), the real-time attendance
API. If those are not set, the Pocket HRMS settings the Attendance tool
already uses (POCKET_HRMS_BASE_URL + POCKET_HRMS_TOKEN). Either way the
request is today's date for one employee code, and the row's `InTime` /
`OutTime` are read the same way as in hrms_attendance.py.

The shift is 8 h 30 min and starts at 09:30 (SHIFT_START): punching in
earlier does not start it earlier, and the minutes before 09:30 are extra
time (`earlyMinutes`). Punching in later starts it at the punch-in. The
browser counts down to `shiftEnd`
and raises the "shift complete" popup itself, so this is fetched once when
the intranet opens, not polled.

Who sees it
-----------
Two gates, both here, both answered with a 403 the browser renders nothing
for -- so there is one place to widen when the pilot ends, not two that can
disagree:

1. settings.PUNCH_POPUP_ENABLED -- off unless the server sets it. It is the
   master switch and it stays: a server that says nothing serves nobody.
2. PUNCH_DEPARTMENTS -- **now empty, which means every employee.** The pilot
   ran for Information Technology and People & Culture, was tested, and was
   opened to the whole company on 29-12-2026. The pilot's own spellings are
   kept below as PILOT_DEPARTMENTS so narrowing it again is one line rather
   than a rewrite -- put a set back into PUNCH_DEPARTMENTS and the gate
   closes to it.
"""
import logging
import re
import time
from datetime import datetime, timedelta

import requests
from django.conf import settings
from django.core.cache import cache
from django.utils import timezone
from rest_framework.response import Response

from accounts.auth import SessionRequiredAPIView, current_session

from . import hrms_attendance as hrms

log = logging.getLogger(__name__)

SHIFT_MINUTES = 8 * 60 + 30
# The shift never starts before 09:30; time before it counts as extra.
SHIFT_START = 9 * 60 + 30
TIMEOUT = 20
# Today's punch changes only when the employee swipes, so a short cache
# means opening the intranet five times costs one request, not five.
CACHE_TTL = 3 * 60


def _dept_key(value):
    """A department name reduced to something comparable.

    HRMS holds whatever its own admin typed into the Department column -- the
    canonical list in pms/welcome_aboard.py is what People & Culture maintain
    for forms, not what the feed sends. "IT", "I.T.", "Information Technology
    (IT)" and "People & Culture" all have to land on the same key, so
    punctuation goes and `&` becomes "and".
    """
    s = str(value or '').lower().replace('&', ' and ')
    return ' '.join(re.sub(r'[^a-z0-9]+', ' ', s).split())


# The departments the pilot ran for, with the spellings HRMS might be using
# for each. **Kept, but no longer in force** -- see PUNCH_DEPARTMENTS below.
# This is the set to copy back if the popup ever has to be narrowed again,
# and the spellings are the part that took measuring: HRMS holds whatever its
# own admin typed, so "IT", "I.T.", "Information Technology (IT)", "HR" and
# "P&C" all had to be enumerated.
PILOT_DEPARTMENTS = frozenset({
    # Information Technology
    'information technology', 'information technology it', 'it', 'it department',
    'i t', 'information systems',   # 'i t' is how "I.T." comes out of _dept_key
    # People & Culture (still "HR" in some systems -- the department was renamed,
    # the HRMS column was not necessarily updated with it).
    'people and culture', 'p and c', 'people and culture department',
    'hr', 'human resource', 'human resources', 'hr department',
})

# **Empty means every employee**, and that is the live state: the pilot was
# tested on the two departments above and opened to the whole company.
#
# Empty rather than deleted, because the department gate is the thing that
# would have to come back if the popup ever needs narrowing -- to one plant,
# to one shift -- and a mechanism that still exists is a one-line change,
# while one that was torn out has to be rewritten and re-tested under
# whatever pressure made it necessary. The master switch above is unchanged
# and is still what keeps a server that was told nothing dark.
PUNCH_DEPARTMENTS = frozenset()


def may_see_punch(user):
    """Is the popup running on this server, and may this employee see it?

    With PUNCH_DEPARTMENTS empty the second question is "yes" for everybody,
    which is the live state. The switch is still asked first, so a server
    that has not set PUNCH_POPUP_ENABLED serves nobody.
    """
    if not getattr(settings, 'PUNCH_POPUP_ENABLED', False):
        return False
    if not PUNCH_DEPARTMENTS:
        return True
    return _dept_key(getattr(user, 'department', '')) in PUNCH_DEPARTMENTS


class PunchError(RuntimeError):
    """Something stopped us reading the punch. The text is safe to show."""


def _source():
    """(url, key) for the real-time API, or (None, None) if none is set."""
    url = str(getattr(settings, 'PUNCH_API_URL', '') or '').strip()
    key = str(getattr(settings, 'PUNCH_API_KEY', '') or '').strip()
    if url and key:
        # Any dates written into the URL (?FromDate=...&ToDate=...) are
        # dropped: the request always asks for today, set in _rows().
        return url.split('?', 1)[0], key
    if hrms.is_configured():
        base = getattr(settings, 'POCKET_HRMS_BASE_URL', 'https://api.pockethrms.com').rstrip('/')
        return f'{base}{hrms.ATTENDANCE_PATH}', settings.POCKET_HRMS_TOKEN
    return None, None


def is_configured():
    return _source()[0] is not None


def _rows(employee_code, day):
    url, key = _source()
    if not url:
        raise PunchError('The attendance API is not set up on the server yet.')
    params = {'FromDate': day.isoformat(), 'ToDate': day.isoformat(),
              'Employeecode': employee_code}
    r = None
    # One quick retry: a dropped connection or a brief network blip is common
    # and usually gone a second later.
    for attempt in range(2):
        try:
            r = requests.get(url, headers={'authorization': key}, params=params, timeout=TIMEOUT)
            break
        except requests.RequestException as e:
            # The exception text can carry the URL; log the type only.
            log.warning('punch api unreachable (try %s): %s', attempt + 1, type(e).__name__)
            if attempt == 1:
                raise PunchError('Could not reach the attendance system.') from None
            time.sleep(1)
    if r.status_code != 200:
        log.warning('punch api answered HTTP %s', r.status_code)
        raise PunchError('The attendance system did not answer properly.')
    try:
        body = r.json()
    except ValueError:
        log.warning('punch api sent a non-JSON body')
        raise PunchError('The attendance system sent something unexpected.') from None
    if isinstance(body, dict):
        # Some APIs wrap the list: {"data": [...]} / {"Data": [...]}.
        body = next((v for k, v in body.items() if k.lower() in ('data', 'result', 'records')
                     and isinstance(v, list)), None)
    if not isinstance(body, list):
        raise PunchError('The attendance system sent something unexpected.')
    return body


def _field(row, name):
    """A field by name, whatever case the API uses."""
    for k, v in row.items():
        if str(k).lower() == name.lower():
            return v
    return ''


def today_punch(employee_code):
    """{'date', 'inTime', 'outTime'} for today; times are 'HH:MM' or ''."""
    today = timezone.localdate()
    key = f'punch:{employee_code}:{today.isoformat()}'
    hit = cache.get(key)
    if hit is not None:
        return hit
    code = employee_code.strip().upper()
    rows = [r for r in _rows(employee_code, today) if isinstance(r, dict)]
    # Only this employee's row: if the API ever ignored the code filter, we
    # still never hand anyone a colleague's punch.
    mine = [r for r in rows if str(_field(r, 'EmployeeCode')).strip().upper() == code]
    row = mine[0] if mine else {}
    out = {'date': today.isoformat(),
           'inTime': hrms.clock(_field(row, 'InTime')),
           'outTime': hrms.clock(_field(row, 'OutTime'))}
    cache.set(key, out, CACHE_TTL)
    return out


class MyPunchView(SessionRequiredAPIView):
    """The caller's own punch-in today, and when their 8 h 30 min ends."""

    def get(self, request):
        user = current_session(request).user
        code = (user.employee_code or '').strip()
        base = {'shiftMinutes': SHIFT_MINUTES, 'configured': is_configured(),
                'date': timezone.localdate().isoformat(), 'inTime': '', 'outTime': '',
                'shiftStart': '', 'shiftEnd': '', 'earlyMinutes': 0, 'allowed': True}
        # Outside the pilot's departments there is nothing to show and nothing
        # to explain: the popup and the profile panel both render nothing on
        # a 403, so this is what keeps the feature invisible to everyone else.
        if not may_see_punch(user):
            return Response({**base, 'allowed': False,
                             'message': 'Not available for your department yet.'}, status=403)
        if not code:
            return Response({**base, 'message': 'Your account has no employee code.'})
        if not base['configured']:
            return Response({**base, 'message': 'The attendance API is not set up on the server yet.'})
        try:
            punch = today_punch(code)
        except PunchError as e:
            return Response({**base, 'message': str(e)}, status=502)
        out = {**base, **punch}
        mins = hrms.minutes(punch['inTime'])
        if mins is not None:
            begins = max(mins, SHIFT_START)
            start = datetime.combine(timezone.localdate(), datetime.min.time()) + timedelta(minutes=begins)
            out['shiftStart'] = start.strftime('%H:%M')
            out['shiftEnd'] = (start + timedelta(minutes=SHIFT_MINUTES)).strftime('%H:%M')
            out['earlyMinutes'] = SHIFT_START - mins if mins < SHIFT_START else 0
        return Response(out)
