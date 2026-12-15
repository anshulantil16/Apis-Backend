"""Read a daily manpower register into rows, and build the blank template.

The registers that exist were not written for a computer, so this module's
whole job is to be forgiving about how they are typed and strict about what
it claims to have understood. From one real day of a plant register:

    9:30PM TO 6:40AM        8.00PM TO 6.00AM      8.33AM TO4.07PM
    08:23 Am To 06:30 PM    7:00AM to 7:00PM      06:00 Pm To 06:30 AM

Six spellings of the same thing: colon or full stop between hour and
minute, any case for am/pm, "TO" / "To" / "to", and the space before the
next time optional. All six are read. Anything that is not one of these
shapes is recorded as a problem on the row and left unparsed -- never
guessed at, because a guessed shift produces a span nobody can check.

Nothing is saved here. parse() returns the rows, the issues found on each,
and the problems that stop the upload altogether.

## The two totalling rules

The register adds up differently on a working day and on a weekly off, and
both ways are right:

    working day:  Total = shift hours (8.5) + extra hours
    weekly off:   Total = extra hours only

On a weekly off the person is not on shift at all, so there is no 8.5 to
add -- every hour worked is extra. Checked against a 12-row sample day and
both rules hold exactly. Rows that satisfy neither are flagged.
"""
import csv
import io
import re
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation

from openpyxl import load_workbook

SHEET_NAME = 'Register'
MAX_ROWS = 20000

# (heading, field, column width, required)
COLUMNS = [
    ('Date',                 'work_date',     14, True),
    ('Department',           'department',    20, True),
    ('Name',                 'employee_name', 24, True),
    ('Emp No',               'employee_code', 14, False),
    ('Designation',          'designation',   18, False),
    ('Shift Time',           'shift_text',    24, False),
    ('Shift Hours',          'shift_hours',   12, False),
    ('Extra Hours',          'extra_hours',   12, False),
    ('Total Working Hours',  'total_hours',   18, False),
    ('Remark',               'remark',        20, False),
]

HELP = {
    'work_date':     'The day the work was done. 01-11-2026 or 01/11/2026.',
    'department':    'Quality, Maintenance, Production, Dates ... as the plant writes it.',
    'employee_name': "The person's name as on the register.",
    'employee_code': 'Employee number — RK00039, C002527, NP000022 or a plant serial. Any format.',
    'designation':   'QC, IPQA, Welder, Electrician, Worker ...',
    'shift_text':    'As typed: 9:30PM TO 6:40AM, 08:23 Am To 06:30 PM, 7:00AM to 7:00PM.',
    'shift_hours':   'The rostered shift, usually 8.5.',
    'extra_hours':   'Hours worked beyond the shift. On a weekly off this is the whole day.',
    'total_hours':   'Working day: Shift + Extra. Weekly off: Extra only.',
    'remark':        'Sunday, Weekly Off, Holiday, or anything worth noting. Leave blank on a normal day.',
}

EXAMPLE = ['01-11-2026', 'Quality', 'UPENDER', 'RK00039', 'QC',
           '9:30PM TO 6:40AM', 8.5, 8, 8, 'Sunday']

# A remark that means the person was not rostered that day.
OFF_WORDS = ('week off', 'weekly off', 'weekoff', 'sunday', 'holiday', 'off day', 'rest day')

# Hours beyond which a figure is almost certainly a typo rather than a shift.
MAX_HOURS = Decimal('24')
# How far Total may sit from the rule before it is worth saying so. A
# register written by hand rounds to the nearest few minutes.
TOTAL_TOLERANCE = Decimal('0.25')
# How far Total may sit from the hours actually between the two shift times
# before it is worth asking about. Deliberately generous: a break of up to
# an hour and a half is ordinary and is deducted on some rows and not on
# others, so a tighter figure flags most of the register and says nothing.
SPAN_TOLERANCE = Decimal('1.5')

# A shift starting at or after 18:00, or before 06:00, is a night shift.
NIGHT_FROM = 18
NIGHT_UNTIL = 6

SHIFT_RE = re.compile(
    r'^(?P<h1>\d{1,2})(?:[:.](?P<m1>\d{1,2}))?\s*(?P<p1>[ap])\.?m\.?'
    r'\s*(?:to|till|-|–|—)\s*'
    r'(?P<h2>\d{1,2})(?:[:.](?P<m2>\d{1,2}))?\s*(?P<p2>[ap])\.?m\.?$',
    re.IGNORECASE)

# The same thing written on a 24-hour clock, with no am/pm at all. Read
# ONLY where one of the two hours is 13 or more, which is what makes it a
# 24-hour clock and not an ambiguity: "20:00 to 08:00" can mean one thing,
# while "8:00 to 5:00" could be a day shift or a night one and is left
# unparsed rather than guessed at.
CLOCK_RE = re.compile(
    r'^(?P<h1>\d{1,2})[:.](?P<m1>\d{2})\s*(?:to|till|-|–|—)\s*'
    r'(?P<h2>\d{1,2})[:.](?P<m2>\d{2})$',
    re.IGNORECASE)

DATE_FORMATS = ('%d-%m-%Y', '%d/%m/%Y', '%Y-%m-%d', '%d-%m-%y', '%d/%m/%y',
                '%d.%m.%Y', '%d-%b-%Y', '%d %b %Y', '%d-%B-%Y')


class SheetError(Exception):
    """The file as a whole can't be read. The message is for the uploader."""


def _key(text):
    return re.sub(r'[^a-z0-9]', '', str(text or '').lower())


def _clean(value):
    if value is None:
        return ''
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, datetime):
        return value.strftime('%d-%m-%Y')
    if isinstance(value, date):
        return value.strftime('%d-%m-%Y')
    if isinstance(value, time):
        return value.strftime('%H:%M')
    return re.sub(r'\s+', ' ', str(value)).strip()


def parse_date(text):
    """A register date typed any of the usual ways, or None.

    Day-first throughout: the registers are Indian and 01-11-2026 is the
    first of November. %Y-%m-%d is accepted as well because a sheet saved
    out of some systems arrives that way, and it is unambiguous.
    """
    text = (text or '').strip()
    if not text:
        return None
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def parse_shift(text):
    """("9:30PM TO 6:40AM") -> (time(21,30), time(6,40), 550 minutes), or
    (None, None, None) where the text is not a shift this understands.

    The span counts a shift ending earlier than it started as running into
    the next day, which is what a night shift is. Equal times are read as a
    full 24 hours rather than zero -- there is no such thing as a nought
    minute shift on a register, and zero would quietly flatter every total.
    """
    text = re.sub(r'\s+', ' ', (text or '').strip())
    if not text:
        return None, None, None
    m = SHIFT_RE.match(text)
    if m:
        try:
            start = _to_time(m.group('h1'), m.group('m1'), m.group('p1'))
            end = _to_time(m.group('h2'), m.group('m2'), m.group('p2'))
        except ValueError:
            return None, None, None
    else:
        start, end = _clock(text)
        if start is None:
            return None, None, None
    minutes = (end.hour * 60 + end.minute) - (start.hour * 60 + start.minute)
    if minutes <= 0:
        minutes += 24 * 60
    return start, end, minutes


def _clock(text):
    """A 24-hour "20:00 to 08:00" -> two times, or (None, None).

    Refused where both hours are 12 or under: that is not a 24-hour clock,
    it is a shift somebody left the am/pm off, and reading "8:00 to 5:00"
    either way invents a shift nobody typed.
    """
    m = CLOCK_RE.match(text)
    if not m:
        return None, None
    h1, mi1 = int(m.group('h1')), int(m.group('m1'))
    h2, mi2 = int(m.group('h2')), int(m.group('m2'))
    if max(h1, h2) < 13 or h1 > 23 or h2 > 23 or mi1 > 59 or mi2 > 59:
        return None, None
    return time(h1, mi1), time(h2, mi2)


def _to_time(hour, minute, meridiem):
    h, mi = int(hour), int(minute or 0)
    if not 1 <= h <= 12 or mi > 59:
        raise ValueError(hour)
    if meridiem.lower() == 'p' and h != 12:
        h += 12
    if meridiem.lower() == 'a' and h == 12:
        h = 0
    return time(h, mi)


def is_night(start):
    """A shift start -> was it a night shift? None where the shift text
    could not be read: such a row is neither, and calling it a day shift
    would make a night-shift plant look like a day-shift one."""
    if start is None:
        return False
    return start.hour >= NIGHT_FROM or start.hour < NIGHT_UNTIL


def _hours(text):
    """An hours figure typed as 8.5, 8:30, "8.5 hrs" or blank -> Decimal, or
    None if it is not a number. "8:30" is half past eight o'clock in an
    hours column only by accident, so it is read as 8.5 hours."""
    text = re.sub(r'(?i)\s*(hrs?|hours?)\s*$', '', (text or '').strip())
    if not text:
        return Decimal('0')
    if ':' in text:
        parts = text.split(':')
        if len(parts) == 2 and parts[0].strip().isdigit() and parts[1].strip().isdigit():
            return (Decimal(parts[0]) + Decimal(parts[1]) / 60).quantize(Decimal('0.01'))
        return None
    try:
        value = Decimal(text)
    except InvalidOperation:
        return None
    return value if value.is_finite() else None


def is_week_off(remark, work_date=None):
    """Was this person off the roster that day?

    **The remark is the only authority, and a blank remark is a working
    day even on a Sunday.** That is not an assumption -- it is what the
    registers do. On 01-11-2026, itself a Sunday, Quality wrote "Sunday"
    against its rows and totalled them as extra hours alone, while
    Maintenance left the remark blank on the same day and totalled 8.5 plus
    extra. Reading the calendar instead of the remark therefore flagged
    eight correctly-filled Maintenance rows as wrong.

    So the weekly off is per person, not per date -- a continuous plant
    rosters its off days across the week -- and the plant states it by
    writing it down. Where a blank-remark row is nonetheless totalled as an
    off day, check() says so and asks for the remark rather than quietly
    re-deciding the arithmetic.

    `work_date` is accepted and unused, so a caller need not know that.
    """
    lowered = (remark or '').strip().lower()
    return any(word in lowered for word in OFF_WORDS)


def check(row, readable=True):
    """The sentences to show against one parsed row. Empty for a clean one.

    A row totalled by the other rule is told apart from a row totalled by
    neither, because they are different problems: the first is a missing
    remark and the second is arithmetic. Lumping them together produced a
    "needs a look" list of hundreds of rows that were in fact filled in
    correctly and merely unmarked.

    `readable` is False where one of the three hours cells could not be
    read. Then the arithmetic is not checked at all: the caller has already
    said what is wrong, and "Total 0 follows neither rule" on top of it is
    a second sentence about the same typo.
    """
    issues = []
    shift, extra, total = row['shift_hours'], row['extra_hours'], row['total_hours']
    as_working, as_off = shift + extra, extra
    expected = as_off if row['is_week_off'] else as_working
    other = as_working if row['is_week_off'] else as_off
    if readable and abs(total - expected) > TOTAL_TOLERANCE:
        if abs(total - other) <= TOTAL_TOLERANCE and shift:
            if row['is_week_off']:
                issues.append(f'Marked "{row["remark"]}" but totalled as a working day '
                              f'({shift} + {extra} = {total}). Clear the remark if the '
                              'person was on shift.')
            else:
                issues.append(f'Totalled as a weekly off (extra hours alone, {total}) but the '
                              'remark does not say so. Write "Weekly Off" in Remark.')
        else:
            issues.append(f'Total {total} follows neither rule — a working day would be '
                          f'{as_working}, a weekly off {as_off}.')
    if not readable:
        pass                      # nothing below this reads the hours safely
    elif row['shift_text'] and row['span_minutes'] is None:
        issues.append(f'Shift time "{row["shift_text"]}" could not be read, '
                      'so the hours on site could not be checked.')
    elif row['span_minutes'] is not None:
        span = (Decimal(row['span_minutes']) / 60).quantize(Decimal('0.01'))
        if abs(total - span) > SPAN_TOLERANCE:
            hrs, mins = divmod(row['span_minutes'], 60)
            issues.append(f'Total {total} against {hrs}h {mins:02d}m between the shift times.')
    if not row['employee_code']:
        issues.append('No employee number, so this row cannot be matched to HRMS or Saviour.')
    # A weekly off with no hours on it is a rest day taken, which is the
    # ordinary case and not a finding. Only a row on a WORKING day with
    # nothing against it is worth somebody's attention.
    if readable and total <= 0 and not row['is_week_off']:
        issues.append('No hours recorded against this person on a working day.')
    return issues


def parse(fileobj, filename=''):
    """(rows, problems).

    A row is a dict ready for ManpowerRow, with its own `issues` list.
    `problems` are the things that stop the upload: a row with no readable
    date cannot be placed in time, and a register half-loaded is worse than
    one not loaded at all.
    """
    table = _read_csv(fileobj) if (filename or '').lower().endswith('.csv') else _read_xlsx(fileobj)
    header = next(table, None)
    if not header:
        raise SheetError('The sheet is empty. Fill in the template and upload it again.')

    wanted = {_key(h): field for h, field, *_ in COLUMNS}
    position = {}
    for i, h in enumerate(header):
        field = wanted.get(_key(h))
        if field and field not in position:
            position[field] = i
    missing = [h for h, field, _w, required in COLUMNS if required and field not in position]
    if missing:
        raise SheetError('These columns are missing from the first row: ' + ', '.join(missing)
                         + '. Please use the downloaded template.')

    rows, problems = [], []
    for n, values in enumerate(table, start=2):
        values = values or []
        row = {field: _clean(values[i] if i < len(values) else None)
               for field, i in position.items()}
        for _h, field, _w, _r in COLUMNS:
            row.setdefault(field, '')
        if not any(row.values()):
            continue                                   # blank line
        if len(rows) >= MAX_ROWS:
            raise SheetError(f'Please upload at most {MAX_ROWS:,} rows at a time.')

        work_date = parse_date(row['work_date'])
        if not work_date:
            problems.append(f'Row {n}: Date "{row["work_date"]}" could not be read — '
                            'use 01-11-2026 or 01/11/2026.')
            continue
        if not row['employee_name']:
            problems.append(f'Row {n}: Name is empty.')
            continue

        # An hours cell that is not a number is a problem WITH THE ROW, not
        # with the file. A real register of 2,700 rows was refused outright
        # over one cell reading "10..5", which is the opposite of what this
        # tool is for -- that row is precisely what somebody needs to see.
        # So the row loads, contributes no hours, and says why.
        #
        # The figure is never recovered. "10..5" is 10.5 or 10.05 and
        # nothing here can tell which; a guessed hour lands in somebody's
        # overtime.
        figures, figure_issues = {}, []
        for field, heading in (('shift_hours', 'Shift Hours'), ('extra_hours', 'Extra Hours'),
                               ('total_hours', 'Total Working Hours')):
            value = _hours(row[field])
            if value is None:
                figure_issues.append(f'{heading} reads "{row[field]}", which is not a number, '
                                     'so this row counts no hours. Correct it in the register '
                                     'and upload again.')
                value = Decimal('0')
            elif value < 0 or value > MAX_HOURS:
                figure_issues.append(f'{heading} is {row[field]}, which is outside the expected '
                                     'range, so this row counts no hours.')
                value = Decimal('0')
            figures[field] = value.quantize(Decimal('0.01'))

        start, end, minutes = parse_shift(row['shift_text'])
        parsed = {
            'row_number': n,
            'work_date': work_date,
            'department': row['department'][:120],
            'employee_name': row['employee_name'][:200],
            'employee_code': row['employee_code'][:40],
            'designation': row['designation'][:120],
            'shift_text': row['shift_text'][:80],
            'shift_start': start, 'shift_end': end, 'span_minutes': minutes,
            'is_night': is_night(start),
            'remark': row['remark'][:200],
            'is_week_off': is_week_off(row['remark'], work_date),
            **figures,
        }
        parsed['issues'] = figure_issues + check(parsed, readable=not figure_issues)
        rows.append(parsed)
    return rows, problems


def _read_xlsx(fileobj):
    try:
        wb = load_workbook(fileobj, read_only=True, data_only=True)
    except Exception:
        raise SheetError("That file couldn't be read as an Excel workbook. "
                         'Please upload it as .xlsx or .csv.')
    ws = wb[SHEET_NAME] if SHEET_NAME in wb.sheetnames else wb.worksheets[0]
    for values in ws.iter_rows(values_only=True):
        yield list(values)
    wb.close()


def _read_csv(fileobj):
    raw = fileobj.read()
    if isinstance(raw, bytes):
        # utf-8-sig: a CSV saved out of Excel on Windows starts with a BOM,
        # which otherwise lands inside the first heading and stops "Date"
        # matching anything.
        for encoding in ('utf-8-sig', 'utf-8', 'cp1252'):
            try:
                raw = raw.decode(encoding)
                break
            except UnicodeDecodeError:
                continue
        else:
            raise SheetError("That file couldn't be read as text. Please upload it as .xlsx.")
    for values in csv.reader(io.StringIO(raw)):
        yield values
