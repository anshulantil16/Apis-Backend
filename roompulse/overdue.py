"""Help Desk requests still not done after 2 working days, shown to the
person one step above whoever is handling them.

    GET  /api/roompulse/overdue/      -> {'items': [...]}  (oldest first)
    POST /api/roompulse/overdue/ack/  {items: [{kind, id}]}  -- "Got it"

The list is worked out each time it is asked for, so a request drops off it
the moment it is resolved. Until then it shows on every refresh or sign-in
-- until the person clicks "Got it". That is recorded (OverdueAck, per
person, per request) and the request is never alerted to them again.

What counts, at HO and at Plant:
  - room bookings still pending (bookings are HO only),
  - admin requests still pending or approved (not yet fulfilled),
  - IT tickets still pending, approved or in progress (not yet closed),
raised more than 2 working days ago. Working days skip Sundays only.
Requests raised before HO / Plant existed have no location and are left out.

Who is told: the manager the Super Admin picked for that person under Help
Desk -> Manage (AdminUser.manager_email) -- an address, chosen from the
directory, so none of the name matching below applies. Where none is
picked, the built-in default (ESCALATION below):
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
from .api_base import HelpDeskAPIView

from accounts.models import PortalUser

from .models import AdminUser, BookingRequest, OverdueAck, ResourceRequest, SupportTicket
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
    "Devender Kumar" matches "Devender Kumar" and "Devender Kumar Singh".

    Deliberately tolerant, because HRMS carries middle names the roster above
    does not. That tolerance is also why it can match TWO people, so it is
    never the last word on who may see a request -- `owner_of()` is.
    """
    have, want = set(_words(name)), _words(wanted)
    return bool(want) and all(w in have for w in want)


def desk_people():
    """-> {name: {emails}} for everyone who could hold or oversee a desk.

    The roster the super admin sets (`AdminUser`) and the company directory
    (`PortalUser`), because a name is spelt differently in the two and the
    same person must not count twice. Emails are the identity, which is the
    whole point: one person, one address, however their name is written.
    """
    people = {}
    for model in (AdminUser, PortalUser):
        for name, email in model.objects.values_list('name', 'email'):
            if name and email:
                people.setdefault(name, set()).add(email.strip().lower())
    return people


def owner_email(wanted, people=None):
    """The ONE address that answers to `wanted`, or '' for nobody.

    '' when the name matches nobody, and -- the point of this function --
    also when it matches two different people. `same_person` is a subset
    test, so the roster's "Praveen Sharma" matches both "PRAVEEN SHARMA" and
    "Praveen Kumar Sharma", who are two real people in the live directory.
    Picking either would show one of them the other's overdue requests, and a
    wrong name match does not look wrong from the outside.

    So this fails CLOSED, and it answers an ADDRESS rather than a name: who
    may read a request is then an exact comparison, never a spelling. The
    ambiguity is reported on the Super Admin overview
    (`escalation_problems`), where somebody can act on it, so failing closed
    is visible rather than silent.
    """
    hits = set()
    for name, emails in (desk_people() if people is None else people).items():
        if same_person(name, wanted):
            hits |= emails
    return hits.pop() if len(hits) == 1 else ''


def escalation_problems():
    """Configured escalation names that cannot do their job, in plain words.

    Read by the Super Admin overview. An escalation nobody receives is worth
    saying out loud: the request simply sits there and the person who should
    have been told never learns it exists.

    A rung whose handler has a manager picked under Manage is skipped: that
    default is not used any more, so reporting it would be noise -- and the
    message says to pick a manager, which they would already have done.
    Nothing is muted while even one handler still falls back to it.
    """
    people = desk_people()
    overridden = [n for n in AdminUser.objects.exclude(manager_email='')
                  .values_list('name', flat=True) if n]
    said, out = set(), []
    for (desk, location), pairs in sorted(ESCALATION.items()):
        where = 'HO' if location == 'ho' else 'Plant'
        for has_it, boss in pairs:
            if any(same_person(n, has_it) for n in overridden):
                continue                    # this rung is not in use
            for who, role in ((has_it, f'handles {desk.upper()} requests at {where}'),
                              (boss, f'is told about overdue {desk.upper()} requests at {where}')):
                if who in said:
                    continue
                hits = {e for name, emails in people.items()
                        if same_person(name, who) for e in emails}
                if not hits:
                    said.add(who)
                    out.append(f'"{who}", who {role}, is not in the directory or the Help Desk '
                               'roster, so nothing is escalated to or from them. Check the '
                               'spelling in HRMS, or pick the manager under Help Desk → Manage.')
                elif len(hits) > 1:
                    said.add(who)
                    out.append(f'"{who}", who {role}, matches {len(hits)} different people '
                               f'({", ".join(sorted(hits))}), so nothing is escalated to or '
                               'from them — one rung cannot be two people. Correct the name in '
                               'HRMS, or pick the manager under Help Desk → Manage.')
    return out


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


def overdue(viewer_email, now=None):
    """The overdue requests this person is the one to be told about.

    Identified by address, taken from the Help Desk session -- never by name,
    because two people in the directory can answer to one name and only one
    of them is owed the request.
    """
    viewer_email = (viewer_email or '').strip().lower()
    if not viewer_email:
        return []
    now = now or timezone.now()
    limit = timedelta(days=WORKING_DAYS)
    late = [(k, loc, o) for k, loc, o in open_requests()
            if working_time(o.created_at, now) >= limit]
    names = name_map([o.assigned_to_email for _, _, o in late])
    # Resolved once, against the roster, and never per row: who may see a
    # request must not depend on how many rows there happen to be.
    people = desk_people()
    picked = {a.email.lower(): a.manager_email.lower() for a in
              AdminUser.objects.exclude(manager_email='').only('email', 'manager_email')}
    # Requests this person has already clicked "Got it" on: never again.
    acked = set(OverdueAck.objects.filter(viewer_email=viewer_email)
                .values_list('kind', 'object_id'))
    owners = {}
    rows = []
    for kind, location, obj in late:
        if (kind, obj.id) in acked:
            continue
        handler = names.get((obj.assigned_to_email or '').lower()) or obj.assigned_to_name or ''
        handler_email = (obj.assigned_to_email or '').strip().lower()
        if handler_email in picked:
            # The manager picked under Manage: already an address.
            owner = picked[handler_email]
        else:
            boss = escalate_to(kind, location, handler)
            if not boss:
                continue
            if boss not in owners:
                owners[boss] = owner_email(boss, people)
            owner = owners[boss]
        # No single person answers to that name, so nobody is told -- rather
        # than two people being, one of whom has no business reading this.
        # The comparison is on addresses, so it cannot turn on a spelling.
        if not owner or owner != viewer_email:
            continue
        if (obj.assigned_to_email or '').strip().lower() == owner:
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


class OverdueListView(HelpDeskAPIView):
    def get(self, request):
        if (err := require_signed_in(request)):
            return err
        _, email = actor_role(request)
        return Response({'items': overdue(email)})


class OverdueAckView(HelpDeskAPIView):
    """POST {items: [{kind, id}]} -- "Got it" on the overdue popup.

    The viewer comes from the Help Desk session, never the body. Only
    requests that are on the viewer's OWN overdue list right now are
    recorded; anything else in the body is ignored, so nobody can write rows
    about requests that are not theirs."""
    def post(self, request):
        if (err := require_signed_in(request)):
            return err
        _, email = actor_role(request)
        email = (email or '').strip().lower()
        if not email:
            return Response({'acknowledged': 0})
        asked = set()
        for it in (request.data.get('items') or [])[:200]:
            try:
                asked.add((str(it.get('kind')), int(it.get('id'))))
            except (AttributeError, TypeError, ValueError):
                continue
        mine = {(r['kind'], r['id']) for r in overdue(email)}
        n = 0
        for kind, oid in asked & mine:
            _, made = OverdueAck.objects.get_or_create(viewer_email=email, kind=kind, object_id=oid)
            n += made
        return Response({'acknowledged': n})
