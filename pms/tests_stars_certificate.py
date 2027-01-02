"""S.T.A.R.S Award certificates, and the Sales Performance Advisory letter.

What these pin down, in order of how much it would cost to get wrong:

1. **The channel decides whose signature is printed**, and an unrecognised
   channel stops the run instead of defaulting. The wrong National Sales Head's
   signature under a colleague's award is the worst thing this tool can do, and
   it is invisible once the PDF is out.
2. **The font lines up with the artwork.** Caladea stands in for the Cambria
   the certificate was designed in; if it is ever swapped for "something
   close", the overlaid name stops fitting the rule it sits on.
3. **Nothing is invented.** No percentage, no month, no title.
4. **The two copies of the advisory say the same thing** — the PDF on file and
   the mail in the inbox are built from one list.
"""
import os
import io
import re
from datetime import date

from django.core import mail
from django.test import TestCase, override_settings

from pms import stars_certificate as stars
from pms import warning_letter as wl
from pms.models import StarsCertificate
from pms.views.stars_certificates import normalise_channel


def drawn_text(**kwargs):
    """Render a certificate and return every string drawn on it, lower-cased.

    Page compression is turned off for the render so the content stream can be
    read with a regex. reportlab's normal output is Flate inside ASCII85, and
    decoding that in a test would be more PDF plumbing than the one question
    here is worth: did the name, the month and the figure actually get drawn.
    `rl_config` is global, so it is restored in a finally.
    """
    from reportlab import rl_config
    was = rl_config.pageCompression
    rl_config.pageCompression = 0
    try:
        pdf = stars.generate_stars_certificate_pdf(**kwargs).getvalue()
    finally:
        rl_config.pageCompression = was
    raw = pdf.decode('latin-1', errors='ignore')
    return pdf, ' '.join(re.findall(r'\((.*?)\)', raw)).lower()


class WhichHeadSignsIt(TestCase):
    """The channel picks the signature, and is never guessed."""

    def test_the_two_channels_use_different_signature_files(self):
        gt = stars.SIGNATURES[stars.GT][0]
        alt = stars.SIGNATURES[stars.ALT][0]
        self.assertNotEqual(gt, alt)

    def test_both_signature_files_are_actually_in_the_repo(self):
        import os
        for channel, (name, *_rest) in stars.SIGNATURES.items():
            path = os.path.join(stars.ASSETS, name)
            self.assertTrue(os.path.exists(path),
                            f'{channel}: {name} is missing — the certificate would go out '
                            f'with a blank signature rule')

    def test_the_two_channels_produce_different_pages(self):
        gt = stars.generate_stars_certificate_pdf('A B', 'July 2026', 105, stars.GT).getvalue()
        alt = stars.generate_stars_certificate_pdf('A B', 'July 2026', 105, stars.ALT).getvalue()
        self.assertNotEqual(gt, alt)

    def test_the_spellings_people_actually_type_are_understood(self):
        for typed, expected in [
            ('General Trade', stars.GT), ('GT', stars.GT), ('gt', stars.GT),
            ('general  trade', stars.GT),
            ('Alternate Channels', stars.ALT), ('Alt', stars.ALT),
            ('alternate-channel', stars.ALT), ('Modern Trade', stars.ALT),
            ('Ecom', stars.ALT),
        ]:
            channel, recognised = normalise_channel(typed)
            self.assertTrue(recognised, f'{typed!r} was not recognised')
            self.assertEqual(channel, expected, typed)

    def test_an_unknown_channel_is_reported_not_guessed(self):
        for typed in ('', None, 'Institutional', 'north zone', '???'):
            _channel, recognised = normalise_channel(typed)
            self.assertFalse(recognised,
                             f'{typed!r} was silently accepted — the wrong National Sales '
                             f'Head would sign')

    def test_a_missing_signature_file_still_produces_a_certificate(self):
        """A blank rule for a wet signature beats no certificate at all."""
        pdf = stars.generate_stars_certificate_pdf(
            'A B', 'July 2026', 105, stars.GT,
            signature_path='/no/such/signature.png').getvalue()
        self.assertTrue(pdf.startswith(b'%PDF'))


class TheTypeMatchesTheArtwork(TestCase):
    """The artwork is set in Cambria; we ship Caladea, its metric-compatible
    substitute. These are the measurements that make the swap safe."""

    # Measured off the approved sample at 3274px wide.
    SAMPLE_CITATION = ('for outstanding Sales Record (105%) achievement of assigned '
                       'KPIs in the month.')
    SAMPLE_CITATION_WIDTH = 1972
    SAMPLE_NAME = 'Inder Kumar Kandu'
    SAMPLE_NAME_WIDTH = 919

    def widths(self):
        from reportlab.pdfbase import pdfmetrics
        stars._register_fonts()
        return (
            pdfmetrics.stringWidth(self.SAMPLE_CITATION, stars.FONT_REGULAR,
                                   stars.CITATION_SIZE),
            pdfmetrics.stringWidth(self.SAMPLE_NAME, stars.FONT_BOLD, stars.NAME_SIZE),
        )

    def test_the_bundled_font_matches_the_artworks_own_measurements(self):
        citation, name = self.widths()
        self.assertAlmostEqual(citation, self.SAMPLE_CITATION_WIDTH, delta=25,
                               msg='the citation no longer matches the width Cambria sets it '
                                   'at — the overlay has drifted off the artwork')
        self.assertAlmostEqual(name, self.SAMPLE_NAME_WIDTH, delta=25,
                               msg='the name no longer matches the artwork')

    def test_the_sample_name_sits_inside_the_gold_rule(self):
        _citation, name = self.widths()
        self.assertLess(name, stars.NAME_MAX_W)

    def test_a_very_long_name_is_shrunk_rather_than_run_off_the_page(self):
        from reportlab.pdfbase import pdfmetrics
        stars._register_fonts()
        long_name = 'Neelendra Kumar Pandey Chandrashekhar Venkataraman'
        size = stars._fit(long_name, stars.FONT_BOLD, stars.NAME_SIZE, stars.NAME_MAX_W)
        self.assertLess(size, stars.NAME_SIZE)
        self.assertLessEqual(
            pdfmetrics.stringWidth(long_name, stars.FONT_BOLD, size), stars.NAME_MAX_W + 1)

    def test_a_short_name_is_not_shrunk(self):
        self.assertEqual(stars._fit('A B', stars.FONT_BOLD, stars.NAME_SIZE, stars.NAME_MAX_W),
                         stars.NAME_SIZE)

    def test_the_artwork_is_landscape_a4(self):
        """The template's aspect ratio must match the page, or the whole design
        is stretched and nobody notices until it is printed."""
        from reportlab.lib.pagesizes import A4, landscape
        page_w, page_h = landscape(A4)
        self.assertAlmostEqual(stars.TPL_W / stars.TPL_H, page_w / page_h, places=2)


class NothingIsInvented(TestCase):

    def test_a_month_is_printed_as_written(self):
        self.assertEqual(stars.format_month('July 2026'), 'July 2026')
        self.assertEqual(stars.format_month('Q2 2026-27'), 'Q2 2026-27')

    def test_a_date_and_a_month_picker_both_become_the_month(self):
        self.assertEqual(stars.format_month(date(2026, 7, 15)), 'July 2026')
        self.assertEqual(stars.format_month('2026-07'), 'July 2026')

    def test_a_blank_month_stays_blank(self):
        for blank in ('', '   ', None):
            self.assertEqual(stars.format_month(blank), '')

    def test_the_percentage_drops_a_pointless_decimal_and_a_typed_sign(self):
        self.assertEqual(stars.format_percent(105), '105')
        self.assertEqual(stars.format_percent(105.0), '105')
        self.assertEqual(stars.format_percent('105%'), '105')
        self.assertEqual(stars.format_percent(' 104 '), '104')

    def test_a_real_decimal_survives(self):
        self.assertEqual(stars.format_percent(104.5), '104.5')

    def test_a_blank_percentage_never_prints_an_empty_bracket(self):
        citation = stars.build_citation('')
        self.assertNotIn('(', citation)
        self.assertNotIn('%)', citation)

    def test_a_custom_citation_wins_outright(self):
        self.assertEqual(stars.build_citation(105, 'for being brilliant.'),
                         'for being brilliant.')

    def test_the_standard_citation_carries_the_figure(self):
        self.assertIn('(105%)', stars.build_citation(105))


class TheCertificateItself(TestCase):

    def test_it_is_a_pdf_carrying_the_name_and_the_figures(self):
        pdf, body = drawn_text(employee_name='Gouri Shankar', month='June 2026',
                               achievement_percent=91, channel=stars.GT)
        self.assertTrue(pdf.startswith(b'%PDF'))
        self.assertIn('gouri shankar', body)
        self.assertIn('june 2026', body)
        self.assertIn('91', body)

    def test_a_figure_nobody_supplied_is_not_printed(self):
        """A blank percentage must not leave '( %)' on a colleague's award."""
        _pdf, body = drawn_text(employee_name='Gouri Shankar', month='June 2026',
                                achievement_percent='', channel=stars.GT)
        self.assertNotIn('( %)', body)
        self.assertIn('for outstanding sales record achievement', body)

    def test_the_filename_names_the_person_and_the_month(self):
        name = stars.certificate_filename('Gouri Shankar', 'June 2026')
        self.assertEqual(name, 'STARS_Certificate_Gouri_Shankar_June_2026.pdf')


@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
class TheCertificateEmail(TestCase):

    def send(self, **kw):
        mail.outbox = []
        opts = dict(month='June 2026', achievement_percent=91,
                    channel=stars.GT, salutation='Mr.')
        opts.update(kw)
        stars.send_stars_certificate_email(
            'gouri@apisindia.com', 'Gouri Shankar', io.BytesIO(b'%PDF-1.4 fake'), **opts)
        return mail.outbox[0]

    def test_it_greets_the_person_by_title_and_name(self):
        self.assertIn('Dear Mr. Gouri Shankar,', self.send().body)

    def test_a_missing_title_is_dropped_rather_than_guessed(self):
        body = self.send(salutation='').body
        self.assertIn('Dear Gouri Shankar,', body)
        self.assertNotIn('Dear Mr', body)
        self.assertNotIn('Dear Ms', body)

    def test_it_is_people_and_cultures_own_wording(self):
        body = self.send().body
        for phrase in [
            'The People &amp; Culture Department is delighted to recognize',
            'of your Primary Sales Target',
            'Keep Inspiring. Keep Growing. Together We Grow More.',
            'People &amp; Culture Department',
        ]:
            self.assertIn(phrase, body, phrase)

    def test_it_names_the_percentage_and_the_month(self):
        body = self.send().body
        self.assertIn('91%', body)
        self.assertIn('June 2026', body)

    def test_a_missing_figure_rewords_the_sentence_rather_than_leaving_a_gap(self):
        body = self.send(achievement_percent='', month='').body
        self.assertNotIn('%', body.split('Warm Regards')[0].replace('&amp;', ''))
        self.assertIn('your performance against your Primary Sales Target', body)

    def test_the_certificate_is_attached(self):
        msg = self.send()
        self.assertEqual(len(msg.attachments), 1)
        self.assertTrue(msg.attachments[0][0].endswith('.pdf'))

    def test_the_winner_is_never_cced_on_their_own_certificate(self):
        mail.outbox = []
        stars.send_stars_certificate_email(
            'gouri@apisindia.com', 'Gouri Shankar', io.BytesIO(b'%PDF'),
            cc=['GOURI@apisindia.com', 'manager@apisindia.com', '  '])
        self.assertEqual(mail.outbox[0].cc, ['manager@apisindia.com'])

    def test_it_is_sent_from_the_hr_letters_account(self):
        from django.conf import settings
        self.assertEqual(self.send().from_email, settings.OFFER_LETTER_EMAIL_HOST_USER)


class TheRecord(TestCase):

    def test_a_row_keeps_what_was_awarded(self):
        cert = StarsCertificate.objects.create(
            employee_code='SL00123', employee_name='Gouri Shankar', salutation='Mr.',
            channel=stars.ALT, award_month='June 2026', achievement_percent='91',
            email_address='gouri@apisindia.com',
            cc_emails='manager@apisindia.com; nsh@apisindia.com')
        self.assertEqual(cert.channel_label, 'Alternate Channels')
        self.assertEqual(cert.cc_list, ['manager@apisindia.com', 'nsh@apisindia.com'])


# ── The Sales Performance Advisory letter ───────────────────────────────────

class TheAdvisoryIsNotAWarning(TestCase):

    def test_it_is_a_warning_letter_type(self):
        from pms.models import WarningLetter
        self.assertIn('sales_advisory', dict(WarningLetter.WARNING_TYPE_CHOICES))

    def test_the_spellings_people_type_reach_it(self):
        from pms.views.warning_letters import _normalise_warning_type
        for typed in ['Sales Performance Advisory & Expectations Letter',
                      'sales advisory', 'Performance Advisory', 'advisory']:
            kind, custom = _normalise_warning_type(typed)
            self.assertEqual(kind, 'sales_advisory', typed)
            self.assertEqual(custom, '')

    def test_its_heading_is_the_advisory_not_a_warning(self):
        heading, _nature = wl._type_text('sales_advisory')
        self.assertIn('Advisory', heading)
        self.assertNotIn('Warning', heading)

    def test_the_letter_is_one_page_and_carries_the_standards(self):
        pdf = wl.generate_warning_letter_pdf(
            employee_name='Saurabh Awasthi', employee_code='SL00321', salutation='Mr',
            warning_type='sales_advisory').getvalue()
        self.assertTrue(pdf.startswith(b'%PDF'))
        self.assertEqual(pdf.count(b'/Type /Page\n'), 1)

    def test_the_figures_can_be_changed_without_a_migration(self):
        """`extra_fields` is the column that exists for exactly this."""
        values = wl.advisory_values({'tc_calls': '50', 'pc_percent': '65%',
                                     'min_hours': '9', 'review_period': 'Q3',
                                     'improvement_period': 'Q4 (Jan-Mar 2027)'})
        blocks = ' '.join(t for _k, t in wl.advisory_blocks(values))
        self.assertIn('50 calls', blocks)
        self.assertIn('65%', blocks)
        self.assertIn('9 hours per day', blocks)
        self.assertIn('Q3 performance', blocks)
        self.assertIn('Q4 (Jan-Mar 2027)', blocks)

    def test_the_first_letters_figures_are_the_fallback(self):
        blocks = ' '.join(t for _k, t in wl.advisory_blocks(wl.advisory_values()))
        self.assertIn('45 calls', blocks)
        self.assertIn('60%', blocks)
        self.assertIn('8 hours per day', blocks)

    def test_it_offers_support_as_well_as_consequences(self):
        blocks = ' '.join(t for _k, t in wl.advisory_blocks(wl.advisory_values()))
        self.assertIn('Performance Improvement Plan (PIP)', blocks)
        self.assertIn('committed to supporting your success', blocks)


@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
class TheAdvisoryEmail(TestCase):

    def send(self, **kw):
        mail.outbox = []
        opts = dict(warning_type='sales_advisory', salutation='Mr')
        opts.update(kw)
        wl.send_warning_letter_email(
            'saurabh@apisindia.com', 'Saurabh Awasthi', io.BytesIO(b'%PDF-1.4 fake'),
            'Sales Performance Advisory & Expectations Letter', **opts)
        return mail.outbox[0]

    def test_it_greets_the_person_by_title_and_name(self):
        self.assertIn('Dear Mr Saurabh Awasthi,', self.send().body)

    def test_the_mail_is_the_letter_not_a_covering_note(self):
        body = self.send().body
        self.assertNotIn('Please find attached a communication', body)
        for phrase in ['The key areas of concern are:',
                       'Discipline drives consistency.',
                       'We look forward to seeing a significant improvement']:
            self.assertIn(phrase, body, phrase)

    def test_the_concerns_are_a_real_list(self):
        self.assertIn('<li', self.send().body)

    def test_the_mail_and_the_pdf_are_built_from_the_same_words(self):
        """One list feeds both, so the letter on file and the letter in the
        inbox cannot drift apart."""
        body = re.sub(r'<[^>]+>', '', self.send().body)
        for _kind, text in wl.advisory_blocks(wl.advisory_values()):
            plain = re.sub(r'<[^>]+>', '', text)
            self.assertIn(plain, body, plain[:60])

    def test_an_ordinary_warning_still_gets_the_short_covering_note(self):
        body = self.send(warning_type='first').body
        self.assertIn('Please find attached a communication', body)
        self.assertNotIn('Discipline drives consistency', body)

    def test_the_placeholder_title_is_not_printed_as_a_name(self):
        self.assertIn('Dear Saurabh Awasthi,', self.send(salutation='Mr./Ms.').body)

    def test_it_is_sent_from_the_hr_letters_account(self):
        from django.conf import settings
        self.assertEqual(self.send().from_email, settings.OFFER_LETTER_EMAIL_HOST_USER)


class TheGateAnswersTheShapeItsCallersTest(TestCase):
    """`_gate` must hand back the refusal, not require_app's (user, err) pair.

    Every handler in the module spells the check as::

        denied = _gate(request)
        if denied:
            return denied

    A 2-tuple is always truthy, so while `_gate` returned the pair a *granted*
    caller returned `(user, None)` to DRF and every endpoint answered 500 —
    the feature was unreachable for everybody, and the symptom on screen was
    an Excel template that downloaded as a corrupt file. Nothing about the old
    code looked wrong: both halves read sensibly on their own.
    """

    def test_a_granted_caller_is_not_refused_with_a_truthy_tuple(self):
        from unittest import mock

        from pms.views import stars_certificates as views

        with mock.patch.object(views, 'require_app', return_value=('a-user', None)):
            self.assertIsNone(views._gate(object()))

    def test_a_refusal_is_passed_straight_through(self):
        from unittest import mock

        from pms.views import stars_certificates as views

        refusal = object()
        with mock.patch.object(views, 'require_app', return_value=(None, refusal)):
            self.assertIs(views._gate(object()), refusal)


class TheSignatoryTitleFollowsTheChannel(TestCase):
    """The post printed under the rule differs between the two channels.

    It used to be part of the artwork and read "National Sales Head" on both
    samples. It is now erased from the template and drawn, so the two heads
    are named by the posts they actually hold. That makes it a second thing
    the channel decides — alongside the signature — and a wrong one is in
    writing on a colleague's award.
    """

    def test_general_trade_is_signed_by_the_national_sales_head_for_gt(self):
        _pdf, text = drawn_text(employee_name='Inder Kumar Kandu',
                                month='July 2026', achievement_percent='105',
                                channel=stars.GT)
        self.assertIn('national sales head - gt', text)
        self.assertNotIn('sales head - ot', text)

    def test_alternate_channels_is_signed_by_the_sales_head_for_ot(self):
        _pdf, text = drawn_text(employee_name='Dinesh Sonawane',
                                month='July 2026', achievement_percent='104',
                                channel=stars.ALT)
        self.assertIn('sales head - ot', text)
        self.assertNotIn('national sales head', text)

    def test_the_two_channels_never_print_the_same_title(self):
        self.assertNotEqual(stars.SIGNATURE_TITLES[stars.GT],
                            stars.SIGNATURE_TITLES[stars.ALT])

    def test_the_title_is_drawn_even_with_no_signature_file_to_put_above_it(self):
        """A missing signature leaves the rule blank for a wet signature. The
        title still has to say who is meant to sign it."""
        _pdf, text = drawn_text(employee_name='Someone', month='July 2026',
                                achievement_percent='101', channel=stars.GT,
                                signature_path='/no/such/signature.png')
        self.assertIn('national sales head - gt', text)

    def test_the_longest_title_stays_inside_the_erased_patch(self):
        """The printed title was erased as far as x=2620; the navy corner
        swoosh begins at 2660. A title set wider than the patch would print
        over artwork, or over the erasure's edge."""
        from PIL import ImageFont

        stars._register_fonts()
        font = ImageFont.truetype(
            os.path.join(stars.FONT_DIR, 'Caladea-Bold.ttf'), stars.TITLE_SIZE)
        for title in stars.SIGNATURE_TITLES.values():
            box = font.getbbox(title, anchor='ls')
            width = box[2] - box[0]
            self.assertLessEqual(width, stars.TITLE_MAX_W, title)
            left = stars.TITLE_CENTRE_X - width / 2
            right = stars.TITLE_CENTRE_X + width / 2
            self.assertGreaterEqual(left, 2150, title)
            self.assertLessEqual(right, 2620, title)


class TheAdvisoryStatesWhatThePersonActuallyDid(TestCase):
    """The four concern bullets can carry this person's own figures.

    The standards ("below the minimum requirement of 8 hours") were always
    printed. What was missing was what THEY did, which is the half that makes
    the letter about them. Asked for on 02-01-2027.

    The rule that matters: a figure nobody supplied is never printed. "0 hours"
    or an empty bracket in a letter about somebody's performance is a
    statement, and a wrong one.
    """

    FULL = {'actual_hours': '5.4 hours', 'actual_tc': '32 calls', 'actual_pc': '41%',
            'actual_aop': '68%',
            'actual_compliance': 'Daily reports filed late in 6 of 12 weeks.'}

    def bullets(self, extra):
        v = wl.advisory_values(extra)
        return [re.sub(r'<[^>]+>', '', t)
                for kind, t in wl.advisory_blocks(v) if kind == 'bullet']

    def test_each_figure_supplied_is_printed_after_its_standard(self):
        text = ' '.join(self.bullets(self.FULL))
        self.assertIn('minimum requirement of 8 hours per day.', text)
        self.assertIn('Your average market working hours are 5.4 hours per day.', text)
        self.assertIn('your TC is 32 calls against 45', text)
        self.assertIn('your PC is 41% against 60%', text)
        self.assertIn('Your secondary sales achievement is 68%', text)
        self.assertIn('Daily reports filed late in 6 of 12 weeks.', text)

    def test_a_figure_nobody_gave_is_not_printed_at_all(self):
        plain = self.bullets({})
        self.assertEqual(
            plain[0],
            'Average market working hours below the minimum requirement of 8 hours per day.')
        joined = ' '.join(plain).lower()
        for leak in ('your average', 'your tc', 'your pc', 'secondary sales achievement is'):
            self.assertNotIn(leak, joined)

    def test_tc_and_pc_are_independent_within_one_bullet(self):
        """One bullet, two numbers. A letter holding PC and not TC must say so
        rather than inventing a TC figure or dropping the PC one."""
        only_pc = ' '.join(self.bullets({'actual_pc': '52%'}))
        self.assertIn('your PC is 52% against 60%', only_pc)
        self.assertNotIn('your TC', only_pc)

        only_tc = ' '.join(self.bullets({'actual_tc': '30 calls'}))
        self.assertIn('your TC is 30 calls against 45', only_tc)
        self.assertNotIn('your PC', only_tc)

    def test_the_actuals_are_measured_against_this_letters_own_standards(self):
        """A letter that raises the TC standard must compare against the raised
        one, not against the default."""
        text = ' '.join(self.bullets({'actual_tc': '40 calls', 'tc_calls': '50'}))
        self.assertIn('your TC is 40 calls against 50', text)

    def test_the_figures_reach_the_email_as_well_as_the_pdf(self):
        html = wl._advisory_email_html('Mr Saurabh Awasthi', self.FULL)
        self.assertIn('5.4 hours', html)
        self.assertIn('32 calls', html)
        self.assertIn('68%', html)
        self.assertIn('Daily reports filed late', html)


class TheAdvisorySubjectNamesTheCodeAndZone(TestCase):
    """'Sales Performance Advisory & Expectations Letter -SL00123 (North)'.

    People & Culture's own format. The warnings' "Private & Confidential"
    subject is wrong for it — this is not a disciplinary notice.
    """

    def test_it_carries_the_employee_code_and_the_zone(self):
        self.assertEqual(
            wl.advisory_subject('SL00123', 'North'),
            'Sales Performance Advisory & Expectations Letter -SL00123 (North)')

    def test_a_missing_zone_leaves_no_empty_bracket(self):
        self.assertEqual(wl.advisory_subject('SL00123', ''),
                         'Sales Performance Advisory & Expectations Letter -SL00123')

    def test_a_missing_code_leaves_no_dangling_dash(self):
        self.assertEqual(wl.advisory_subject('', 'North'),
                         'Sales Performance Advisory & Expectations Letter (North)')
        self.assertEqual(wl.advisory_subject('', ''),
                         'Sales Performance Advisory & Expectations Letter')

    def test_the_advisory_mail_uses_it_and_the_warnings_do_not(self):
        mail.outbox = []
        wl.send_warning_letter_email(
            'saurabh@apisindia.com', 'Saurabh Awasthi', io.BytesIO(b'%PDF-1.4 '),
            'Sales Performance Advisory & Expectations Letter',
            warning_type='sales_advisory', employee_code='SL00123',
            extra_fields={'zone': 'North'})
        self.assertEqual(
            mail.outbox[0].subject,
            'Sales Performance Advisory & Expectations Letter -SL00123 (North)')

        mail.outbox = []
        wl.send_warning_letter_email(
            'rahul@apisindia.com', 'Rahul Sharma', io.BytesIO(b'%PDF-1.4 '),
            'First Written Warning', warning_type='first', employee_code='EMP001')
        self.assertIn('Private & Confidential', mail.outbox[0].subject)
        self.assertNotIn('EMP001', mail.outbox[0].subject)


class TheTemplateAsksOnlyForWhatTheLetterUses(TestCase):
    """Two templates, each carrying that letter's own columns.

    One sheet served both for a release and was reported as "a lot of things
    ... which is confusion" on 02-01-2027: thirty-odd columns, two thirds of
    them blank on any given row, and four of them — Function, Grade, Cadre,
    Date of Joining — collected, stored and printed by NOTHING.
    """

    def columns(self, advisory=False):
        from rest_framework.request import Request
        from rest_framework.test import APIRequestFactory

        import openpyxl

        from pms.views.warning_letters import WarningLetterTemplateView

        url = '/x/?type=sales_advisory' if advisory else '/x/'
        resp = WarningLetterTemplateView().get(Request(APIRequestFactory().get(url)))
        self.assertEqual(resp.status_code, 200)
        wb = openpyxl.load_workbook(io.BytesIO(resp.content))
        return [c.value for c in wb.worksheets[0][1]]

    def test_every_column_printed_is_one_the_upload_understands(self):
        """A renamed column does not fail — it silently stops feeding the
        letter, which generates anyway, just without that figure."""
        from pms.views.warning_letters import HEADER_MAP

        for advisory in (False, True):
            for col in self.columns(advisory):
                key = str(col).strip().lower().replace('*', '').strip()
                self.assertIn(key, HEADER_MAP,
                              f'template column {col!r} is not in HEADER_MAP')

    def test_the_advisory_sheet_asks_for_its_figures_and_no_incident(self):
        cols = [str(c).lower() for c in self.columns(advisory=True)]
        for wanted in ('zone', 'avg hours worked', 'tc achieved', 'pc achieved',
                       'aop achieved', 'compliance remark'):
            self.assertIn(wanted, cols)
        for absent in ('incident date', 'incident description', 'response due (days)',
                       'previous warning reference'):
            self.assertNotIn(absent, cols)

    def test_the_warning_sheet_keeps_its_incident_columns_and_no_figures(self):
        cols = [str(c).lower() for c in self.columns()]
        for wanted in ('incident date', 'incident description', 'response due (days)'):
            self.assertIn(wanted, cols)
        for absent in ('zone', 'avg hours worked', 'aop achieved'):
            self.assertNotIn(absent, cols)

    def test_the_four_columns_nothing_ever_printed_are_gone_from_both(self):
        for advisory in (False, True):
            cols = [str(c).lower() for c in self.columns(advisory)]
            for dead in ('function', 'grade', 'cadre', 'date of joining'):
                self.assertNotIn(dead, cols)

    def test_an_older_sheet_still_uploads(self):
        """Those four are gone from the template but still understood, so a
        sheet filled in before today is not rejected."""
        from pms.views.warning_letters import HEADER_MAP

        for old in ('function', 'grade', 'cadre', 'date of joining'):
            self.assertIn(old, HEADER_MAP)


class ABulkAdvisoryRunNeverTurnsIntoAWarning(TestCase):
    """The one that matters when a whole zone is mailed in one press.

    `_normalise_warning_type` defaulted to `'first'` whatever sheet it was
    reading, so on the advisory template a blank Warning Type cell -- or one
    typo in it -- produced a **First Written Warning**: the disciplinary
    heading, the "such conduct is not in line with the standards of
    discipline" paragraph, and a mail subject saying Private & Confidential,
    sent to a colleague the letter exists to encourage. Nothing told HR it
    had happened. Found by auditing the bulk path on 02-01-2027, before the
    first real run.
    """

    def test_a_blank_type_on_the_advisory_sheet_stays_an_advisory(self):
        from pms.views.warning_letters import _normalise_warning_type
        for blank in ('', '   ', None):
            self.assertEqual(
                _normalise_warning_type(blank, default='sales_advisory'),
                ('sales_advisory', ''))

    def test_a_misspelt_advisory_is_still_an_advisory(self):
        from pms.views.warning_letters import _normalise_warning_type
        for typo in ('Sales Perfromance Advisory', 'Performance Advisory Letter',
                     'sales performance advisry'):
            kind, label = _normalise_warning_type(typo, default='sales_advisory')
            self.assertEqual(kind, 'sales_advisory')
            # ...and the misspelling is NOT printed as the letter's heading.
            self.assertEqual(label, '')

    def test_the_warning_sheet_is_unchanged(self):
        """A blank still means First Written Warning there, and custom
        wording is still used as the heading -- the template says so."""
        from pms.views.warning_letters import _normalise_warning_type
        self.assertEqual(_normalise_warning_type(''), ('first', ''))
        self.assertEqual(_normalise_warning_type('Habitual Lateness Notice'),
                         ('first', 'Habitual Lateness Notice'))
        self.assertEqual(_normalise_warning_type('Final Warning'), ('final', ''))

    def test_a_recognised_type_is_told_apart_from_a_fallback(self):
        """What the upload's warning to HR is built on."""
        from pms.views.warning_letters import _known_warning_type
        for good in ('Sales Performance Advisory', 'SALES ADVISORY',
                     'Final Warning', 'show-cause notice'):
            self.assertTrue(_known_warning_type(good), good)
        for bad in ('', None, 'Sales Perfromance Advisory', 'Whatever'):
            self.assertFalse(_known_warning_type(bad), bad)

    def test_the_sheet_is_identified_by_its_columns_not_its_name(self):
        """The advisory sheet carries the actuals and no incident columns.

        A sheet's NAME is the first thing somebody renames, so the default
        above is chosen on the columns. These two tuples are the test's whole
        point: if a future column lands in both lists the detection silently
        stops working and every typo is a warning letter again.
        """
        from pms.views.warning_letters import (_TPL_COMMON, _TPL_ADVISORY,
                                               _TPL_WARNING, HEADER_MAP)

        def fields(headers):
            return {HEADER_MAP[h.lower().replace('*', '').strip()] for h in headers}

        advisory_only = ('review_period', 'improvement_period', 'actual_hours',
                         'actual_tc', 'actual_pc', 'actual_aop', 'actual_compliance')
        warning_only = ('incident_description', 'corrective_action',
                        'previous_warning_ref', 'response_due_days', 'subject')

        adv = fields(_TPL_COMMON + _TPL_ADVISORY)
        warn = fields(_TPL_COMMON + _TPL_WARNING)

        self.assertTrue(any(k in adv for k in advisory_only))
        self.assertFalse(any(k in adv for k in warning_only))
        self.assertTrue(any(k in warn for k in warning_only))
        self.assertFalse(any(k in warn for k in advisory_only))

    def test_the_advisory_attachment_is_not_called_a_warning(self):
        """It is mailed to the person it is about, who reads the filename
        before they read the letter."""
        from pms.views.warning_letters import _warning_filename
        from pms.models import WarningLetter
        import datetime

        adv = WarningLetter(employee_code='SL00123', warning_type='sales_advisory',
                            letter_date=datetime.date(2027, 1, 2))
        warn = WarningLetter(employee_code='EMP001', warning_type='first',
                             letter_date=datetime.date(2027, 1, 2))
        self.assertEqual(_warning_filename(adv), 'SL00123_Advisory 2027-01-02.pdf')
        self.assertEqual(_warning_filename(warn), 'EMP001_Warning 2027-01-02.pdf')

    def test_the_standards_can_be_changed_without_a_release(self):
        """`extra_fields` exists so a figure can move without a migration, and
        the three the letter quotes were reachable from neither the sheet nor
        the form -- so a quarter on a different plan would have printed 45 TC
        calls and 60% PC regardless."""
        from pms.views.warning_letters import HEADER_MAP, ADVISORY_SHEET_FIELDS
        from pms.warning_letter import ADVISORY_DEFAULTS, advisory_values

        for key in ADVISORY_DEFAULTS:
            self.assertIn(key, ADVISORY_SHEET_FIELDS, key)
            self.assertIn(key, set(HEADER_MAP.values()), key)

        v = advisory_values({'min_hours': '9', 'tc_calls': '50', 'pc_percent': '65%'})
        self.assertEqual((v['min_hours'], v['tc_calls'], v['pc_percent']),
                         ('9', '50', '65%'))

    def test_a_moved_standard_is_what_the_actual_is_compared_against(self):
        """'your TC is 32 against 50' -- this letter's plan, not the default."""
        from pms.warning_letter import advisory_values, advisory_concern_actuals
        _, tc_pc, _, _ = advisory_concern_actuals(advisory_values({
            'tc_calls': '50', 'pc_percent': '65%',
            'actual_tc': '32 calls', 'actual_pc': '41%'}))
        self.assertIn('32 calls against 50', tc_pc)
        self.assertIn('41% against 65%', tc_pc)
        self.assertNotIn('45', tc_pc)
