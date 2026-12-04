"""Help Desk requests still not done after 2 working days, shown to the
person one step above whoever is handling them.

    GET /api/roompulse/overdue/  -> {'items': [...]}  (oldest first)

Nothing is stored. The list is worked out each time it is asked for, so a
request drops off it the moment it is resolved, and it shows again on every
refresh or sign-in until then -- which is what "Got it" on the popup relies
on: it closes the popup for now, it does not hide the request.

What counts, at HO and at Plant:
  - room bookings still pending (bookings are HO only),
  - admin requests still pending or approved (not yet fulfilled),
  - IT tickets still pending, approved or in progress (not yet closed),
raised more than 2 working days ago. Working days skip Sundays only.
Requests raised before HO / Plant existed have no location and are left out.

Who is told (ESCALATION below):
  HO IT ticket with Kunal Parewa                      -> Devender Kumar
  HO IT ticket with Devender Kumar                    -> Pankaj Tripathi
  HO admin / room booking with Kanchan Juneja
                            or Shobhit Verma          -> Pankaj Tripathi
  Plant IT ticket with Ravi Sharma                    -> Praveen Sharma
  Plant admin request with Amandeep                   -> Praveen Sharma
A request with anybody else tells nobody.

Who may see a request is decided from the Help Desk session (views/perms.py),
never from anything in the request. People are matched by their name in the
company directory. Everybody else gets an empty list, not an error.
"""
from datetime import datetime, time, timedelta

from django.utils import timezone
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import BookingRequest, ResourceRequest, SupportTicket
from .notice_store import NOUN, what
from .people import name_map
from .views.perms import actor_role, require_signed_in

WORKING_DAYS = 2
DAY = timedelta(days=1)


def working_time(start, end):
    """Time between two moments, leaving out Sundays (India time)."""
    start, end = timezone.localtime(start), timezone.localtime(end)
    if end <= start:
        return timedelta(0)
    total = timedelta(0)
    cursor = start
    while cursor < end:
        midnight = datetime.combine(cursor.date() + DAY, time.min, tzinfo=cursor.tzinfo)
        step_end = min(midnight, end)
        if cursor.weekday() != 6:          # 6 = Sunday
            total += step_end - cursor
        cursor = step_end
    return total


PANKAJ, DEVENDER, PRAVEEN = 'Pankaj Tripathi', 'Devender Kumar', 'Praveen Sharma'

# (desk, location) -> [(who has it, who is told)]. Only these people; a
# request with anybody else tells nobody.
ESCALATION = {
    ('it', 'ho'):       [('Kunal Parewa', DEVENDER), (DEVENDER, PANKAJ)],
    ('admin', 'ho'):    [('Kanchan Juneja', PANKAJ), ('Shobhit Verma', PANKAJ)],
    ('it', 'plant'):    [('Ravi Sharma', PRAVEEN)],
    ('admin', 'plant'): [('Amandeep', PRAVEEN)],
}


def escalate_to(kind, location, handler):
    """Name of who is told about an overdue request, or '' for nobody."""
    desk = 'it' if kind == 'ticket' else 'admin'    # bookings are Admin's
    for has_it, boss in ESCALATION.get((desk, location), []):
        if same_person(handler, has_it):
            return boss
    return ''


def _words(name):
    return (name or '').lower().replace('.', ' ').split()


def same_person(name, wanted):
    """A directory name is the wanted one if it has all of its words:
    "Devender Kumar" matches "Devender Kumar" and "Devender Kumar Singh"."""
    have, want = set(_words(name)), _words(wanted)
    return bool(want) and all(w in have for w in want)


def open_requests():
    """(kind, location, obj) for every request that is still not done."""
    yield from (('booking', 'ho', b) for b in
                BookingRequest.objects.filter(status='pending').select_related('room'))
    yield from (('resource', r.location, r) for r in
                ResourceRequest.objects.filter(location__in=('ho', 'plant'),
                                               status__in=('pending', 'approved')))
    yield from (('ticket', t.location, t) for t in
                SupportTicket.objects.filter(location__in=('ho', 'plant'),
                                             status__in=('pending', 'approved', 'in_progress')))


def overdue(viewer_name, now=None):
    """The overdue requests this person is the one to be told about."""
    if not viewer_name:
        return []
    now = now or timezone.now()
    limit = timedelta(days=WORKING_DAYS)
    late = [(k, loc, o) for k, loc, o in open_requests()
            if working_time(o.created_at, now) >= limit]
    names = name_map([o.assigned_to_email for _, _, o in late])
    rows = []
    for kind, location, obj in late:
        handler = names.get((obj.assigned_to_email or '').lower()) or obj.assigned_to_name or ''
        boss = escalate_to(kind, location, handler)
        if not boss or not same_person(viewer_name, boss):
            continue
        if handler and same_person(handler, boss):
            continue                        # it is with them already
        spent = working_time(obj.created_at, now)
        rows.append({
            'kind': kind, 'id': obj.id, 'location': 'HO' if location == 'ho' else 'Plant',
            'title': f'{NOUN[kind]} not resolved in {WORKING_DAYS} days',
            'what': what(kind, obj),
            'status': obj.get_status_display(),
            'raised_by': obj.requested_by_name or '',
            'assigned_to': handler or 'Not assigned',
            'raised': timezone.localtime(obj.created_at).strftime('%d %b, %I:%M %p'),
            'working_days': spent.days,
            '_at': obj.created_at,
        })
    rows.sort(key=lambda r: r['_at'])
    for r in rows:
        del r['_at']
    return rows


class OverdueListView(APIView):
    def get(self, request):
        if (err := require_signed_in(request)):
            return err
        _, email = actor_role(request)
        email = (email or '').strip().lower()
        return Response({'items': overdue(name_map([email]).get(email, ''))})
