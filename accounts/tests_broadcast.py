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
