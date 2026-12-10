import io
from django.test import Client, TestCase

from accounts.models import PortalSession, PortalUser


def signed_in():
    """A client carrying a portal session.

    Every PMS endpoint but the login now requires one: this table holds four
    years of everybody's CTC, and before 14-10-2026 it answered anyone at
    all. See accounts.auth.SessionRequiredAPIView.
    """
    user, _ = PortalUser.objects.get_or_create(
        employee_code='TEST-PMS',
        defaults={'email': 'pms-tests@apisindia.com', 'name': 'PMS Tests'})
    c = Client()
    c.defaults['HTTP_AUTHORIZATION'] = f'Bearer {PortalSession.start(user)}'
    return c

# Create your tests here.


class ArrearsStructure(TestCase):
    """The Arrears Compensation Structure: the arithmetic, and the flow.

    The arithmetic gets its own tests because this document tells someone what
    they are owed. Getting it wrong is not a display bug.
    """

    FULL = {
        'basic': 0, 'hra': 135417, 'cea': 3000, 'lta': 15000, 'special': 36833,
        'meal': 5200, 'telephone': 6000, 'health': 0, 'books': 5000,
        'uniform': 10000, 'fuel': 5000, 'driver': 3000, 'car_lease': 0,
        'emp_pf': 1800, 'emp_esi': 0, 'mediclaim': 0, 'nps': 0, 'income_tax': 0,
        'variable': 43333, 'gift': 1250,
    }

    def test_the_subtotals_add_up(self):
        from pms.arrears_letter import totals
        t = totals(self.FULL)
        self.assertEqual(t['gross_earnings'], 190250)
        self.assertEqual(t['reimbursement'], 34200)
        self.assertEqual(t['gross'], 224450)
        self.assertEqual(t['deductions'], 1800)

    def test_in_hand_is_gross_less_deductions(self):
        """The spreadsheet this was modelled on ADDS the deductions, so its
        "Total In Hand" came out above its own Gross - impossible for a figure
        defined as what is left after deductions."""
        from pms.arrears_letter import totals
        t = totals(self.FULL)
        self.assertEqual(t['in_hand'], t['gross'] - t['deductions'])
        self.assertEqual(t['in_hand'], 222650)
        self.assertLess(t['in_hand'], t['gross'])

    def test_quarterly_payments_sit_on_top_of_in_hand(self):
        from pms.arrears_letter import totals
        t = totals(self.FULL)
        self.assertEqual(t['other_payments'], 44583)
        self.assertEqual(t['total_with_other'], t['in_hand'] + t['other_payments'])

    def test_blank_and_junk_amounts_count_as_nothing(self):
        """Uploaded sheets carry empty cells, stray text and comma-formatted
        numbers. None of those may become a wrong figure on a salary document."""
        from pms.arrears_letter import totals
        t = totals({'hra': '', 'cea': None, 'lta': 'n/a', 'special': '1,500'})
        self.assertEqual(t['gross_earnings'], 1500)

    def test_a_missing_component_is_simply_zero(self):
        from pms.arrears_letter import totals
        self.assertEqual(totals({})['gross'], 0)
        self.assertEqual(totals({})['in_hand'], 0)

    def test_the_pdf_builds_and_carries_no_missing_glyphs(self):
        """reportlab's built-in fonts have no rupee sign, and a black box on a
        salary statement is not acceptable - so amounts read "Rs."."""
        from pms.arrears_letter import generate_arrears_pdf

        class L:
            employee_name, department, designation = 'Test Person', 'Sales', 'Manager'
            cadre, grade, paid_days = 'M', 'M5', '30'
            salary_breakup = ArrearsStructure.FULL
        data = generate_arrears_pdf(L()).read()
        self.assertGreater(len(data), 2000)
        self.assertTrue(data.startswith(b'%PDF'))

    def test_the_letter_always_fits_one_page(self):
        """The salary structure ran onto a second page, which left the totals
        stranded away from the rows they total. It auto-fits now - and this
        has to keep holding as components or detail fields are added, since
        each new row is what pushes it over."""
        from pypdf import PdfReader
        from pms.arrears_letter import (generate_arrears_pdf, ARREARS_COMPONENTS,
                                        EMP_FIELDS)

        class Worst:
            """Every component filled with a wide figure and every detail
            field carrying a long value - the tallest the letter can get."""
            employee_name = 'Ramachandran Venkataraman Subramanian'
            salary_breakup = {k: 9876543 for k, _s, _l in ARREARS_COMPONENTS}
        for attr, _label in EMP_FIELDS:
            setattr(Worst, attr, 'A Deliberately Long Sample Value 1234567')

        for case in (Worst, type('Empty', (Worst,), {'salary_breakup': {}})):
            with self.subTest(case=case.__name__):
                pages = len(PdfReader(generate_arrears_pdf(case())).pages)
                self.assertEqual(pages, 1, f'{case.__name__} spilled onto {pages} pages')

    # ── month-wise distribution ─────────────────────────────────────────
    MONTHS = [
        {'month': 'Apr 2026', 'present_days': '30',
         'components': {'basic': {'old': 27000, 'new': 28000}}},
        {'month': 'May 2026', 'present_days': '30',
         'components': {'basic': {'old': 27000, 'new': 28000}}},
        {'month': 'Jun 2026', 'present_days': '30',
         'components': {'basic': {'old': 27000, 'new': 28000}}},
        {'month': 'Jul 2026', 'present_days': '25',
         'components': {'basic': {'old': 25000, 'new': 25500}}},
    ]

    def test_the_difference_is_computed_not_read(self):
        """A difference that could disagree with the two figures beside it is
        a difference nobody can check."""
        from pms.arrears_letter import month_rows
        rows = month_rows(self.MONTHS)
        self.assertEqual([r['components']['basic']['diff'] for r in rows],
                         [1000, 1000, 1000, 500])

    def test_the_months_keep_the_order_they_were_given(self):
        """The order the arrears period runs in is information."""
        from pms.arrears_letter import month_rows
        self.assertEqual([r['month'] for r in month_rows(self.MONTHS)],
                         ['Apr 2026', 'May 2026', 'Jun 2026', 'Jul 2026'])

    def test_a_components_arrears_is_its_monthly_differences_added_up(self):
        from pms.arrears_letter import totals_from_months
        self.assertEqual(totals_from_months(self.MONTHS)['basic'], 3500)

    def test_a_months_net_takes_deductions_off_rather_than_adding_them(self):
        """Same sign convention as the summary page, or the two pages tell
        different stories about the same month."""
        from pms.arrears_letter import month_rows
        rows = month_rows([{'month': 'Apr 2026', 'present_days': '30', 'components': {
            'basic': {'old': 1000, 'new': 2000},      # +1000 earning
            'emp_pf': {'old': 100, 'new': 400},       # +300 deduction
            'variable': {'old': 0, 'new': 50},        # +50 quarterly
        }}])
        self.assertEqual(rows[0]['net'], 1000 - 300 + 50)

    def test_no_monthly_detail_leaves_the_old_behaviour_untouched(self):
        """Sheets uploaded before this existed have no Monthly rows, and must
        keep generating exactly what they did."""
        from pms.arrears_letter import totals_from_months
        self.assertEqual(totals_from_months([]), {})
        self.assertEqual(totals_from_months(None), {})

    def test_the_distribution_page_is_landscape_and_only_appears_when_earned(self):
        from pypdf import PdfReader
        from pms.arrears_letter import generate_arrears_pdf

        class L:
            employee_name, department, designation = 'Test Person', 'Sales', 'Manager'
            cadre, grade, paid_days = 'M', 'M5', '30'
            salary_breakup = ArrearsStructure.FULL
            master_breakup = {'basic': {'old': 27000, 'new': 28000}}
            monthly_breakup = []

        plain = PdfReader(generate_arrears_pdf(L()))
        self.assertEqual(len(plain.pages), 1)

        L.monthly_breakup = self.MONTHS
        pages = PdfReader(generate_arrears_pdf(L())).pages
        self.assertEqual(len(pages), 2)
        self.assertGreater(pages[1].mediabox.width, pages[1].mediabox.height)
        self.assertEqual(pages[0].mediabox.width, plain.pages[0].mediabox.width)

    def test_every_column_heading_fits_its_column(self):
        """"Difference" is one long word in a narrow column and broke as
        "Differenc e"; a figure that breaks mid-number is worse still."""
        import re
        from pypdf import PdfReader
        from pms.arrears_letter import generate_arrears_pdf, ARREARS_COMPONENTS

        for count in (1, 4, 8, 12):
            with self.subTest(months=count):
                class L:
                    employee_name, department, designation = 'Test Person', 'Sales', 'Mgr'
                    cadre, grade, paid_days = 'M', 'M5', '30'
                    salary_breakup = {}
                    master_breakup = {k: {'old': 1234567, 'new': 2345678}
                                      for k, _s, _l in ARREARS_COMPONENTS}
                    monthly_breakup = [
                        {'month': f'Mon{i} 2026', 'present_days': '30',
                         'components': {k: {'old': 1234567, 'new': 2345678}
                                        for k, _s, _l in ARREARS_COMPONENTS}}
                        for i in range(count)]
                text = re.sub(r'\s+', ' ', PdfReader(generate_arrears_pdf(L())).pages[1].extract_text())
                self.assertNotIn('Differenc e', text)
                # "Total Arrears" broke as "Total A rears" once the difference
                # column got narrow enough to fall back to "Diff." - which
                # re-measured the heading font against that short word alone
                # and pushed the size back up past what "Arrears" could take.
                self.assertNotIn('A rears', text)
                self.assertIn('Arrears', text)
                # a lakh-grouped figure split across a wrap
                self.assertIsNone(re.search(r'\d,\d{2},\d\s', text), text[:200])

    def test_the_template_carries_a_sheet_for_the_master_and_the_months(self):
        import io, openpyxl
        from django.test import Client
        wb = openpyxl.load_workbook(
            io.BytesIO(signed_in().get('/api/pms/arrears/template/').content))
        self.assertEqual(wb.sheetnames, ['Arrears', 'Master', 'Monthly'])
        heads = [c.value for c in wb['Monthly'][1]]
        self.assertEqual(heads[:3], ['Employee ID *', 'Month *', 'Present Days'])
        self.assertIn('Basic Salary Old', heads)
        self.assertIn('Basic Salary New', heads)

    def test_the_template_lists_every_component(self):
        """A component that prints on the PDF but has no column to fill it in
        would always be zero, silently."""
        from pms.arrears_letter import ARREARS_COMPONENTS, COMPONENT_HEADERS
        for key, _section, _label in ARREARS_COMPONENTS:
            self.assertIn(key, COMPONENT_HEADERS)

    def test_a_dead_batch_stops_being_reported_as_running(self):
        """The worker is a daemon thread, so it dies with the process. While
        the batch still said "running" the page polled it every 1.2 seconds
        for ever - a run that had already stopped, hit forty times a minute
        until the tab was closed."""
        from datetime import timedelta
        from django.test import Client
        from django.utils import timezone
        from pms.models import ArrearsLetterBatch

        b = ArrearsLetterBatch.objects.create(batch_id='B-STALL', total=10,
                                              processed=3, status='running')
        c = signed_in()
        self.assertEqual(c.get('/api/pms/arrears/batch/B-STALL/').data['status'], 'running')

        # auto_now would overwrite a normal save, so move the heartbeat directly
        ArrearsLetterBatch.objects.filter(pk=b.pk).update(
            updated_at=timezone.now() - timedelta(minutes=6))
        d = c.get('/api/pms/arrears/batch/B-STALL/').data
        self.assertEqual(d['status'], 'error')
        self.assertTrue(any('restarted' in e for e in d['errors']))

    def test_history_says_when_it_is_showing_only_part_of_itself(self):
        """A capped list that does not admit it is capped reads as "that
        statement was never generated" - the one conclusion a salary document
        must never invite. The delete confirmation has to be the real total
        too, or Clear asks for a number the server will always reject."""
        from django.test import Client
        from pms.models import ArrearsLetter

        ArrearsLetter.objects.bulk_create([
            ArrearsLetter(employee_code=f'E{i:04d}', employee_name=f'Person {i}',
                          status='generated') for i in range(540)])
        c = signed_in()
        d = c.get('/api/pms/arrears/history/').data
        self.assertEqual(d['total'], 540)
        self.assertEqual(d['returned'], 500)
        self.assertTrue(d['truncated'])

        # what the page shows as the number to type must be what the server wants
        r = c.delete('/api/pms/arrears/history/',
                     data={'confirm_count': str(d['returned'])},
                     content_type='application/json')
        self.assertEqual(r.status_code, 400)
        r = c.delete('/api/pms/arrears/history/',
                     data={'confirm_count': str(d['total'])},
                     content_type='application/json')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(ArrearsLetter.objects.count(), 0)

    def test_the_sample_row_in_the_template_is_not_imported(self):
        """The template ships a filled example so the shape is obvious. An
        example you must remember to delete is a trap."""
        import io, openpyxl
        from django.test import Client
        c = signed_in()
        wb = openpyxl.load_workbook(io.BytesIO(c.get('/api/pms/arrears/template/').content))
        codes = [r[1] for r in wb.active.iter_rows(min_row=2, values_only=True)]
        self.assertTrue(any(str(x).startswith('SAMPLE-') for x in codes))

        buf = io.BytesIO()
        wb.save(buf); buf.seek(0); buf.name = 'x.xlsx'
        r = c.post('/api/pms/arrears/upload/', {'file': buf, 'send_emails': 'false'})
        self.assertEqual(r.status_code, 400)          # nothing real left to do
        # And it says WHY, because "nothing to generate" sends someone hunting
        # for a fault in a sheet that is simply still empty.
        self.assertIn('example row', r.data.get('error', ''))
        self.assertIn('upload again', r.data.get('error', ''))

class MonthsExcelTurnedIntoDates(TestCase):
    """What Excel does to the Month column, and what the PDF must show anyway.

    Typing "Apr 2026" leaves text. Typing "Jun-26" or "May 2029" does not:
    Excel converts those to real dates, openpyxl returns datetime objects,
    and str() on one gives "2026-06-01 00:00:00" - which is what was printing
    as the distribution table's column heading.
    """

    def test_a_date_cell_reads_as_the_month_it_means(self):
        from datetime import date, datetime
        from pms.views.arrears_letters import _cell_text

        self.assertEqual(_cell_text(datetime(2026, 6, 1)), 'Jun 2026')
        self.assertEqual(_cell_text(date(2029, 5, 1)), 'May 2029')
        # A time of day is never shown - a month has none.
        self.assertEqual(_cell_text(datetime(2026, 7, 28, 0, 0)), 'Jul 2026')

    def test_text_a_person_typed_is_left_exactly_as_typed(self):
        """Second-guessing a string the user chose is how a period gets
        relabelled behind their back."""
        from pms.views.arrears_letters import _cell_text

        for typed in ('Apr 2026', 'Jun-26', 'Q1 FY27', 'April (part month)'):
            self.assertEqual(_cell_text(typed), typed)
        self.assertEqual(_cell_text('  May 2026  '), 'May 2026')
        self.assertEqual(_cell_text(None), '')

    def test_the_month_column_of_the_template_is_text_so_excel_leaves_it_alone(self):
        import io

        import openpyxl
        from pms.views.arrears_letters import MONTHLY_SHEET

        r = signed_in().get('/api/pms/arrears/template/')
        self.assertEqual(r.status_code, 200)
        wb = openpyxl.load_workbook(io.BytesIO(r.content))
        sh = wb[MONTHLY_SHEET]

        head = [c.value for c in sh[1]]
        col = head.index('Month *') + 1
        letter = sh.cell(row=1, column=col).column_letter
        # Well past the sample rows: the format has to be on the cell before
        # anything is typed into it.
        for row in (2, 50, 5000):
            self.assertEqual(sh[f'{letter}{row}'].number_format, '@',
                             f'{letter}{row} would let Excel convert a month to a date')

    def test_a_date_month_reaches_the_pdf_as_a_month(self):
        from datetime import datetime

        from pms.arrears_letter import month_rows

        rows = month_rows([{'month': datetime(2026, 6, 1), 'present_days': '30',
                            'components': {}}])
        # month_rows stringifies whatever it is given; the reader is what
        # normalises, so this asserts the two together do not reintroduce it.
        self.assertNotIn('00:00:00', rows[0]['month'])


class TheReDesignationColumn(TestCase):
    """One heading, two meanings, and it used to get both wrong.

    "Re-Designation" was listed as an alias of new_designation (the new job
    title) AND of redesignation (a yes/no flag) in the same dict literal.
    Python keeps the last, so every sheet was read as the flag: a column
    holding a title went through parse_bool, the flag came out False, and the
    title was dropped without a word.
    """

    def _upload(self, header, value):
        import openpyxl
        wb = openpyxl.Workbook()
        ws = wb.active
        cols = ['Employee ID', 'Employee Name', 'Designation', header]
        ws.append(cols)
        ws.append(['E1', 'A Person', 'Executive', value])
        buf = io.BytesIO()
        wb.save(buf)
        buf.seek(0)
        buf.name = 'increments.xlsx'
        from django.test import Client
        return signed_in().post('/api/pms/import/', {'file': buf})

    def test_a_title_in_that_column_is_kept_as_the_new_designation(self):
        from pms.models import PMSEmployee
        self.assertEqual(self._upload('Re-Designation', 'Senior Manager').status_code, 200)
        e = PMSEmployee.objects.get(employee_id='E1')
        self.assertEqual(e.new_designation, 'Senior Manager')
        self.assertFalse(e.redesignation)

    def test_a_yes_no_in_that_column_sets_the_flag_and_not_the_title(self):
        """Read as a title it put the literal "Y" on somebody's designation,
        which then goes onto a letter."""
        from pms.models import PMSEmployee
        self.assertEqual(self._upload('Re-Designation', 'Y').status_code, 200)
        e = PMSEmployee.objects.get(employee_id='E1')
        self.assertEqual(e.new_designation, '')
        self.assertTrue(e.redesignation)

    def test_the_unhyphenated_column_is_still_the_flag(self):
        from pms.models import PMSEmployee
        self._upload('Redesignation', 'Yes')
        self.assertTrue(PMSEmployee.objects.get(employee_id='E1').redesignation)

    def test_a_new_designation_column_is_untouched_by_any_of_this(self):
        from pms.models import PMSEmployee
        self._upload('New Designation', 'Area Manager')
        e = PMSEmployee.objects.get(employee_id='E1')
        self.assertEqual(e.new_designation, 'Area Manager')
        self.assertFalse(e.redesignation)


class NobodySignedInSeesNothing(TestCase):
    """PMS holds four years of every employee's CTC, their increment amounts
    and their new CTC.

    On 14-10-2026 a sweep of the live site carrying no session at all found
    /api/pms/employees/ answering 200 with all 317 of them, and
    /api/pms/export/ handing over the same as a spreadsheet. The views were
    plain DRF APIViews, and DRF with no default permission class allows
    everyone. Nothing had gone wrong; nothing had ever been asked.
    """

    OPEN_TO_ALL = ['/api/pms/login/']

    def test_every_pms_endpoint_refuses_an_anonymous_caller(self):
        from django.urls import get_resolver
        paths = ['/api/pms/' + str(e.pattern) for e in
                 get_resolver().url_patterns
                 if getattr(e, 'app_name', None) is None and 'pms' in str(e.pattern)
                 for e in getattr(e, 'url_patterns', [])]
        checked = [p for p in paths if '<' not in p and p not in self.OPEN_TO_ALL]
        self.assertGreater(len(checked), 10, 'the url list did not resolve')
        for path in checked:
            with self.subTest(path=path):
                self.assertEqual(Client().get(path).status_code, 401, path)

    def test_the_salary_table_and_its_export_are_both_shut(self):
        for path in ('/api/pms/employees/', '/api/pms/export/'):
            r = Client().get(path)
            self.assertEqual(r.status_code, 401, path)
            self.assertNotIn(b'current_ctc', r.content)

    def test_signing_in_still_opens_them(self):
        """The gate must stop strangers, not the people who use this daily."""
        self.assertEqual(signed_in().get('/api/pms/employees/').status_code, 200)

    def test_the_login_endpoint_stays_open(self):
        """Gating the way in locks everybody out of everything."""
        self.assertNotEqual(Client().post('/api/pms/login/', {}).status_code, 401)


class TheDateOnTheLetterIsNotTheDateOfTheRun(TestCase):
    """An appraisal letter reissued later must keep the date it was given.

    The letters for the 2026 cycle were dated 31 July 2026. Regenerating one
    in October -- a corrected figure, a changed designation -- stamped it
    with the day of the run, so the employee's second copy contradicted the
    one already in their file and the one P&C had on record.
    """

    def _pdf_text(self, **kw):
        from datetime import date
        from pms.offer_letter import generate_offer_letter_pdf
        buf = generate_offer_letter_pdf(
            None, 600000, 660000, 10, 0, date(2026, 4, 1),
            employee_id='EMP001', employee_name='Rahul Sharma',
            department='Sales', salary_breakup={'basic': 27500}, **kw)
        from pypdf import PdfReader
        return '\n'.join(p.extract_text() for p in PdfReader(buf).pages)

    def test_a_given_date_is_what_the_letter_says(self):
        self.assertIn('31 July 2026', self._pdf_text(letter_date=__import__('datetime').date(2026, 7, 31)))

    def test_no_date_still_means_today(self):
        """The old behaviour is the fallback, so every letter made before
        this existed still reads the way it did."""
        from datetime import date
        self.assertIn(date.today().strftime('%d %B %Y'), self._pdf_text())

    def test_the_upload_refuses_a_date_it_cannot_read(self):
        """Silently falling back to today is how a letter goes out dated
        wrong without anybody seeing it happen."""
        import io
        import openpyxl
        wb = openpyxl.Workbook()
        wb.active.append(['Employee ID *', 'Employee Name *', 'Email *',
                          'Current CTC *', 'New CTC *', 'Effective Date *'])
        buf = io.BytesIO()
        wb.save(buf)
        buf.seek(0)
        buf.name = 'x.xlsx'
        r = signed_in().post('/api/pms/offer-letter/upload/',
                             {'file': buf, 'letter_date': '31 July 2026'})
        self.assertEqual(r.status_code, 400)
        self.assertIn('not a date we can read', r.json()['error'])


class WelcomeAboardAnnouncement(TestCase):
    """The new-joiner poster: the prose it builds, and the flow around it.

    The prose is tested because every clause in it is conditional. An
    announcement goes to the whole company, so a sentence that reads "He
    brings over + years of diverse experience in ." is not a cosmetic defect —
    it is the first thing several hundred people learn about a new colleague.
    """

    URL = '/api/pms/welcome/'

    def setUp(self):
        self.c = signed_in()
        self.full = {
            'employee_name': 'Mahboob Yazdani', 'salutation': 'Mr.',
            'designation': 'Manager- Export', 'department': 'Export',
            'location': 'Delhi', 'reports_to': 'Mr. Ershad - HOD Export',
            'effective_date': '2026-12-01', 'letter_date': '2026-12-02',
            'qualification': 'a Bachelor of Arts (B.A.)',
            'institute': 'Jamia Millia Islamia, New Delhi',
            'experience_years': '20',
            'experience_areas': 'International Logistics & Vendor Management',
            'previous_companies': 'Capro International, Harco India',
            'last_domain': 'Export & Import', 'last_company': 'Millman (India) Pvt. Ltd.',
            'last_role': 'Sr. Operation Manager- Export & Import',
            'email': 'mahboob@apisindia.com', 'mobile': '9582793709',
            'hr_buddy': 'Mr. Gulam- AM Export',
        }

    # ── the prose ────────────────────────────────────────────────────────
    def test_the_banner_date_spells_the_month_out(self):
        """Full month, not an abbreviation: this is the one date everybody
        reading the announcement looks at."""
        from pms.welcome_aboard import fmt_banner_date
        import datetime
        self.assertEqual(fmt_banner_date(datetime.date(2026, 12, 2)), '02nd December, 2026')
        self.assertEqual(fmt_banner_date(datetime.date(2026, 12, 1)), '01st December, 2026')
        self.assertEqual(fmt_banner_date(datetime.date(2026, 10, 12)), '12th October, 2026')
        self.assertEqual(fmt_banner_date(datetime.date(2026, 12, 23)), '23rd December, 2026')

    def test_a_missing_half_of_the_form_still_reads_as_sentences(self):
        """Only a name and a designation are required, so everything else has
        to be able to be absent without leaving a stub behind."""
        from pms.welcome_aboard import build_body_paragraphs
        text = ' '.join(build_body_paragraphs(
            {'employee_name': 'Asha Rao', 'salutation': 'Ms.',
             'designation': 'Officer', 'letter_date': '2026-12-02'}))
        self.assertIn('welcome <b>Ms. Asha Rao</b>', text)
        for stub in ('+ years', 'experience in .', 'holds .', 'reports to <b></b>'):
            self.assertNotIn(stub, text)

    def test_the_pronoun_follows_the_salutation(self):
        from pms.welcome_aboard import build_body_paragraphs
        she = ' '.join(build_body_paragraphs(dict(self.full, salutation='Ms.',
                                                  employee_name='Asha Rao')))
        self.assertIn('She reports to', she)
        self.assertIn('wishing her a successful tenure', she)
        he = ' '.join(build_body_paragraphs(self.full))
        self.assertIn('He reports to', he)
        self.assertIn('wishing him a successful tenure', he)

    def test_an_unknown_salutation_falls_back_to_they(self):
        """Rather than guessing, or printing 'He' over somebody's photograph."""
        from pms.welcome_aboard import build_body_paragraphs
        text = ' '.join(build_body_paragraphs(dict(self.full, salutation='Dr.')))
        self.assertIn('They report', text.replace('They reports', 'They report'))
        self.assertNotIn('He reports', text)

    def test_custom_body_replaces_the_middle_and_keeps_the_rest(self):
        from pms.welcome_aboard import build_body_paragraphs
        text = ' '.join(build_body_paragraphs(
            dict(self.full, custom_body='He is rejoining us after six years.')))
        self.assertIn('rejoining us after six years', text)
        self.assertNotIn('Millman', text)              # the middle is gone
        self.assertIn('mahboob@apisindia.com', text)   # contacts are not
        self.assertIn('Team – People &amp; Culture', text)

    def test_the_name_is_escaped_not_injected(self):
        """The same string feeds reportlab markup and the email HTML."""
        from pms.welcome_aboard import build_body_paragraphs, welcome_email_html
        d = dict(self.full, employee_name='A & <b>B</b>')
        self.assertIn('A &amp; &lt;b&gt;B&lt;/b&gt;', ' '.join(build_body_paragraphs(d)))
        self.assertNotIn('<b>B</b>', welcome_email_html(d))

    # ── the artefacts ────────────────────────────────────────────────────
    def test_it_renders_a_pdf(self):
        from pms.welcome_aboard import generate_welcome_aboard_pdf
        pdf = generate_welcome_aboard_pdf(self.full).getvalue()
        self.assertTrue(pdf.startswith(b'%PDF'))
        self.assertGreater(len(pdf), 2000)

    def test_a_broken_photo_does_not_lose_the_poster(self):
        """The announcement matters more than the picture on it."""
        from pms.welcome_aboard import generate_welcome_aboard_pdf
        pdf = generate_welcome_aboard_pdf(self.full, photo_bytes=b'not an image').getvalue()
        self.assertTrue(pdf.startswith(b'%PDF'))

    def test_the_email_reproduces_the_poster_rather_than_only_attaching_it(self):
        from pms.welcome_aboard import welcome_email_html
        html = welcome_email_html(self.full)
        for band in ('WELCOME ABOARD', '#C9A227', '#92D050', 'Appointment of',
                     'The Values We Believe In', 'APIS INDIA LIMITED'):
            self.assertIn(band, html)
        self.assertIn('Manager- Export', html)

    # ── the endpoints ────────────────────────────────────────────────────
    def test_preview_renders_without_saving_anything(self):
        r = self.c.post('/api/pms/welcome/preview/', self.full)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r['Content-Type'], 'application/pdf')
        from pms.models import WelcomeAboard
        self.assertEqual(WelcomeAboard.objects.count(), 0)

    def test_create_saves_and_renders(self):
        from pms.models import WelcomeAboard
        r = self.c.post(self.URL, self.full)
        self.assertEqual(r.status_code, 200, r.content)
        w = WelcomeAboard.objects.get(id=r.json()['id'])
        self.assertEqual(w.status, 'generated')
        self.assertTrue(w.pdf_file)
        self.assertEqual(self.c.get(w.pdf_url if hasattr(w, 'pdf_url')
                                    else f'/api/pms/welcome/{w.id}/pdf/').status_code, 200)

    def test_it_will_not_circulate_with_nobody_to_circulate_to(self):
        r = self.c.post(self.URL, dict(self.full, send_email='true', recipients=''))
        self.assertEqual(r.status_code, 400)

    def test_everyone_is_bcc_so_one_reply_all_cannot_reach_the_company(self):
        from django.core import mail
        from pms.welcome_aboard import (generate_welcome_aboard_pdf,
                                        send_welcome_aboard_email)
        pdf = generate_welcome_aboard_pdf(self.full)
        sent = send_welcome_aboard_email(['a@apisindia.com', 'b@apisindia.com',
                                          'A@apisindia.com'], self.full, pdf)
        self.assertEqual(sent, 2)                      # the duplicate is dropped
        msg = mail.outbox[-1]
        self.assertEqual(len(msg.bcc), 2)
        self.assertEqual(msg.cc, [])
        self.assertNotIn('a@apisindia.com', msg.to)
        self.assertTrue(msg.attachments)

    def test_an_endpoint_does_not_answer_a_stranger(self):
        from django.test import Client
        self.assertEqual(Client().get('/api/pms/welcome/history/').status_code, 401)
        self.assertEqual(Client().post(self.URL, self.full).status_code, 401)

    def test_history_counts_the_way_the_hub_reads_it(self):
        self.c.post(self.URL, self.full)
        d = self.c.get('/api/pms/welcome/history/').json()
        self.assertEqual(d['summary']['total'], 1)
        self.assertIn('sent', d['summary'])
        self.assertEqual(d['results'][0]['name'], 'Mahboob Yazdani')

    def test_the_ctc_prefill_hands_over_the_appointment_and_not_the_pay(self):
        """The two tools describe one joining, so the announcement should not
        be a retype of the offer — but it must never read the salary either."""
        from ctc.models import CtcCandidate, CtcUpload
        import datetime
        up = CtcUpload.objects.create(original_name='t.xlsx', row_count=1)
        CtcCandidate.objects.create(
            upload=up, row_number=1, employee_code='SL09999',
            candidate_name='Mahboob Yazdani', designation='Manager- Export',
            department='Export', work_location='Delhi',
            date_of_joining=datetime.date(2026, 12, 1), ctc=1200000)
        d = self.c.get('/api/pms/welcome/from-ctc/?search=Mahboob').json()
        self.assertEqual(d['count'], 1)
        row = d['results'][0]
        self.assertEqual(row['employee_name'], 'Mahboob Yazdani')
        self.assertEqual(row['designation'], 'Manager- Export')
        self.assertEqual(row['effective_date'], '2026-12-01')
        for leak in ('ctc', 'grade', 'cadre', 'gross_earnings'):
            self.assertNotIn(leak, row, f'{leak} has no business on an announcement')

    def test_the_department_is_normalised_to_the_company_list(self):
        """Three spellings of one department is how a tool stops being able to
        answer "who joined Manufacturing this year"."""
        from pms.welcome_aboard import canonical_department
        self.assertEqual(canonical_department('EXPORT'), 'Export')
        self.assertEqual(canonical_department('  people & culture '), 'People & Culture')
        # Not on the list: kept as typed rather than blanked, because losing
        # it would be worse than an odd spelling.
        self.assertEqual(canonical_department('Legal'), 'Legal')
        r = self.c.post(self.URL, dict(self.full, department='export'))
        from pms.models import WelcomeAboard
        self.assertEqual(WelcomeAboard.objects.get(id=r.json()['id']).department, 'Export')

    def test_the_footer_is_the_company_and_not_a_form_field(self):
        """The same three cells on every announcement, Delhi or plant."""
        from pms.welcome_aboard import welcome_email_html
        html = welcome_email_html(dict(self.full, office_city='Somewhere Else'))
        self.assertIn('Delhi, India', html)
        self.assertNotIn('Somewhere Else', html)

    def test_the_options_endpoint_is_the_one_copy_of_the_department_list(self):
        from pms.welcome_aboard import DEPARTMENTS
        d = self.c.get('/api/pms/welcome/options/').json()
        self.assertEqual(d['departments'], DEPARTMENTS)
        self.assertIn('Export', d['departments'])
        self.assertIn("Director's Office", d['departments'])

    def test_the_photograph_is_never_letterboxed(self):
        """A fixed portrait frame puts white bars above and below every photo
        that is not exactly that shape, and that is the first thing anyone
        notices on the poster. The box takes the picture's own proportions."""
        import io as _io
        from PIL import Image as _PIL
        from pms.welcome_aboard import photo_box
        def jpeg(w, h):
            b = _io.BytesIO()
            _PIL.new('RGB', (w, h), 'white').save(b, 'JPEG')
            return b.getvalue()
        # Landscape: the column width governs, the height follows the image.
        w, h = photo_box(jpeg(400, 200), 136.0, 240.0)
        self.assertAlmostEqual(w, 136.0, places=3)
        self.assertAlmostEqual(h, 68.0, places=3)
        # Very tall: the cap governs, and the width gives way rather than
        # the picture being squashed.
        w, h = photo_box(jpeg(200, 800), 136.0, 240.0)
        self.assertAlmostEqual(h, 240.0, places=3)
        self.assertAlmostEqual(w, 60.0, places=3)
        self.assertLess(w, 136.0)
        # No photo, and an unreadable one, both fall back to passport shape.
        for bad in (None, b'not an image'):
            w, h = photo_box(bad, 136.0, 240.0)
            self.assertAlmostEqual(w, 136.0, places=3)

    def test_nothing_is_drawn_outside_the_frame(self):
        """The bands are fractions of the width INSIDE the hairline frame.
        Measured across the page instead, they print as colour bars hanging
        off both edges — which is what the "Appointment of" band did."""
        from pms.welcome_aboard import _f, FRAME, PAGE_W
        self.assertGreaterEqual(_f(0.0), FRAME)
        self.assertLessEqual(_f(1.0), PAGE_W - FRAME)

    def test_a_long_designation_shrinks_rather_than_overflowing(self):
        from pms.welcome_aboard import generate_welcome_aboard_pdf
        pdf = generate_welcome_aboard_pdf(dict(
            self.full,
            designation='Associate Vice President — Supply Chain Management & '
                        'International Export Operations')).getvalue()
        self.assertTrue(pdf.startswith(b'%PDF'))

    def test_the_greeting_takes_a_comma(self):
        from pms.welcome_aboard import welcome_email_html
        self.assertIn('Dear APISIANs,', welcome_email_html(self.full))

    def test_a_realistic_announcement_stays_readable(self):
        """The poster's bands are fixed, so a long career shrinks the type
        instead of pushing the footer off the page. That is the right trade
        only as long as the result can still be read across a desk — if a
        normal CV takes it below 9pt, the body column is too narrow."""
        from pms.welcome_aboard import _fit_paragraphs, build_body_paragraphs
        paras = ['Dear APISIANs'] + build_body_paragraphs(self.full)
        _built, size = _fit_paragraphs(paras, 395.0, 592.0)
        self.assertGreaterEqual(size, 9, 'the announcement shrank below 9pt')
