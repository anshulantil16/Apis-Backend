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

The shift is 8 h 30 min from the punch-in; the browser counts down to that
and raises the "shift complete" popup itself, so this is fetched once when
the intranet opens, not polled.
"""
import logging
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
TIMEOUT = 20
# Today's punch changes only when the employee swipes, so a short cache
# means opening the intranet five times costs one request, not five.
CACHE_TTL = 3 * 60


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
                'shiftEnd': ''}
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
            start = datetime.combine(timezone.localdate(), datetime.min.time()) + timedelta(minutes=mins)
            out['shiftEnd'] = (start + timedelta(minutes=SHIFT_MINUTES)).strftime('%H:%M')
        return Response(out)
