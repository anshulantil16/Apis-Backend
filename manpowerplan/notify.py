"""Telling people a request is waiting on them.

The ladder is the whole of this tool — RM, HOD, Plant Head, HR — and until
now the only way to learn that something had reached your rung was to open
the tool and look. Nobody looks. The Analytics screen grew a "sitting the
longest" card for exactly that reason, which is a way of measuring the
problem rather than fixing it: on the first real data a request can sit for
days on a rung whose holder does not know it exists.

**One mail per move, to the side the move is news for.**

    raised      -> everyone who holds the rung it landed on (here is work),
                   and the person who raised it (it is with so-and-so)
    approved    -> the raiser, and the next rung's holders if there is one
    fully done  -> the raiser only. The last rung IS HR, so the person who
                   would be told is the person who just signed.
    rejected    -> the raiser, with the reason
    withdrawn   -> whoever was holding it, so they stop looking at it
    joined      -> the raiser: their people are on the roll
    reminded    -> the rung's holders again, on purpose

**Nobody is ever mailed about something they did themselves.** Every function
here filters the actor out of its own recipient list, so an HOD who also
holds the RM rung does not mail himself on the way past.

**A mail that fails must never fail the request.** Approving headcount and
telling somebody about it are two different jobs and SMTP is the one of them
allowed to be unavailable; `_safe` wraps every entry point, so the worst a
dead mail server does is leave a line in the log while the request moves
exactly as it should. Over SMTP the send goes on a thread — a plant head
clearing eight requests should not wait sixteen seconds for Gmail.

Same shape as `roompulse/notify.py` deliberately: one plumbing pattern for
intranet mail, so a fix to either is a fix anybody can find.
"""
import logging
import threading

from django.conf import settings
from django.core.mail import EmailMessage

from .models import DeptRole, Requisition, approvers

log = logging.getLogger(__name__)

SIGN_OFF = '-- APIS Manpower Planning'


# -- plumbing -------------------------------------------------------------

def _sender():
    """The address the rest of the intranet's mail comes from, resolved the
    same way, so this does not arrive as a second unknown sender."""
    return (getattr(settings, 'OFFER_LETTER_EMAIL_HOST_USER', None)
            or settings.EMAIL_HOST_USER or settings.DEFAULT_FROM_EMAIL)


def _link_line():
    """The intranet's front door and deliberately not a deep link: the
    frontend has no router, so anything after the host lands on nothing."""
    base = (getattr(settings, 'PORTAL_BASE_URL', '') or '').rstrip('/')
    return f'Open the intranet and go to Manpower Planning: {base}' if base else ''


def _in_background():
    return 'smtp' in (getattr(settings, 'EMAIL_BACKEND', '') or '')


def _deliver(to, subject, body):
    try:
        EmailMessage(subject=subject, body=body,
                     from_email=_sender(), to=[to]).send(fail_silently=False)
    except Exception:
        log.exception('Manpower Planning: could not notify %s -- %s', to, subject)


def _post(to, subject, lines):
    """One address, one mail.

    Several approvers get their own copy rather than appearing in each
    other's To line: who holds a rung is a matter of fact but a To line full
    of plant heads invites a reply-all about one department's headcount.
    """
    to = (to or '').strip().lower()
    if not to or '@' not in to:
        return
    parts = [l for l in lines if l is not None]
    link = _link_line()
    if link:
        parts += ['', link]
    parts += ['', SIGN_OFF]
    body = '\n'.join(parts).strip() + '\n'
    subject = subject[:120]
    if _in_background():
        threading.Thread(target=_deliver, args=(to, subject, body), daemon=True).start()
    else:
        _deliver(to, subject, body)


def _safe(fn):
    """Nothing in here is worth a 500 on a request that has already moved."""
    def wrapper(*a, **kw):
        try:
            return fn(*a, **kw)
        except Exception:
            log.exception('Manpower Planning: notification %s failed', fn.__name__)
    wrapper.__name__ = fn.__name__
    wrapper.__doc__ = fn.__doc__
    return wrapper


# -- what a request looks like in a mail ----------------------------------

def _facts(req):
    """The request as a short block. Everything an approver needs to decide
    without opening anything — if the mail does not carry the justification
    it is a notification that a notification exists."""
    lines = [
        f'Request:       {req.number}',
        f'Department:    {req.department.name}'
        + (f' / {req.sub_dept}' if req.sub_dept else ''),
        f'People:        {req.count}',
        f'Kind:          {req.get_kind_display()}',
        f'Shift:         {dict(Requisition.SHIFTS).get(req.shift, req.shift)}',
        f'Needed:        {req.from_date:%d-%m-%Y} to {req.to_date:%d-%m-%Y}',
        f'Raised by:     {req.raised_by_name or "somebody"}',
    ]
    if req.priority == Requisition.URGENT:
        lines.insert(0, 'MARKED URGENT')
    if req.justification:
        lines += ['', 'Why:', req.justification.strip()[:800]]
    return lines


def _stage_holders(req, exclude=None):
    """Everyone who can decide the rung this request is on now, minus the
    person who just acted. An empty list is a real answer: a rung with nobody
    on it blocks the request, which the raise form already refuses, but a
    holder can be removed afterwards."""
    if req.status != Requisition.PENDING or not req.stage:
        return []
    out = approvers(req.stage, req.department)
    return [u for u in out if not (exclude and u.pk == exclude.pk)]


def _ask(req, people, opening):
    label = dict(DeptRole.ROLES).get(req.stage, 'approver')
    # `replace`, not `format`: part of the opening is a person's name and a
    # stray brace in one would throw rather than send.
    opening = opening.replace('{role}', label)
    for u in people:
        _post(u.email,
              f'{req.number}: {req.count} for {req.department.name} needs your approval',
              [f'Dear {u.name.split()[0] if u.name else "colleague"},', '',
               opening, '', *_facts(req)])


# -- the moves ------------------------------------------------------------

@_safe
def raised(req, raiser):
    """A new request: the rung it landed on, and an acknowledgement back."""
    _ask(req, _stage_holders(req, exclude=raiser),
         'A manpower request has reached you as {role} and is waiting on your approval.')
    if raiser and raiser.email:
        where = (f'It is now with the {dict(DeptRole.ROLES).get(req.stage, "approver")}.'
                 if req.status == Requisition.PENDING
                 else f'It is {req.get_status_display().lower()}.')
        _post(raiser.email, f'{req.number}: your manpower request has been raised',
              [f'Dear {raiser.name.split()[0] if raiser.name else "colleague"},', '',
               f'Your manpower request has been raised. {where}', '', *_facts(req)])


@_safe
def decided(req, step, actor):
    """One rung has signed. Tell the raiser what happened, and the next rung
    that it is now their turn."""
    raiser = req.raised_by
    role = step.get_role_display()
    if raiser and raiser.email and raiser.pk != (actor.pk if actor else None):
        first = raiser.name.split()[0] if raiser.name else 'colleague'
        if req.status == Requisition.REJECTED:
            body = [f'Dear {first},', '',
                    f'Your manpower request has been rejected by the {role}'
                    + (f' ({step.by_name})' if step.by_name else '') + '.']
            if step.note:
                body += ['', 'Reason:', step.note.strip()]
        elif req.status == Requisition.APPROVED:
            body = [f'Dear {first},', '',
                    'Your manpower request has been approved all the way through. '
                    'HR will record the people as they join.']
        else:
            body = [f'Dear {first},', '',
                    f'The {role} has approved your manpower request. It is now with the '
                    f'{dict(DeptRole.ROLES).get(req.stage, "next approver")}.']
            if step.note:
                body += ['', f'The {role} noted:', step.note.strip()]
        _post(raiser.email,
              f'{req.number}: {req.get_status_display().lower()}'
              + (f' at {role}' if req.status == Requisition.PENDING else ''),
              body + ['', *_facts(req)])

    _ask(req, _stage_holders(req, exclude=actor),
         'A manpower request has reached you as {role} and is waiting on your approval.')


@_safe
def withdrawn(req, step_role, by):
    """The raiser took it back. The people who were holding it are the ones
    this is news for — otherwise it simply vanishes off their list."""
    for u in [u for u in approvers(step_role, req.department)
              if not (by and u.pk == by.pk)]:
        _post(u.email, f'{req.number}: withdrawn by the person who raised it',
              [f'Dear {u.name.split()[0] if u.name else "colleague"},', '',
               f'{req.raised_by_name or "The person who raised it"} has withdrawn this '
               'request, so there is nothing for you to decide.', '', *_facts(req)])


@_safe
def filled(req, was, now, by):
    """HR has recorded joiners. The department that asked is the one waiting
    to hear it."""
    raiser = req.raised_by
    if not (raiser and raiser.email) or (by and raiser.pk == by.pk):
        return
    outstanding = max(req.count - now, 0)
    tail = ('All the approved people are now on the roll.' if outstanding == 0
            else f'{outstanding} of the {req.count} approved are still to join.')
    _post(raiser.email, f'{req.number}: {now} of {req.count} have joined',
          [f'Dear {raiser.name.split()[0] if raiser.name else "colleague"},', '',
           f'HR has recorded {now} of the {req.count} approved people as joined'
           + (f' (it was {was}).' if was != now else '.'), tail, '', *_facts(req)])


@_safe
def reminded(req, by):
    """Somebody has nudged the rung holding it. The mail says who asked, so
    it is a person following up and not a system that has started nagging."""
    who = by.name if by else 'Somebody'
    _ask(req, _stage_holders(req, exclude=by),
         'A manpower request is still waiting on you as {role}. '
         + f'{who} has asked for it to be looked at.')
