"""Writing the notices behind Help Desk's bell (see notices.py for the API).

ONE case, for now:

    somebody raises a room booking / admin request / IT ticket
    -> the desk APPROVES it
    -> the SAME person who raised it then cancels it
    => the desk is told: the person it is assigned to, and whoever approved
       it, if that is somebody else.

Nothing else reaches the bell -- not a pending request withdrawn before
anyone looked at it, not the desk cancelling, not any other step. Those
still send their usual emails (notify.py).

Who is told is decided here, from the request itself, never from anything
the browser sends; nobody is told about what they did themselves.

Never raises: a notice that cannot be written must not stop the cancel,
the same promise notify._safe makes for mail.
"""
import logging

from .models import HelpDeskNotice
from .people import name_map
from .timefmt import span

log = logging.getLogger(__name__)

NOUN = {'booking': 'Room booking', 'resource': 'Admin request', 'ticket': 'IT ticket'}


def who(email, fallback=''):
    email = (email or '').strip()
    if not email:
        return fallback
    return name_map([email]).get(email.lower()) or fallback or email


def what(kind, obj):
    """One line naming the request."""
    if kind == 'booking':
        return f'{obj.room} · {obj.date:%a %d %b}, {span(obj.start_time, obj.end_time)}'
    if kind == 'resource':
        return f'#{obj.id} {obj.item_name}'
    return f'#{obj.id} {obj.subject}'


def approved_then_cancelled(kind, obj, was_status, approved_by, actor_email):
    """Call right after a cancel. `was_status` and `approved_by` are the
    request's status and reviewed_by from BEFORE the cancel (the cancel
    overwrites reviewed_by with the canceller)."""
    try:
        actor = (actor_email or '').strip().lower()
        requester = (obj.requested_by_email or '').strip().lower()
        if was_status != 'approved' or not actor or actor != requester:
            return
        approver = (approved_by or '').strip().lower()
        to = []
        for e in ((obj.assigned_to_email or '').strip().lower(), approver):
            if e and e != actor and e not in to:
                to.append(e)
        by = who(requester, obj.requested_by_name)
        body = (f'{what(kind, obj)} — Cancelled by {by}, who raised it, after it was approved'
                + (f' by {who(approver)}.' if approver else '.'))
        for e in to:
            HelpDeskNotice.objects.create(
                recipient_email=e, kind=kind, object_id=obj.id, action='cancelled',
                title=f'{NOUN[kind]} cancelled after approval'[:200],
                body=body[:500], actor_name=by[:200])
    except Exception:                      # pragma: no cover - logged, not raised
        log.exception('could not record a help desk notice')
