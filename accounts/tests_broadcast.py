"""The New Year broadcast: addressing, resumability and the size guard.

What these pin down is everything about a company-wide mail that cannot be
noticed by looking at one mail: that a second run does not mail anybody
twice, that an oversized attachment is refused before the first send rather
than failing seven hundred times, and that a shouted HRMS name is not what a
colleague reads after "Dear".
"""
from pathlib import Path
from tempfile import TemporaryDirectory

from django.core import mail
from django.core.management import call_command
from django.test import TestCase, override_settings

from accounts import broadcast
from accounts.models import BroadcastMailLog, PortalUser


def person(code, address, name):
    return PortalUser.objects.create(employee_code=code, email=address, name=name)


@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
                   EMAIL_DEV_ONLY=True)
class BroadcastTests(TestCase):

    def setUp(self):
        mail.outbox = []
        self.a = person('HO0001', 'a@example.com', 'PRAVEEN SHARMA')
        self.b = person('HO0002', 'b@example.com', 'Anita Dcosta')
        self.c = person('SL0003', 'c@example.com', 'ramesh kumar')

    # ── who it goes to ──────────────────────────────────────────────────────

    def test_somebody_with_no_address_is_not_a_recipient(self):
        PortalUser.objects.create(employee_code='NA0001', email=None, name='No Address')
        self.assertEqual(broadcast.recipients().count(), 3)

    def test_somebody_who_has_left_is_not_a_recipient(self):
        self.c.is_active = False
        self.c.save(update_fields=['is_active'])
        self.assertNotIn(self.c, list(broadcast.recipients()))

    # ── the name after "Dear" ───────────────────────────────────────────────

    def test_a_shouted_hrms_name_is_not_what_a_colleague_reads(self):
        self.assertEqual(broadcast.salutation('PRAVEEN SHARMA'), 'Praveen Sharma')

    def test_a_name_already_cased_is_left_exactly_as_the_directory_has_it(self):
        # title() would turn this into "Anita Dcosta" either way, but it would
        # also damage "McLeod" and "K.V. Rao" - so a cased name is not touched.
        self.assertEqual(broadcast.salutation('Anita McLeod'), 'Anita McLeod')

    def test_a_person_with_no_name_still_gets_a_greeting(self):
        self.assertEqual(broadcast.salutation(''), 'Colleague')

    def test_the_letter_names_the_person_and_nothing_else_personal(self):
        _, text, html = broadcast.build_mail('PRAVEEN SHARMA')
        self.assertIn('Dear Praveen Sharma', text)
        self.assertIn('Dear Praveen Sharma', html)
        self.assertNotIn('PRAVEEN', text)
        self.assertNotIn('Employee Name', text)

    def test_the_letter_says_the_video_is_attached_when_it_is(self):
        _, text, html = broadcast.build_mail('Anita', attached_name='md-message.mp4')
        self.assertIn('md-message.mp4', text)
        self.assertIn('md-message.mp4', html)

    # ── the size guard ──────────────────────────────────────────────────────

    def test_an_oversized_video_is_refused_before_a_single_mail_goes_out(self):
        with TemporaryDirectory() as d:
            big = Path(d) / 'message.mp4'
            big.write_bytes(b'0' * (broadcast.MAX_ATTACHMENT_BYTES + 1))
            with self.assertRaises(ValueError) as caught:
                broadcast.read_attachment(big)
            self.assertIn('25 MB', str(caught.exception))
        self.assertEqual(mail.outbox, [])

    def test_a_video_within_the_limit_is_read_with_its_type(self):
        with TemporaryDirectory() as d:
            small = Path(d) / 'message.mp4'
            small.write_bytes(b'0' * 1024)
            name, blob, kind = broadcast.read_attachment(small)
        self.assertEqual(name, 'message.mp4')
        self.assertEqual(len(blob), 1024)
        self.assertEqual(kind, 'video/mp4')

    def test_a_missing_file_is_refused_by_name(self):
        with self.assertRaises(ValueError):
            broadcast.read_attachment('nothing/here/message.mp4')

    # ── resumability: the whole reason the log table exists ─────────────────

    def test_everybody_is_mailed_once_and_each_gets_their_own_mail(self):
        sent, failed = broadcast.send_all(list(broadcast.recipients()), sleep=0)
        self.assertEqual((sent, failed), (3, 0))
        self.assertEqual(len(mail.outbox), 3)
        self.assertEqual({m.to[0] for m in mail.outbox},
                         {'a@example.com', 'b@example.com', 'c@example.com'})

    def test_a_second_run_mails_nobody_twice(self):
        call_command('send_new_year_wishes', sleep=0, stdout=None)
        first = len(mail.outbox)
        self.assertEqual(first, 3)
        call_command('send_new_year_wishes', sleep=0, stdout=None)
        self.assertEqual(len(mail.outbox), first, 'the company was mailed twice')

    def test_an_interrupted_run_resumes_at_exactly_the_people_it_missed(self):
        BroadcastMailLog.objects.create(campaign=broadcast.CAMPAIGN,
                                        address='a@example.com', ok=True)
        call_command('send_new_year_wishes', sleep=0, stdout=None)
        self.assertEqual({m.to[0] for m in mail.outbox},
                         {'b@example.com', 'c@example.com'})

    def test_a_failed_send_is_retried_by_the_next_run(self):
        BroadcastMailLog.objects.create(campaign=broadcast.CAMPAIGN,
                                        address='a@example.com', ok=False,
                                        error='SMTPDataError')
        call_command('send_new_year_wishes', sleep=0, stdout=None)
        self.assertIn('a@example.com', {m.to[0] for m in mail.outbox})

    def test_a_dry_run_sends_nothing_and_logs_nothing(self):
        call_command('send_new_year_wishes', dry_run=True, stdout=None)
        self.assertEqual(mail.outbox, [])
        self.assertEqual(BroadcastMailLog.objects.count(), 0)

    def test_a_test_send_to_one_person_does_not_mark_the_real_run_done(self):
        call_command('send_new_year_wishes', only='a@example.com', sleep=0, stdout=None)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(BroadcastMailLog.objects.count(), 0,
                         'a proof-read send must not count as the real one')
        call_command('send_new_year_wishes', sleep=0, stdout=None)
        self.assertIn('a@example.com', {m.to[0] for m in mail.outbox[1:]})

    def test_the_log_records_who_it_went_to_for_reading_the_morning_after(self):
        broadcast.send_all([self.a], sleep=0)
        row = BroadcastMailLog.objects.get(address='a@example.com')
        self.assertTrue(row.ok)
        self.assertEqual(row.employee_code, 'HO0001')
        self.assertEqual(row.name, 'PRAVEEN SHARMA')


@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
                   EMAIL_DEV_ONLY=True)
class OfficialAndManualTests(TestCase):
    """Most of the company is on a personal address, and some people are
    written to by hand. Both of those have to be sayable without editing code
    on the evening of the send."""

    def setUp(self):
        mail.outbox = []
        self.work = person('HO0001', 'praveen@apisindia.com', 'PRAVEEN SHARMA')
        self.gmail = person('SL0002', 'ramesh.kumar@gmail.com', 'RAMESH KUMAR')
        self.other = person('SL0003', 'sunita@yahoo.co.in', 'SUNITA RAO')
        # The directory really does carry this one - it turned up in the first
        # dry run on QA, and a letter beginning "Dear Admin" is exactly what
        # the skip list is for.
        self.admin = person('A001', 'admin@apisindia.com', 'Admin')

    # ── official vs personal ────────────────────────────────────────────────

    def test_a_company_address_is_recognised_and_a_personal_one_is_not(self):
        self.assertTrue(broadcast.is_official('praveen@apisindia.com'))
        self.assertFalse(broadcast.is_official('ramesh.kumar@gmail.com'))

    def test_a_lookalike_domain_is_not_a_company_address(self):
        # The suffix match has to include the @, or "notapisindia.com" passes.
        self.assertFalse(broadcast.is_official('someone@notapisindia.com'))
        self.assertFalse(broadcast.is_official('apisindia.com@gmail.com'))

    def test_official_only_leaves_the_personal_addresses_alone(self):
        call_command('send_new_year_wishes', domain='official', sleep=0, stdout=None)
        self.assertEqual({m.to[0] for m in mail.outbox},
                         {'praveen@apisindia.com', 'admin@apisindia.com'})

    def test_personal_only_leaves_the_company_addresses_alone(self):
        call_command('send_new_year_wishes', domain='personal', sleep=0, stdout=None)
        self.assertEqual({m.to[0] for m in mail.outbox},
                         {'ramesh.kumar@gmail.com', 'sunita@yahoo.co.in'})

    def test_the_default_is_still_everybody(self):
        call_command('send_new_year_wishes', sleep=0, stdout=None)
        self.assertEqual(len(mail.outbox), 4)

    def test_a_narrowed_run_does_not_mark_the_people_it_skipped_as_done(self):
        call_command('send_new_year_wishes', domain='official', sleep=0, stdout=None)
        call_command('send_new_year_wishes', domain='personal', sleep=0, stdout=None)
        # Two narrowed runs together reach the whole company, exactly once each.
        self.assertEqual(len(mail.outbox), 4)
        self.assertEqual(BroadcastMailLog.objects.filter(ok=True).count(), 4)

    # ── the manual half ─────────────────────────────────────────────────────

    def test_somebody_named_by_code_is_held_back(self):
        call_command('send_new_year_wishes', skip='A001', sleep=0, stdout=None)
        self.assertNotIn('admin@apisindia.com', {m.to[0] for m in mail.outbox})
        self.assertEqual(len(mail.outbox), 3)

    def test_somebody_named_by_address_is_held_back(self):
        call_command('send_new_year_wishes', skip='sunita@yahoo.co.in', sleep=0, stdout=None)
        self.assertNotIn('sunita@yahoo.co.in', {m.to[0] for m in mail.outbox})

    def test_a_held_back_person_is_not_recorded_as_sent(self):
        call_command('send_new_year_wishes', skip='A001', sleep=0, stdout=None)
        self.assertFalse(BroadcastMailLog.objects
                         .filter(address='admin@apisindia.com').exists(),
                         'a person mailed by hand must not look like an automated send')

    def test_a_skip_file_holds_the_manual_list(self):
        with TemporaryDirectory() as d:
            f = Path(d) / 'manual.txt'
            f.write_text('A001\nsunita@yahoo.co.in\n', encoding='utf-8')
            call_command('send_new_year_wishes', skip_file=str(f), sleep=0, stdout=None)
        self.assertEqual({m.to[0] for m in mail.outbox},
                         {'praveen@apisindia.com', 'ramesh.kumar@gmail.com'})

    def test_a_missing_skip_file_stops_the_run_rather_than_mailing_everybody(self):
        from django.core.management.base import CommandError
        with self.assertRaises(CommandError):
            call_command('send_new_year_wishes', skip_file='nope.txt', sleep=0, stdout=None)
        self.assertEqual(mail.outbox, [])

    # ── the export somebody hand-sends from ─────────────────────────────────

    def test_export_writes_the_list_and_sends_nothing(self):
        with TemporaryDirectory() as d:
            out = Path(d) / 'recipients.csv'
            call_command('send_new_year_wishes', export=str(out), stdout=None)
            body = out.read_text(encoding='utf-8-sig')
        self.assertEqual(mail.outbox, [])
        self.assertEqual(BroadcastMailLog.objects.count(), 0)
        self.assertIn('salutation', body)
        # The salutation is worked out for the hand-sent mails too.
        self.assertIn('Praveen Sharma', body)
        self.assertIn('personal', body)

    # ── the joiners HRMS has not heard of yet ───────────────────────────────

    def _sheet(self, d, body, name='joiners.csv'):
        f = Path(d) / name
        f.write_text(body, encoding='utf-8')
        return f

    def test_joiners_from_a_sheet_are_mailed_beside_the_directory(self):
        with TemporaryDirectory() as d:
            f = self._sheet(d, 'S no,Code,Name,Personal E Mail\n'
                               '1,SL04681,SHAHRUKH SHAIKH,shahrukhshaikh@example.com\n'
                               '2,SL04682,RISHABH RAMESH JAGTAP,rishabhjagtap0@example.com\n')
            call_command('send_new_year_wishes', extra_file=str(f), sleep=0, stdout=None)
        to = {m.to[0] for m in mail.outbox}
        self.assertIn('shahrukhshaikh@example.com', to)
        self.assertIn('rishabhjagtap0@example.com', to)
        self.assertEqual(len(mail.outbox), 6)   # 4 directory + 2 joiners

    def test_a_joiner_gets_the_same_personally_addressed_letter(self):
        with TemporaryDirectory() as d:
            f = self._sheet(d, 'S no,Code,Name,Personal E Mail\n'
                               '1,SL04681,SHAHRUKH SHAIKH,shahrukhshaikh@example.com\n')
            call_command('send_new_year_wishes', extra_file=str(f), sleep=0, stdout=None)
        theirs = next(m for m in mail.outbox if m.to == ['shahrukhshaikh@example.com'])
        self.assertIn('Dear Shahrukh Shaikh', theirs.body)

    def test_a_joiner_the_directory_has_since_caught_up_with_is_not_mailed_twice(self):
        with TemporaryDirectory() as d:
            f = self._sheet(d, 'Code,Name,Personal E Mail\n'
                               'SL0002,RAMESH KUMAR,ramesh.kumar@gmail.com\n')
            call_command('send_new_year_wishes', extra_file=str(f), sleep=0, stdout=None)
        sent_to = [m.to[0] for m in mail.outbox]
        self.assertEqual(sent_to.count('ramesh.kumar@gmail.com'), 1)

    def test_a_joiner_with_no_address_is_reported_not_guessed_at(self):
        with TemporaryDirectory() as d:
            f = self._sheet(d, 'Code,Name,Personal E Mail\n'
                               'SL04681,SHAHRUKH SHAIKH,\n'
                               'SL04682,RISHABH JAGTAP,rishabhjagtap0@example.com\n')
            people, problems = broadcast.read_people_file(f)
        self.assertEqual([p.email for p in people], ['rishabhjagtap0@example.com'])
        self.assertEqual(len(problems), 1)
        self.assertIn('SHAHRUKH SHAIKH', problems[0])

    def test_the_same_address_twice_in_the_sheet_is_mailed_once(self):
        with TemporaryDirectory() as d:
            f = self._sheet(d, 'Code,Name,Personal E Mail\n'
                               'SL04681,A ONE,dup@example.com\n'
                               'SL04682,A TWO,dup@example.com\n')
            people, problems = broadcast.read_people_file(f)
        self.assertEqual(len(people), 1)
        self.assertIn('twice', problems[0])

    def test_the_header_is_found_under_a_title_row(self):
        with TemporaryDirectory() as f_dir:
            f = self._sheet(f_dir, 'New joiners December 2026,,,\n'
                                   ',,,\n'
                                   'S no,Code,Name,Personal E Mail\n'
                                   '1,SL04681,SHAHRUKH SHAIKH,shahrukhshaikh@example.com\n')
            people, problems = broadcast.read_people_file(f)
        self.assertEqual(len(people), 1)
        self.assertEqual(people[0].employee_code, 'SL04681')
        self.assertEqual(problems, [])

    def test_a_sheet_with_no_address_column_stops_the_run_before_anything_is_sent(self):
        from django.core.management.base import CommandError
        with TemporaryDirectory() as d:
            f = self._sheet(d, 'Code,Name,Phone\nSL04681,SHAHRUKH,9999999999\n')
            with self.assertRaises(CommandError):
                call_command('send_new_year_wishes', extra_file=str(f), sleep=0, stdout=None)
        self.assertEqual(mail.outbox, [])

    def test_a_joiner_is_recorded_in_the_log_like_anybody_else(self):
        with TemporaryDirectory() as d:
            f = self._sheet(d, 'Code,Name,Personal E Mail\n'
                               'SL04681,SHAHRUKH SHAIKH,shahrukhshaikh@example.com\n')
            call_command('send_new_year_wishes', extra_file=str(f), sleep=0, stdout=None)
            row = BroadcastMailLog.objects.get(address='shahrukhshaikh@example.com')
            self.assertTrue(row.ok)
            self.assertEqual(row.employee_code, 'SL04681')
            # And a second run does not mail them again.
            before = len(mail.outbox)
            call_command('send_new_year_wishes', extra_file=str(f), sleep=0, stdout=None)
        self.assertEqual(len(mail.outbox), before)

    def test_a_joiner_can_be_held_back_for_a_manual_mail_too(self):
        with TemporaryDirectory() as d:
            f = self._sheet(d, 'Code,Name,Personal E Mail\n'
                               'SL04681,SHAHRUKH SHAIKH,shahrukhshaikh@example.com\n')
            call_command('send_new_year_wishes', extra_file=str(f), skip='SL04681',
                         sleep=0, stdout=None)
        self.assertNotIn('shahrukhshaikh@example.com', {m.to[0] for m in mail.outbox})

    def test_export_respects_the_same_narrowing_the_send_would(self):
        with TemporaryDirectory() as d:
            out = Path(d) / 'manual.csv'
            call_command('send_new_year_wishes', domain='personal', export=str(out),
                         stdout=None)
            body = out.read_text(encoding='utf-8-sig')
        self.assertIn('ramesh.kumar@gmail.com', body)
        self.assertNotIn('praveen@apisindia.com', body)
