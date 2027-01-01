"""What the automatic birthday / anniversary mail must not get wrong.

The expensive failures here are all silent ones: a mail that goes twice, a
mail that prints somebody's age, a mail that goes to somebody whose day it is
not, or a leap-day birthday that quietly never arrives. None of those look
broken from the outside, so each one is pinned here.
"""
import re
from datetime import date

from django.core import mail
from django.test import TestCase, override_settings

from accounts import celebration_mail as cm
from accounts.models import BroadcastMailLog, PortalUser


def person(code, name='TEST PERSON', email='', dob=None, doj=None, active=True):
    return PortalUser.objects.create(
        employee_code=code, name=name, email=email or None,
        date_of_birth=dob, date_of_joining=doj, is_active=active)


@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
                   EMAIL_DEV_ONLY=True)
class WhoGetsMailed(TestCase):
    """`celebrants()` inherits the dashboard card's rules. These prove it."""

    def test_a_birthday_today_is_mailed(self):
        person('E1', dob=date(1990, 3, 15), email='a@apisindia.com')
        got = cm.celebrants(date(2027, 3, 15))
        self.assertEqual(len(got), 1)
        self.assertTrue(got[0].is_birthday)

    def test_a_birthday_tomorrow_is_not(self):
        person('E1', dob=date(1990, 3, 16), email='a@apisindia.com')
        self.assertEqual(cm.celebrants(date(2027, 3, 15)), [])

    def test_an_anniversary_today_is_mailed_with_its_years(self):
        person('E1', doj=date(2022, 3, 15), email='a@apisindia.com')
        got = cm.celebrants(date(2027, 3, 15))
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0].years, 5)

    def test_a_first_anniversary_has_not_happened_yet(self):
        """Same rule as the celebrations card: "1 year" is the point of an
        anniversary and the day somebody joined is not one."""
        person('E1', doj=date(2027, 3, 15), email='a@apisindia.com')
        self.assertEqual(cm.celebrants(date(2027, 3, 15)), [])

    def test_a_leap_day_birthday_arrives_on_the_28th(self):
        """Somebody born on 29 February still has a birthday every year."""
        person('E1', dob=date(1992, 2, 29), email='a@apisindia.com')
        self.assertEqual(len(cm.celebrants(date(2027, 2, 28))), 1)

    def test_a_leap_day_birthday_is_not_also_mailed_on_the_1st(self):
        person('E1', dob=date(1992, 2, 29), email='a@apisindia.com')
        self.assertEqual(cm.celebrants(date(2027, 3, 1)), [])

    def test_somebody_who_has_left_is_never_mailed(self):
        person('E1', dob=date(1990, 3, 15), email='a@apisindia.com', active=False)
        self.assertEqual(cm.celebrants(date(2027, 3, 15)), [])

    def test_no_date_in_hrms_is_nobody_to_mail(self):
        person('E1', email='a@apisindia.com')
        self.assertEqual(cm.celebrants(date(2027, 3, 15)), [])

    def test_no_address_is_reported_rather_than_dropped_silently(self):
        """They cannot be mailed and the command has to be able to say so --
        the fix is an address in HRMS, which needs the record naming."""
        person('E1', dob=date(1990, 3, 15))
        self.assertEqual(cm.celebrants(date(2027, 3, 15)), [])
        missing = cm.without_address(date(2027, 3, 15))
        self.assertEqual([c.person.employee_code for c in missing], ['E1'])

    def test_both_occasions_on_one_day_are_two_mails(self):
        person('E1', dob=date(1990, 3, 15), doj=date(2022, 3, 15),
               email='a@apisindia.com')
        got = cm.celebrants(date(2027, 3, 15))
        self.assertEqual(sorted(c.occasion for c in got),
                         sorted([cm.BIRTHDAY, cm.ANNIVERSARY]))


@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
                   EMAIL_DEV_ONLY=True)
class OneJanuaryIsNotABirthday(TestCase):
    """Measured on the live directory: 35 people carry 1 January, 16.3x the
    average day, with birth years spread normally. It is HRMS's stand-in for
    "not known", and mailing it would wish 35 people a happy birthday on a day
    that is not theirs, every year, from the company's own address."""

    JAN1 = date(2027, 1, 1)

    def test_a_placeholder_birthday_is_not_mailed(self):
        person('E1', dob=date(1994, 1, 1), email='a@apisindia.com')
        self.assertEqual(cm.celebrants(self.JAN1), [])

    def test_it_is_reported_rather_than_silently_dropped(self):
        """A held-back record is one somebody has to fix in HRMS."""
        person('E1', dob=date(1994, 1, 1), email='a@apisindia.com')
        held = cm.placeholder_held_back(self.JAN1)
        self.assertEqual([c.person.employee_code for c in held], ['E1'])

    def test_it_can_be_sent_once_somebody_confirms_the_date(self):
        person('E1', dob=date(1994, 1, 1), email='a@apisindia.com')
        self.assertEqual(len(cm.celebrants(self.JAN1, include_placeholder=True)), 1)

    def test_a_real_january_2nd_birthday_is_untouched(self):
        """The guard is one date, not "early January"."""
        person('E1', dob=date(1994, 1, 2), email='a@apisindia.com')
        self.assertEqual(len(cm.celebrants(date(2027, 1, 2))), 1)

    def test_a_1_january_ANNIVERSARY_is_still_mailed(self):
        """Joining on the 1st is not suspect -- the same directory onboards 25
        people on 1 April and 24 on 1 October, in real batches. Applying the
        birthday guard to anniversaries would silence every batch intake."""
        person('E1', doj=date(2022, 1, 1), email='a@apisindia.com')
        got = cm.celebrants(self.JAN1)
        self.assertEqual(len(got), 1)
        self.assertFalse(got[0].is_birthday)

    def test_somebody_with_both_still_gets_the_anniversary_only(self):
        person('E1', dob=date(1994, 1, 1), doj=date(2022, 1, 1),
               email='a@apisindia.com')
        got = cm.celebrants(self.JAN1)
        self.assertEqual([c.occasion for c in got], [cm.ANNIVERSARY])

    def test_a_held_back_record_is_not_also_in_the_no_address_list(self):
        """One record under two headings asks somebody to fix an address so a
        mail can go out on a day that is not their birthday."""
        person('E1', dob=date(1994, 1, 1))
        self.assertEqual(cm.without_address(self.JAN1), [])
        self.assertEqual(len(cm.placeholder_held_back(self.JAN1)), 1)


@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
                   EMAIL_DEV_ONLY=True)
class SendingTwiceIsHarmless(TestCase):
    """The cron may run every hour and somebody may run the command by hand.
    Neither may cost a colleague a second identical mail."""

    def setUp(self):
        self.p = person('E1', dob=date(1990, 3, 15), email='a@apisindia.com')
        self.day = date(2027, 3, 15)

    def test_a_second_run_sends_nothing(self):
        cm.send_all(cm.still_to_send(self.day), self.day)
        self.assertEqual(len(mail.outbox), 1)
        cm.send_all(cm.still_to_send(self.day), self.day)
        self.assertEqual(len(mail.outbox), 1)

    def test_the_log_row_carries_the_day(self):
        """Next year is a new campaign, not a re-reading of this one."""
        cm.send_all(cm.still_to_send(self.day), self.day)
        row = BroadcastMailLog.objects.get()
        self.assertEqual(row.campaign, 'birthday-2027-03-15')
        self.assertTrue(row.ok)

    def test_next_year_is_a_different_campaign_so_it_sends_again(self):
        cm.send_all(cm.still_to_send(self.day), self.day)
        later = date(2028, 3, 15)
        cm.send_all(cm.still_to_send(later), later)
        self.assertEqual(len(mail.outbox), 2)

    def test_a_failed_row_is_retried(self):
        BroadcastMailLog.objects.create(
            campaign='birthday-2027-03-15', address='a@apisindia.com',
            ok=False, error='boom')
        self.assertEqual(len(cm.still_to_send(self.day)), 1)

    def test_a_preview_writes_no_log_row(self):
        """Proof-reading the letter must not mark a real recipient done."""
        cm.send_all(cm.celebrants(self.day), self.day, log=False)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(BroadcastMailLog.objects.count(), 0)
        self.assertEqual(len(cm.still_to_send(self.day)), 1)


class TheLetterItself(TestCase):

    def test_a_birthday_never_mentions_age(self):
        """The one rule in this module that is about the reader rather than
        the plumbing. The directory holds a birth year; no mail prints it, and
        no mail prints anything derived from it.

        Asserted as "carries no number at all", which is the strongest form
        available and is true of a birthday greeting anyway -- there is nothing
        numeric to say. ("May the year ahead" is fine and is why this is not a
        test on the word "year".) The HTML is excluded from the digit check
        only because its colours and font sizes are numbers; it is still
        checked for the words.
        """
        subj, text, html = cm.build_mail('RAJESH KUMAR', cm.BIRTHDAY)
        for blob in (subj, text):
            self.assertFalse([c for c in blob if c.isdigit()],
                             f'a birthday mail should carry no number: {blob!r}')
        # On word boundaries, not substrings: `background-image` contains
        # "age", which is how the first cut of this test failed.
        for blob in (subj, text, html):
            for word in ('age', 'years old', 'turning', 'birth year'):
                self.assertIsNone(re.search(rf'\b{word}\b', blob, re.I),
                                  f'{word!r} should not be in a birthday mail')

    def test_an_anniversary_does_not_leak_the_joining_year_either(self):
        """Years of service is the point of an anniversary and is published.
        The date somebody joined is not, and nothing needs it."""
        _, text, _ = cm.build_mail('RAJESH KUMAR', cm.ANNIVERSARY, 5)
        self.assertNotIn('2022', text)

    def test_a_birthday_carries_no_years_badge(self):
        self.assertIsNone(cm.Celebrant(PortalUser(name='X'), cm.BIRTHDAY).years)

    def test_an_anniversary_says_how_many_years(self):
        subj, text, html = cm.build_mail('RAJESH KUMAR', cm.ANNIVERSARY, 5)
        self.assertIn('5 years with APIS India', subj)
        self.assertIn('5 YEARS WITH APIS INDIA', text)

    def test_one_year_is_singular(self):
        self.assertEqual(cm.years_line(1), '1 year with APIS India')
        self.assertEqual(cm.years_line(2), '2 years with APIS India')

    def test_a_shouted_name_is_title_cased(self):
        """HRMS stores most names in capitals and "Dear RAJESH KUMAR" is not
        how anybody addresses a colleague."""
        subj, text, _ = cm.build_mail('RAJESH KUMAR', cm.BIRTHDAY)
        self.assertIn('Rajesh Kumar', subj)
        self.assertIn('Dear Rajesh Kumar,', text)

    def test_an_already_cased_name_is_left_exactly_alone(self):
        _, text, _ = cm.build_mail('K.V. Rao', cm.BIRTHDAY)
        self.assertIn('Dear K.V. Rao,', text)

    def test_the_milestone_line_is_not_on_every_anniversary(self):
        """A sentence that appears every year is one nobody reads."""
        self.assertTrue(cm.milestone(5))
        self.assertTrue(cm.milestone(10))
        self.assertFalse(cm.milestone(7))
        self.assertFalse(cm.milestone(13))

    def test_the_html_has_no_unfilled_placeholders(self):
        """An f-string slot that never got a value renders as a literal brace
        in somebody's inbox."""
        for occasion, years in [(cm.BIRTHDAY, None), (cm.ANNIVERSARY, 5)]:
            _, _, html = cm.build_mail('RAJESH KUMAR', occasion, years)
            self.assertNotIn('{', html)
            self.assertNotIn('}', html)

    def test_both_copies_of_the_letter_say_the_same_things(self):
        """The text part is a real letter, not a note saying to turn HTML on.
        If the two drift, half the company reads a different mail."""
        for occasion, years in [(cm.BIRTHDAY, None), (cm.ANNIVERSARY, 5)]:
            _, text, html = cm.build_mail('RAJESH KUMAR', occasion, years)
            self.assertIn('Dear Rajesh Kumar,', text)
            self.assertIn('Dear Rajesh Kumar,', html)
            self.assertIn('People & Culture', text)
            self.assertIn('People &amp; Culture', html)
            for para in (cm.BIRTHDAY_BODY if occasion == cm.BIRTHDAY
                         else cm.ANNIVERSARY_BODY):
                self.assertIn(para, text)

    def test_every_text_colour_is_readable_on_what_is_behind_it(self):
        """The light theme's one real risk, and it went wrong once already.

        On the dark design a bright cyan headline and a pale grey caption were
        both fine. Lightening the ground inverted that: #F5C451 became
        invisible as text, and the caption grey fell to 3.85:1 on the wash --
        on the 11px eyebrow and footer, the smallest type in the mail. This
        pins the 4.5:1 floor so the next person who lightens a constant finds
        out here rather than in somebody's inbox.
        """
        def luminance(hex_colour):
            h = hex_colour.lstrip('#')
            parts = [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]
            parts = [(v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4)
                     for v in parts]
            return 0.2126 * parts[0] + 0.7152 * parts[1] + 0.0722 * parts[2]

        def contrast(fg, bg):
            a, b = luminance(fg), luminance(bg)
            return (max(a, b) + 0.05) / (min(a, b) + 0.05)

        for occasion in cm.OCCASIONS:
            t = cm.THEME[occasion]
            pairs = [
                ('headline on the wash', t['accent'], t['wash']),
                ('eyebrow on the wash', cm.MUTED, t['wash']),
                ('name on the wash', cm.TEXT, t['wash']),
                ('badge text on the card', t['accent'], cm.CARD),
                ('body on the card', cm.TEXT, cm.CARD),
                ('sign-off on the card', cm.MUTED, cm.CARD),
                ('footer on the ground', cm.MUTED, cm.GROUND),
            ]
            for what, fg, bg in pairs:
                got = contrast(fg, bg)
                self.assertGreaterEqual(
                    got, 4.5,
                    f'{occasion}: {what} is {got:.2f}:1 ({fg} on {bg}) — '
                    f'normal text needs 4.5:1')

    def test_the_design_is_light(self):
        """A guard on the whole palette rather than on one colour: the ground
        the reader sees is pale and the body copy on it is dark. Inverting this
        is what "make it lighter" was asking to undo."""
        self.assertGreater(int(cm.GROUND.lstrip('#')[0:2], 16), 0xD0)
        self.assertEqual(cm.CARD, '#FFFFFF')
        self.assertLess(int(cm.TEXT.lstrip('#')[0:2], 16), 0x40)
        for occasion in cm.OCCASIONS:
            wash = cm.THEME[occasion]['wash']
            self.assertGreater(int(wash.lstrip('#')[0:2], 16), 0xD0, wash)

    def test_the_two_occasions_do_not_look_the_same(self):
        """Told apart by colour as well as wording."""
        _, _, birthday = cm.build_mail('X', cm.BIRTHDAY)
        _, _, anniv = cm.build_mail('X', cm.ANNIVERSARY, 5)
        self.assertIn(cm.THEME[cm.BIRTHDAY]['accent'], birthday)
        self.assertNotIn(cm.THEME[cm.ANNIVERSARY]['accent'], birthday)
        self.assertIn(cm.THEME[cm.ANNIVERSARY]['accent'], anniv)


@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
                   EMAIL_DEV_ONLY=True)
class ItAgreesWithTheDashboard(TestCase):
    """`wishes.next_occurrence` decides the day in both places. If this module
    ever grows its own copy, the card and the mail can disagree and nothing
    reveals it until somebody's birthday."""

    def test_it_uses_the_same_function_the_card_does(self):
        from accounts import wishes
        self.assertIs(cm.wishes.next_occurrence, wishes.next_occurrence)

    def test_a_day_the_card_would_not_offer_is_a_day_this_does_not_mail(self):
        from accounts import wishes
        p = person('E1', dob=date(1990, 3, 15), email='a@apisindia.com')
        for day in (date(2027, 3, 14), date(2027, 3, 15), date(2027, 3, 16)):
            card = wishes.occasion_date_for(p, cm.BIRTHDAY, day) is not None
            mailed = bool(cm.celebrants(day))
            self.assertEqual(card, mailed, f'disagreed on {day}')
