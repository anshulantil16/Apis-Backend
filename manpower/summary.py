"""What the Plant Manpower dashboard shows, worked out once on the server.

Every figure a screen draws is computed here, for the same reason the
attendance tool computes its own: a number on a card, the same number in a
chart and the same number in an export cannot be allowed to disagree, and
they will the moment two of them are derived separately.

A person is identified by their employee number where they have one, and
by name where they do not -- four code formats appear in the real
registers and some rows carry none at all, so neither alone counts people
correctly. Counting rows instead would count a fortnight of one man as
fourteen people.
"""
from collections import defaultdict
from decimal import Decimal

ZERO = Decimal('0')
# A shift starting at or after this hour, or before 06:00, is a night shift.
NIGHT_FROM = 18
NIGHT_UNTIL = 6


def _f(value):
    """A Decimal as a float for JSON, to two places. None stays None."""
    return None if value is None else round(float(value), 2)


def person_key(row):
    code = (row.employee_code or '').strip().upper()
    return code or ('name:' + (row.employee_name or '').strip().upper())


def build(rows):
    """rows: an iterable of ManpowerRow, already filtered. -> the payload."""
    rows = list(rows)
    if not rows:
        return {'empty': True, 'headline': _headline([]), 'byDepartment': [], 'byDate': [],
                'byPerson': [], 'byDesignation': [], 'shifts': _shifts([]), 'issues': []}

    return {
        'empty': False,
        'headline': _headline(rows),
        'byDepartment': _by_department(rows),
        'byDate': _by_date(rows),
        'byPerson': _by_person(rows),
        'byDesignation': _by_designation(rows),
        'shifts': _shifts(rows),
        'issues': _issues(rows),
    }


def _headline(rows):
    if not rows:
        return {'people': 0, 'rows': 0, 'days': 0, 'departments': 0, 'totalHours': 0,
                'extraHours': 0, 'shiftHours': 0, 'extraShare': 0, 'avgHoursPerDay': 0,
                'weekOffRows': 0, 'weekOffHours': 0, 'flagged': 0,
                'from': None, 'to': None}
    dates = {r.work_date for r in rows}
    total = sum((r.total_hours for r in rows), ZERO)
    extra = sum((r.extra_hours for r in rows), ZERO)
    off = [r for r in rows if r.is_week_off]
    return {
        'people': len({person_key(r) for r in rows}),
        'rows': len(rows),
        'days': len(dates),
        'departments': len({(r.department or 'Not stated').strip() for r in rows}),
        'totalHours': _f(total),
        'extraHours': _f(extra),
        'shiftHours': _f(total - extra),
        # What share of the hours worked was beyond the rostered shift. This
        # is the figure the plant heads asked for in one word: how much of
        # the month was overtime.
        'extraShare': _f(extra / total * 100) if total else 0,
        'avgHoursPerDay': _f(total / len(rows)),
        # Days somebody came in on their weekly off. Counted separately
        # because it is the cost nobody sees in a monthly hours figure.
        'weekOffRows': len(off),
        'weekOffHours': _f(sum((r.total_hours for r in off), ZERO)),
        'flagged': sum(1 for r in rows if r.issues),
        'from': min(dates).isoformat(),
        'to': max(dates).isoformat(),
    }


def _group(rows, label):
    buckets = defaultdict(list)
    for r in rows:
        buckets[label(r)].append(r)
    return buckets


def _by_department(rows):
    out = []
    for name, group in _group(rows, lambda r: (r.department or '').strip() or 'Not stated').items():
        total = sum((r.total_hours for r in group), ZERO)
        extra = sum((r.extra_hours for r in group), ZERO)
        people = len({person_key(r) for r in group})
        out.append({
            'department': name, 'people': people, 'rows': len(group),
            'totalHours': _f(total), 'extraHours': _f(extra),
            'extraShare': _f(extra / total * 100) if total else 0,
            # Hours per person over the whole window, so two departments of
            # different size are comparable at a glance.
            'hoursPerPerson': _f(total / people) if people else 0,
            'weekOffRows': sum(1 for r in group if r.is_week_off),
            'flagged': sum(1 for r in group if r.issues),
        })
    return sorted(out, key=lambda d: d['totalHours'], reverse=True)


def _by_date(rows):
    out = []
    for day, group in _group(rows, lambda r: r.work_date).items():
        total = sum((r.total_hours for r in group), ZERO)
        extra = sum((r.extra_hours for r in group), ZERO)
        out.append({
            'date': day.isoformat(),
            'people': len({person_key(r) for r in group}),
            'totalHours': _f(total), 'extraHours': _f(extra),
            'weekOffRows': sum(1 for r in group if r.is_week_off),
            # Sunday is the weekly off here; Saturday is a working day.
            'isSunday': day.weekday() == 6,
        })
    return sorted(out, key=lambda d: d['date'])


def _by_person(rows):
    out = []
    for _key, group in _group(rows, person_key).items():
        first = group[0]
        total = sum((r.total_hours for r in group), ZERO)
        extra = sum((r.extra_hours for r in group), ZERO)
        out.append({
            'name': first.employee_name, 'code': first.employee_code,
            'department': (first.department or '').strip() or 'Not stated',
            'designation': first.designation,
            'days': len({r.work_date for r in group}),
            'totalHours': _f(total), 'extraHours': _f(extra),
            'weekOffDays': len({r.work_date for r in group if r.is_week_off}),
            'longestDay': _f(max(r.total_hours for r in group)),
            'nights': sum(1 for r in group if _is_night(r)),
            'flagged': sum(1 for r in group if r.issues),
        })
    return sorted(out, key=lambda p: p['extraHours'], reverse=True)


def _by_designation(rows):
    out = []
    for name, group in _group(rows, lambda r: (r.designation or '').strip() or 'Not stated').items():
        total = sum((r.total_hours for r in group), ZERO)
        out.append({'designation': name, 'people': len({person_key(r) for r in group}),
                    'rows': len(group), 'totalHours': _f(total),
                    'extraHours': _f(sum((r.extra_hours for r in group), ZERO))})
    return sorted(out, key=lambda d: d['totalHours'], reverse=True)


def _is_night(row):
    if row.shift_start is None:
        return False
    return row.shift_start.hour >= NIGHT_FROM or row.shift_start.hour < NIGHT_UNTIL


def _shifts(rows):
    """Day against night, and when people actually start.

    The start hour is read from the shift text, so rows whose shift could
    not be read are reported as unknown rather than counted as days --
    silently folding them into one side is how a night-shift plant looks
    like a day-shift one.
    """
    known = [r for r in rows if r.shift_start is not None]
    night = [r for r in known if _is_night(r)]
    starts = defaultdict(int)
    for r in known:
        starts[r.shift_start.hour] += 1
    return {
        'night': len(night), 'day': len(known) - len(night),
        'unknown': len(rows) - len(known),
        'nightHours': _f(sum((r.total_hours for r in night), ZERO)),
        'startHours': [{'hour': h, 'rows': starts[h]} for h in sorted(starts)],
        'longestSpan': max((r.span_minutes for r in known if r.span_minutes), default=None),
    }


def _issues(rows):
    """Every kind of problem found, with how many rows carry it.

    Grouped rather than listed row by row: "Total 8.00 should be 16.50"
    repeated four hundred times is not a finding, and "400 rows where the
    total follows neither rule" is.

    The kinds are deliberately separate because they are acted on by
    different people. A missing remark is paperwork for the plant clerk; a
    total that follows neither rule is arithmetic somebody has to go back
    to the shift in-charge about; a missing employee number is what stops
    the row joining to HRMS or Saviour.
    """
    kinds = [
        ('unreadable', 'An hours figure could not be read',
         'A typo in one of the hours cells, so the row counts no hours at all. '
         'The figure is never guessed at — "10..5" is 10.5 or 10.05 and nothing '
         'here can tell which.'),
        ('total', 'Total follows neither rule',
         'Neither shift + extra on a working day nor extra alone on a weekly off.'),
        ('remark', 'The weekly off is not written down',
         'Totalled one way and marked the other. The Remark column is what says '
         'which day was somebody\'s weekly off.'),
        ('span', 'Total disagrees with the shift times',
         'More than an hour and a half between the hours credited and the hours '
         'between the two times typed.'),
        ('shift', 'Shift time could not be read',
         'The hours on site could not be checked for these rows.'),
        ('code', 'No employee number',
         'These rows cannot be matched back to HRMS or Saviour.'),
        ('hours', 'No hours recorded', 'The row is there but the total is nil.'),
    ]
    counts = defaultdict(int)
    for r in rows:
        for text in (r.issues or []):
            counts[_kind(text)] += 1
    return sorted(
        [{'key': key, 'label': label, 'why': why, 'rows': counts[key]}
         for key, label, why in kinds if counts.get(key)],
        key=lambda i: i['rows'], reverse=True)


def _kind(text):
    """Which bucket one of sheet.check()'s sentences belongs in.

    Matched on the sentence rather than carried alongside it, so that the
    wording stays in one place -- sheet.py writes what the plant reads, and
    this only has to group it. Order matters: the unreadable-cell sentence
    also begins "Total Working Hours", so it is tested first.
    """
    if 'is not a number' in text or 'outside the expected range' in text:
        return 'unreadable'
    if text.startswith(('Marked', 'Totalled')):
        return 'remark'
    if 'follows neither rule' in text:
        return 'total'
    if text.startswith('Total'):
        return 'span'
    if text.startswith('Shift time'):
        return 'shift'
    if text.startswith('No employee number'):
        return 'code'
    return 'hours'
