"""Plant Manpower — the rules that came out of a real plant register.

Every case below is a row shape that actually appeared in the 01-11-2026
register, or a conclusion drawn from it. The most important one is
`TheWeeklyOffIsWrittenDownNotCalculated`: that date is a Sunday, and two
departments on it used two different totalling rules, which is the whole
reason the remark is the authority.
"""
import io
from datetime import date, time
from decimal import Decimal

from django.test import TestCase

from accounts.models import AppKey, PortalUser
from .models import ManpowerRow, ManpowerUpload
from .sheet import check, is_week_off, parse, parse_date, parse_shift
from .summary import build
from .template import build_template

# The real register for 01-11-2026, as sent by the plant.
REGISTER = (
    'Date,Department,Name,EmpNo,Designation,ShiftTime,ShiftHours,ExtraHours,TotalWorkingHours,Remark\n'
    '01-11-2026,Quality,UPENDER,RK00039,QC,9:30PM TO 6:40AM,8.5,8,8,Sunday\n'
    '01-11-2026,Quality,ASHVANEE KUMAR,RK00211,IPQA,8.00PM TO 6.00AM,8.5,10,10,SUNDAY\n'
    '01-11-2026,Quality,VIKAS SHARMA,RK00210,IPQA,8.33AM TO4.07PM,8.5,7.5,7.5,SUNDAY\n'
    '01-11-2026,MAINTENANCE,Ajit kumar,RK00095,Worker,08:23 Am To 06:30 PM,8.5,1.62,10.12,\n'
    '01-11-2026,MAINTENANCE,Pradeep Kumar,C002527,Welder,08:22 Am To 07:00 PM,8.5,2.13,10.63,\n'
    '01-11-2026,DATES,Pooja,7,Worker,7:00AM to 7:00PM,8.5,3.5,12,\n'
)


def sheet(text=REGISTER):
    return io.BytesIO(text.encode()), 'register.csv'


class ShiftTimesAreTypedSixDifferentWays(TestCase):
    """Nobody wrote these registers for a computer, and all six shapes are
    in one day of one plant."""

    def test_every_spelling_in_the_real_register_is_read(self):
        for text, start, end, minutes in [
            ('9:30PM TO 6:40AM',     time(21, 30), time(6, 40), 550),
            ('8.00PM TO 6.00AM',     time(20, 0),  time(6, 0),  600),
            ('8.33AM TO4.07PM',      time(8, 33),  time(16, 7), 454),
            ('08:23 Am To 06:30 PM', time(8, 23),  time(18, 30), 607),
            ('7:00AM to 7:00PM',     time(7, 0),   time(19, 0), 720),
            ('06:00 Pm To 06:30 AM', time(18, 0),  time(6, 30), 750),
        ]:
            with self.subTest(text):
                self.assertEqual(parse_shift(text), (start, end, minutes))

    def test_a_night_shift_counts_into_the_next_day(self):
        _s, _e, minutes = parse_shift('06:00 Pm To 06:30 AM')
        self.assertEqual(minutes, 12 * 60 + 30)

    def test_midnight_noon_are_not_off_by_twelve_hours(self):
        self.assertEqual(parse_shift('12:00 AM To 08:00 AM')[0], time(0, 0))
        self.assertEqual(parse_shift('12:00 PM To 08:00 PM')[0], time(12, 0))

    def test_something_that_is_not_a_shift_is_not_guessed_at(self):
        """A guessed shift produces a span nobody can check, so there is no
        guess: the row is loaded and the problem is reported."""
        for text in ('general', '8 to 6', '25:00 AM To 06:00 PM', ''):
            with self.subTest(text):
                self.assertEqual(parse_shift(text), (None, None, None))


class DayAndNightAreDecidedOnceAtParseTime(TestCase):
    """Stored on the row, never worked out in a query. The project rule is
    never to ask the database what time it is, and a SQL hour expression
    would file every unreadable shift as a day shift."""

    def test_a_shift_starting_in_the_evening_is_a_night(self):
        from .sheet import is_night
        self.assertTrue(is_night(time(21, 30)))
        self.assertTrue(is_night(time(18, 0)))
        self.assertTrue(is_night(time(5, 30)))

    def test_a_morning_start_is_not(self):
        from .sheet import is_night
        self.assertFalse(is_night(time(8, 23)))
        self.assertFalse(is_night(time(13, 15)))

    def test_a_shift_that_could_not_be_read_is_not_counted_as_either(self):
        from .sheet import is_night
        self.assertFalse(is_night(None))
        rows, _p = parse(*sheet(REGISTER.replace('9:30PM TO 6:40AM', 'general shift')))
        upender = next(r for r in rows if r['employee_name'] == 'UPENDER')
        self.assertFalse(upender['is_night'])
        self.assertIsNone(upender['span_minutes'])

    def test_the_real_register_has_two_night_shifts(self):
        rows, _p = parse(*sheet())
        self.assertEqual(sum(1 for r in rows if r['is_night']), 2)


class TwentyFourHourShiftTimesAreReadOnlyWhereTheyAreUnambiguous(TestCase):
    """A register that writes 20:00 to 08:00 is on a 24-hour clock and can
    be read exactly. One that writes 8:00 to 5:00 is not -- it is a shift
    somebody left the am/pm off, and either reading invents a shift nobody
    typed. The second is left unparsed and reported."""

    def test_a_twenty_four_hour_night_shift_is_read(self):
        start, end, minutes = parse_shift('20:00 to 08:00')
        self.assertEqual((start, end, minutes), (time(20, 0), time(8, 0), 720))

    def test_a_twenty_four_hour_day_shift_is_read(self):
        start, _end, minutes = parse_shift('09:30 - 18:00')
        self.assertEqual((start, minutes), (time(9, 30), 510))

    def test_two_small_hours_are_never_guessed_at(self):
        self.assertEqual(parse_shift('8:00 to 5:00'), (None, None, None))
        self.assertEqual(parse_shift('9:30 - 6:40'), (None, None, None))

    def test_an_impossible_clock_is_refused(self):
        self.assertEqual(parse_shift('25:00 to 14:00'), (None, None, None))


class DatesAreDayFirst(TestCase):
    def test_the_first_of_november_is_not_the_eleventh_of_january(self):
        self.assertEqual(parse_date('01-11-2026'), date(2026, 11, 1))
        self.assertEqual(parse_date('01/11/2026'), date(2026, 11, 1))

    def test_an_unreadable_date_is_none_rather_than_today(self):
        self.assertIsNone(parse_date('next tuesday'))


class TheWeeklyOffIsWrittenDownNotCalculated(TestCase):
    """THE finding. 01-11-2026 is a Sunday. Quality marked its rows
    "Sunday" and totalled extra-only; Maintenance left the remark blank on
    the same day and totalled 8.5 + extra. The weekly off is per person,
    not per date, and the plant says which by writing it."""

    def test_a_sunday_with_a_blank_remark_is_a_working_day(self):
        self.assertEqual(date(2026, 11, 1).weekday(), 6)      # it really is a Sunday
        self.assertFalse(is_week_off('', date(2026, 11, 1)))

    def test_the_remark_is_what_makes_it_an_off_day(self):
        for remark in ('Sunday', 'SUNDAY', 'Weekly Off', 'week off', 'Holiday'):
            with self.subTest(remark):
                self.assertTrue(is_week_off(remark, date(2026, 11, 2)))

    def test_a_remark_about_something_else_leaves_the_arithmetic_alone(self):
        self.assertFalse(is_week_off('machine breakdown', date(2026, 11, 2)))

    def test_both_rules_hold_over_the_whole_real_register(self):
        """Not one of the twelve real rows is flagged. This is the test that
        failed when the calendar decided the off day, and it failed on the
        eight rows that were filled in correctly."""
        rows, problems = parse(*sheet())
        self.assertEqual(problems, [])
        self.assertEqual([r['issues'] for r in rows], [[]] * 6)

    def test_a_working_day_adds_the_shift_to_the_extra(self):
        rows, _p = parse(*sheet())
        ajit = next(r for r in rows if r['employee_name'] == 'Ajit kumar')
        self.assertFalse(ajit['is_week_off'])
        self.assertEqual(ajit['shift_hours'] + ajit['extra_hours'], ajit['total_hours'])

    def test_an_off_day_is_the_extra_alone(self):
        rows, _p = parse(*sheet())
        upender = next(r for r in rows if r['employee_name'] == 'UPENDER')
        self.assertTrue(upender['is_week_off'])
        self.assertEqual(upender['extra_hours'], upender['total_hours'])


class WhatCheckSaysAboutARow(TestCase):
    def row(self, **kw):
        base = {'shift_hours': Decimal('8.5'), 'extra_hours': Decimal('2'),
                'total_hours': Decimal('10.5'), 'is_week_off': False, 'remark': '',
                'shift_text': '', 'span_minutes': None, 'employee_code': 'RK00001'}
        return {**base, **kw}

    def test_a_missing_remark_is_told_apart_from_bad_arithmetic(self):
        """A row totalled as an off day without the remark is a paperwork
        problem; a row matching neither rule is an arithmetic one. Reporting
        both the same way filled the list with correctly-filled rows."""
        missing = check(self.row(total_hours=Decimal('2')))
        self.assertIn('Write "Weekly Off" in Remark', missing[0])
        neither = check(self.row(total_hours=Decimal('17')))
        self.assertIn('follows neither rule', neither[0])

    def test_an_off_day_totalled_as_a_working_day_is_reported_the_other_way(self):
        issues = check(self.row(is_week_off=True, remark='Sunday',
                                total_hours=Decimal('10.5')))
        self.assertIn('totalled as a working day', issues[0])

    def test_an_ordinary_break_is_not_reported_as_a_discrepancy(self):
        """9h 10m on site for 8h credited is a break, and flagging it on
        every night shift would be a list nobody reads."""
        self.assertEqual(check(self.row(is_week_off=True, remark='Sunday',
                                        total_hours=Decimal('8'), extra_hours=Decimal('8'),
                                        shift_text='9:30PM TO 6:40AM', span_minutes=550)), [])

    def test_a_row_with_no_employee_number_is_flagged_but_still_loaded(self):
        self.assertIn('cannot be matched', check(self.row(employee_code=''))[0])

    def test_a_rest_day_actually_taken_is_not_a_finding(self):
        """A weekly off with no hours on it is somebody's day off, which is
        the ordinary case. Reporting it put most of a continuous plant's
        register on the needs-a-look list."""
        self.assertEqual(check(self.row(is_week_off=True, remark='Weekly Off',
                                        shift_hours=Decimal('0'), extra_hours=Decimal('0'),
                                        total_hours=Decimal('0'))), [])

    def test_a_working_day_with_nothing_on_it_still_is(self):
        issues = check(self.row(shift_hours=Decimal('0'), extra_hours=Decimal('0'),
                                total_hours=Decimal('0')))
        self.assertIn('No hours recorded', issues[0])


class NothingIsHalfLoaded(TestCase):
    def test_a_row_with_no_date_stops_the_upload(self):
        bad = REGISTER.replace('01-11-2026,DATES,Pooja', 'sometime,DATES,Pooja')
        rows, problems = parse(*sheet(bad))
        self.assertTrue(any('could not be read' in p for p in problems))

    def test_a_row_with_no_name_stops_the_upload(self):
        bad = REGISTER.replace(',Pooja,7,', ',,7,')
        _rows, problems = parse(*sheet(bad))
        self.assertTrue(any('Name is empty' in p for p in problems))

    def test_a_typo_in_an_hours_cell_does_not_refuse_the_file(self):
        """A real 2,699-row register was refused outright over one cell
        reading "10..5". That row is precisely what the tool is for, and
        the other 2,698 were fine."""
        bad = REGISTER.replace(',8.5,1.62,10.12,', ',8.5,1.62,10..5,')
        rows, problems = parse(*sheet(bad))
        self.assertEqual(problems, [])
        self.assertEqual(len(rows), 6)
        ajit = next(r for r in rows if r['employee_name'] == 'Ajit kumar')
        self.assertIn('is not a number', ajit['issues'][0])

    def test_an_unreadable_figure_is_never_recovered(self):
        """"10..5" is 10.5 or 10.05 and nothing can tell which, so the row
        counts no hours rather than a guessed one landing in somebody's
        overtime."""
        bad = REGISTER.replace(',8.5,1.62,10.12,', ',8.5,1.62,10..5,')
        rows, _p = parse(*sheet(bad))
        ajit = next(r for r in rows if r['employee_name'] == 'Ajit kumar')
        self.assertEqual(ajit['total_hours'], Decimal('0'))

    def test_one_typo_produces_one_sentence_not_three(self):
        """The arithmetic is not checked against a figure that could not be
        read -- "Total 0 follows neither rule" on top of it is a second
        sentence about the same typo."""
        bad = REGISTER.replace(',8.5,1.62,10.12,', ',8.5,1.62,10..5,')
        rows, _p = parse(*sheet(bad))
        ajit = next(r for r in rows if r['employee_name'] == 'Ajit kumar')
        self.assertEqual(len(ajit['issues']), 1)

    def test_an_impossible_number_of_hours_is_the_same_kind_of_problem(self):
        bad = REGISTER.replace(',8.5,1.62,10.12,', ',8.5,1.62,101.2,')
        rows, problems = parse(*sheet(bad))
        self.assertEqual(problems, [])
        ajit = next(r for r in rows if r['employee_name'] == 'Ajit kumar')
        self.assertIn('outside the expected range', ajit['issues'][0])

    def test_a_missing_column_is_refused_by_name(self):
        from .sheet import SheetError
        with self.assertRaises(SheetError) as caught:
            parse(*sheet(REGISTER.replace('Date,Department', 'Date,Dept')))
        self.assertIn('Department', str(caught.exception))

    def test_headings_are_matched_loosely(self):
        """"Emp No", "EmpNo" and "EMP_NO" are the same column to the person
        typing them."""
        relaxed = REGISTER.replace('Date,Department,Name,EmpNo,Designation,ShiftTime,ShiftHours,'
                                   'ExtraHours,TotalWorkingHours,Remark',
                                   'DATE , department,  Name ,EMP_NO,Designation,Shift Time,'
                                   'Shift Hours,Extra Hours,Total Working Hours,Remarks')
        rows, problems = parse(*sheet(relaxed))
        self.assertEqual(problems, [])
        self.assertEqual(len(rows), 6)

    def test_a_csv_saved_out_of_excel_keeps_its_first_column(self):
        """Excel on Windows writes a BOM, which otherwise lands inside the
        first heading and stops "Date" matching anything."""
        rows, problems = parse(io.BytesIO(b'\xef\xbb\xbf' + REGISTER.encode()), 'register.csv')
        self.assertEqual(problems, [])
        self.assertEqual(len(rows), 6)

    def test_blank_lines_at_the_end_are_not_rows(self):
        rows, _p = parse(*sheet(REGISTER + ',,,,,,,,,\n\n'))
        self.assertEqual(len(rows), 6)


class WhatTheDashboardSays(TestCase):
    def setUp(self):
        rows, _p = parse(*sheet())
        upload = ManpowerUpload.objects.create(original_name='register.csv', row_count=len(rows),
                                               first_date=rows[0]['work_date'],
                                               last_date=rows[0]['work_date'])
        ManpowerRow.objects.bulk_create([ManpowerRow(upload=upload, **r) for r in rows])
        self.data = build(ManpowerRow.objects.all())

    def test_people_are_counted_once_not_per_row(self):
        """A fortnight of one man is one person, not fourteen."""
        self.assertEqual(self.data['headline']['people'], 6)
        self.assertEqual(self.data['headline']['rows'], 6)

    def test_the_hours_add_up_to_the_register(self):
        self.assertEqual(self.data['headline']['totalHours'], 58.25)   # 8+10+7.5+10.12+10.63+12

    def test_the_extra_share_is_the_question_the_plant_heads_asked(self):
        headline = self.data['headline']
        self.assertAlmostEqual(headline['extraShare'],
                               headline['extraHours'] / headline['totalHours'] * 100, places=2)

    def test_days_worked_on_a_weekly_off_are_counted_on_their_own(self):
        """The cost a monthly hours figure hides."""
        self.assertEqual(self.data['headline']['weekOffRows'], 3)
        self.assertEqual(self.data['headline']['weekOffHours'], 25.5)

    def test_departments_are_comparable_despite_different_sizes(self):
        quality = next(d for d in self.data['byDepartment'] if d['department'] == 'Quality')
        self.assertEqual(quality['people'], 3)
        self.assertEqual(quality['hoursPerPerson'], round(quality['totalHours'] / 3, 2))

    def test_night_shifts_are_separated_from_days(self):
        self.assertEqual(self.data['shifts']['night'], 2)      # 9:30PM and 8.00PM starts
        self.assertEqual(self.data['shifts']['unknown'], 0)

    def test_a_person_with_no_code_is_still_one_person(self):
        """Some rows carry no employee number at all, and counting by code
        alone would merge every one of them into a single phantom worker."""
        rows, _p = parse(*sheet(REGISTER.replace(',Pooja,7,', ',Pooja,,')))
        upload = ManpowerUpload.objects.create(row_count=len(rows))
        ManpowerRow.objects.bulk_create([ManpowerRow(upload=upload, **r) for r in rows])
        data = build(ManpowerRow.objects.filter(upload=upload))
        self.assertEqual(data['headline']['people'], 6)

    def test_a_typo_is_grouped_apart_from_a_disagreeing_total(self):
        """They are acted on by different people: one is a correction to
        the sheet, the other a question for the shift in-charge."""
        rows, _p = parse(*sheet(REGISTER.replace(',8.5,1.62,10.12,', ',8.5,1.62,10..5,')))
        upload = ManpowerUpload.objects.create(row_count=len(rows))
        ManpowerRow.objects.bulk_create([ManpowerRow(upload=upload, **r) for r in rows])
        data = build(ManpowerRow.objects.filter(upload=upload))
        kinds = {i['key']: i['rows'] for i in data['issues']}
        self.assertEqual(kinds.get('unreadable'), 1)
        self.assertNotIn('span', kinds)
        self.assertNotIn('total', kinds)

    def test_three_typos_on_one_row_are_still_one_row(self):
        """The count is of rows, not of sentences. Counting sentences
        reported three rows where the register has one, so the figure did
        not add up against the register underneath it."""
        rows, _p = parse(*sheet(REGISTER.replace(',8.5,1.62,10.12,', ',a,b,c,')))
        upload = ManpowerUpload.objects.create(row_count=len(rows))
        ManpowerRow.objects.bulk_create([ManpowerRow(upload=upload, **r) for r in rows])
        data = build(ManpowerRow.objects.filter(upload=upload))
        kinds = {i['key']: i['rows'] for i in data['issues']}
        self.assertEqual(kinds.get('unreadable'), 1)

    def test_a_rest_day_taken_is_not_an_off_day_worked(self):
        """Both rows are marked "Weekly Off". One has hours on it and is
        somebody who came in; the other is the day off itself. Counting
        them together turned every rest day into an overtime figure, and
        it is the one tile a plant head reads first."""
        rows, _p = parse(*sheet(
            REGISTER + '01-11-2026,DATES,Rahul,RK00400,Worker,,0,0,0,Weekly Off\n'))
        upload = ManpowerUpload.objects.create(row_count=len(rows))
        ManpowerRow.objects.bulk_create([ManpowerRow(upload=upload, **r) for r in rows])
        head = build(ManpowerRow.objects.filter(upload=upload))['headline']
        self.assertEqual(head['weekOffRows'], 3)       # the three who came in
        self.assertEqual(head['restDays'], 1)          # the one who did not

    def test_the_average_shift_skips_the_days_nobody_worked(self):
        rows, _p = parse(*sheet(
            REGISTER + '01-11-2026,DATES,Rahul,RK00400,Worker,,0,0,0,Weekly Off\n'))
        upload = ManpowerUpload.objects.create(row_count=len(rows))
        ManpowerRow.objects.bulk_create([ManpowerRow(upload=upload, **r) for r in rows])
        head = build(ManpowerRow.objects.filter(upload=upload))['headline']
        self.assertEqual(head['avgHoursPerDay'], round(58.25 / 6, 2))

    def test_a_shift_spelling_it_cannot_read_is_printed_back(self):
        """Otherwise the Shifts screen can say three thousand rows were
        unreadable and nothing on the page can say which spelling did it."""
        rows, _p = parse(*sheet(REGISTER.replace('9:30PM TO 6:40AM', 'Nite shift')))
        upload = ManpowerUpload.objects.create(row_count=len(rows))
        ManpowerRow.objects.bulk_create([ManpowerRow(upload=upload, **r) for r in rows])
        data = build(ManpowerRow.objects.filter(upload=upload))
        self.assertEqual(data['unreadShifts'], [{'text': 'Nite shift', 'rows': 1}])

    def test_an_empty_scope_answers_a_shape_rather_than_nothing(self):
        """A screen reading .headline off an empty answer must not crash."""
        data = build([])
        self.assertTrue(data['empty'])
        self.assertEqual(data['headline']['people'], 0)


class TheTemplateIsGeneratedNotKept(TestCase):
    def test_it_builds_and_its_first_sheet_is_the_header_alone(self):
        from openpyxl import load_workbook
        wb = load_workbook(io.BytesIO(build_template()))
        ws = wb['Register']
        self.assertEqual(ws.max_row, 1)         # an example row here gets uploaded by mistake
        self.assertEqual(ws.cell(row=1, column=1).value, 'Date')

    def test_what_it_asks_for_is_what_the_parser_reads(self):
        """The template and the parser share sheet.COLUMNS, so a column can
        never be added to one and not the other."""
        from openpyxl import load_workbook
        from .sheet import COLUMNS
        ws = load_workbook(io.BytesIO(build_template()))['Register']
        headings = [c.value for c in ws[1]]
        self.assertEqual(headings, [h for h, *_ in COLUMNS])


class NobodyReadsThisRegisterWithoutTheGrant(TestCase):
    """The register carries every worker's hours and who came in on their
    weekly off, so it is granted rather than open."""

    def setUp(self):
        self.person = PortalUser.objects.create(email='worker@example.com', name='Worker')

    def test_the_key_exists_and_the_frontend_name_matches(self):
        self.assertEqual(AppKey.MANPOWER.value, 'manpower')

    def test_an_employee_without_the_grant_is_refused(self):
        self.assertFalse(self.person.can_open(AppKey.MANPOWER))

    def test_the_dashboard_answers_nobody_who_is_not_signed_in(self):
        for url in ('/api/manpower/dashboard/', '/api/manpower/uploads/',
                    '/api/manpower/rows/', '/api/manpower/template/'):
            with self.subTest(url):
                self.assertEqual(self.client.get(url).status_code, 401)
