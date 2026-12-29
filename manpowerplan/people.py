"""The named people the signed budget is made of, and who of them is here.

`BudgetLine` says Filling is allowed 85 contract workers. `RosterEntry` says
which 85. This module is what turns the second into an answer: it fills the
roster from what we can be certain of, and it matches the roster against the
morning's punch feed so a sub-department reads

    85 allowed · 85 named · 61 swiped in

instead of a single number with nothing behind it.

**Why this is worth having at all.** The portal directory holds 664 accounts
and 50 of them are the plant's RK codes. The signed sheet holds those plus
roughly four hundred C-coded contract workers with no account, no email and
nothing in this portal that knows they exist. They are most of the plant. Up
to now every figure in this tool about them was a figure about what they were
*allowed to be*, and nothing could say whether a single one of them turned up.

**The two sources are never merged silently.** `sync_from_directory()` writes
only `DIRECTORY` rows and only touches rows it wrote; the signed sheet's rows
are somebody's signature on a printout and a nightly job must not edit them.
Where the two disagree about a person -- a different sub-department, a
different designation -- that is a fact worth putting on a screen, and
`conflicts()` is what finds it. It is not a fact for a script to resolve.
"""
import logging

from django.utils import timezone

from accounts.models import PortalUser

from .models import FY, Department, RosterEntry, key
from .workforce import board

log = logging.getLogger(__name__)


def _index():
    """Department match keys to the department. First row wins, as elsewhere."""
    out = {}
    for d in Department.objects.filter(active=True):
        for k in d.match_keys():
            out.setdefault(k, d)
    return out


def sync_from_directory(fy=FY):
    """Rebuild the DIRECTORY half of the roster from `accounts.PortalUser`.

    Returns {'written', 'removed', 'unmatched'}.

    Every active account whose department text matches a department in the
    master becomes a roster row marked DIRECTORY and `name_confirmed`, because
    the directory is maintained by HR and is the best spelling of a name this
    system has.

    A person already on the roster from the **signed sheet** is left alone:
    their row is the signed one and keeps its sub-department, which the sheet
    knows and the directory does not. The directory's contribution in that
    case is confirming the name, which happens at read time against the code.
    """
    index = _index()
    # Sheet rows AND hand-entered rows are both off limits: each exists
    # because somebody knows something the directory does not.
    sheet_codes = set(
        RosterEntry.objects.filter(fy=fy)
        .exclude(source=RosterEntry.DIRECTORY)
        .exclude(code=None).exclude(code='').values_list('code', flat=True))

    seen, unmatched, written = set(), {}, 0
    for u in PortalUser.objects.filter(is_active=True):
        code = (u.employee_code or '').strip()
        if not code or code in sheet_codes:
            continue
        text = (u.department or '').strip()
        dept = index.get(key(text)) if text else None
        if not dept:
            if text:
                unmatched[text] = unmatched.get(text, 0) + 1
            continue
        seen.add(code)
        _, made = RosterEntry.objects.update_or_create(
            fy=fy, code=code,
            defaults={
                'department': dept,
                'name': (u.name or '').strip(),
                'designation': (u.designation or '').strip(),
                # The directory has no sub-department and must not invent
                # one: a blank here reads as "not filed yet", which is true,
                # where a guess would read as signed placement.
                'sub_dept': '',
                'roll': RosterEntry.ON_ROLL,
                'source': RosterEntry.DIRECTORY,
                'name_confirmed': True,
            })
        written += 1 if made else 0

    # Only ever its own rows. A sheet row is never swept up by this.
    stale = RosterEntry.objects.filter(fy=fy, source=RosterEntry.DIRECTORY).exclude(code__in=seen)
    removed = stale.count()
    stale.delete()

    return {'written': written, 'matched': len(seen), 'removed': removed,
            'unmatched': sorted(unmatched.items(), key=lambda kv: (-kv[1], kv[0]))}


def _punch_index(day=None, refresh=False):
    """Employee code to today's punch row, plus whether the feed was usable.

    Returns (by_code, partial). `partial` true means the punch feed could not
    be read at all, and nobody may be called absent on the strength of it.
    """
    data = board(day=day, refresh=refresh)
    by_code = {}
    for p in data['people']:
        code = (p.get('code') or '').strip()
        if code:
            by_code[code] = p
    return by_code, data['partial'], data['date']


def summarise(fy=FY, department_ids=None, day=None, refresh=False):
    """The roster, folded by department and sub-department, against today.

    `department_ids` is the caller's scope, exactly as everywhere else here:
    None means the whole plant, a list means those departments and no others.

    Every count is of the rows in scope. `present` is None rather than 0
    wherever the punch feed could not be read -- a roster of four hundred
    people all showing nought present would read as a plant that did not
    open, which is a far worse lie than an honest blank.
    """
    rows = RosterEntry.objects.filter(fy=fy).select_related('department')
    if department_ids is not None:
        rows = rows.filter(department_id__in=department_ids)
    rows = list(rows)

    punches, partial, asof = _punch_index(day=day, refresh=refresh)
    # Names the directory can confirm, looked up once rather than per row.
    known = {
        (u.employee_code or '').strip(): (u.name or '').strip()
        for u in PortalUser.objects.filter(is_active=True).only('employee_code', 'name')
        if (u.employee_code or '').strip()
    }

    depts = {}
    for r in rows:
        d = depts.setdefault(r.department_id, {
            'id': r.department_id, 'code': r.department.code, 'name': r.department.name,
            'named': 0, 'onRoll': 0, 'contract': 0, 'present': 0, 'matchedDirectory': 0,
            'unconfirmedNames': 0, 'noCode': 0, 'subDepartments': {},
        })
        sub = d['subDepartments'].setdefault(r.sub_dept or '', {
            'subDept': r.sub_dept or '', 'named': 0, 'onRoll': 0, 'contract': 0,
            'present': 0, 'people': [],
        })

        code = (r.code or '').strip()
        confirmed = code in known
        punch = punches.get(code) if code else None
        here = bool(punch and punch.get('inTime'))

        d['named'] += 1
        sub['named'] += 1
        if r.roll == RosterEntry.OFF_ROLL:
            d['contract'] += 1
            sub['contract'] += 1
        else:
            d['onRoll'] += 1
            sub['onRoll'] += 1
        if confirmed:
            d['matchedDirectory'] += 1
        if not r.name_confirmed and not confirmed:
            d['unconfirmedNames'] += 1
        if not code:
            d['noCode'] += 1
        if here:
            d['present'] += 1
            sub['present'] += 1

        sub['people'].append({
            'code': code,
            # The directory's spelling wins where it has one: the sheet is a
            # scan of a printout and this is a colleague's name.
            'name': known.get(code) or r.name,
            'designation': r.designation,
            'roll': r.roll,
            'source': r.source,
            'nameConfirmed': bool(confirmed or r.name_confirmed),
            'inDirectory': confirmed,
            'inTime': (punch or {}).get('inTime') or '',
            'present': None if partial else here,
        })

    out = []
    for d in depts.values():
        d['subDepartments'] = sorted(
            d['subDepartments'].values(),
            key=lambda s: (s['subDept'] == '', s['subDept']))
        for s in d['subDepartments']:
            s['people'].sort(key=lambda p: (p['name'] or p['code'] or '').lower())
        if partial:
            d['present'] = None
            for s in d['subDepartments']:
                s['present'] = None
        out.append(d)
    out.sort(key=lambda d: d['name'])

    totals = {
        'named': sum(d['named'] for d in out),
        'onRoll': sum(d['onRoll'] for d in out),
        'contract': sum(d['contract'] for d in out),
        'matchedDirectory': sum(d['matchedDirectory'] for d in out),
        'unconfirmedNames': sum(d['unconfirmedNames'] for d in out),
        'noCode': sum(d['noCode'] for d in out),
        'present': None if partial else sum(d['present'] or 0 for d in out),
        'departments': len(out),
    }
    return {
        'fy': fy, 'asOf': asof, 'today': timezone.localdate().isoformat(),
        'departments': out, 'totals': totals,
        'punchFeedPartial': partial,
        # True once anything has been loaded from the signed workbook. Until
        # then the roster is the directory alone, which is the on-roll
        # population and misses every contract worker -- and the screen has
        # to say so rather than presenting a short list as the plant.
        'sheetLoaded': RosterEntry.objects.filter(fy=fy, source=RosterEntry.SHEET).exists(),
    }


def conflicts(fy=FY):
    """Where the signed sheet and the directory disagree about a person.

    Not resolved here and deliberately not resolvable here: one of the two is
    a document with a signature on it and the other is a live system, and
    which is right depends on what changed and when. This finds them so a
    human can look.
    """
    sheet = {r.code: r for r in RosterEntry.objects.filter(fy=fy, source=RosterEntry.SHEET)
             .exclude(code=None).exclude(code='').select_related('department')}
    if not sheet:
        return []
    out = []
    for u in PortalUser.objects.filter(is_active=True,
                                       employee_code__in=list(sheet)):
        r = sheet[(u.employee_code or '').strip()]
        theirs = key(u.department or '')
        if theirs and theirs not in r.department.match_keys():
            out.append({
                'code': r.code, 'sheetName': r.name, 'directoryName': (u.name or '').strip(),
                'sheetDepartment': r.department.name,
                'directoryDepartment': (u.department or '').strip(),
            })
    return sorted(out, key=lambda c: c['code'])
