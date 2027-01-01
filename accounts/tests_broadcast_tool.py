"""Company Mailer, the screen: the grant, the uploads, and the schedule.

The thing worth testing hardest here is not that the buttons work. It is
that the only two irreversible actions this portal has -- mailing the whole
company, and scheduling that to happen while nobody is watching -- are shut
to anybody without the grant, and that a proof-read send cannot be turned
into a real one.
"""
import shutil
import tempfile
from pathlib import Path

from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.utils import timezone

from accounts import broadcast, broadcast_run
from accounts.models import (AppKey, BroadcastCampaign, BroadcastMailLog,
                             PortalSession, PortalUser)

FILES = tempfile.mkdtemp()


def a_user(address, name, code='HO0001', apps=None, superadmin=False):
    return PortalUser.objects.create(
        employee_code=code, email=address, name=name,
        app_access=list(apps or []), is_superadmin=superadmin)


def a_video(name='clip.mp4', size=1024):
    return SimpleUploadedFile(name, b'0' * size, content_type='video/mp4')


@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
                   EMAIL_DEV_ONLY=True, BROADCAST_SEND_INLINE=True,
                   BROADCAST_FILES_DIR=FILES)
class CompanyMailerTests(TestCase):

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(FILES, ignore_errors=True)
        super().tearDownClass()

    def setUp(self):
        mail.outbox = []
        BroadcastCampaign.objects.all().delete()
        self.granted = a_user('owner@apisindia.com', 'OWNER PERSON', 'HO0001',
                              apps=[AppKey.COMPANY_MAILER])
        self.plain = a_user('plain@apisindia.com', 'PLAIN PERSON', 'HO0002')
        self.other = a_user('third@gmail.com', 'THIRD PERSON', 'SL0003')
        self.gtok = PortalSession.start(self.granted)
        self.ptok = PortalSession.start(self.plain)

    def auth(self, token):
        return {'HTTP_AUTHORIZATION': f'Bearer {token}'}

    # ── the grant ───────────────────────────────────────────────────────────

    def test_without_the_grant_the_tool_says_nothing_at_all(self):
        r = self.client.get('/api/broadcast/', **self.auth(self.ptok))
        self.assertEqual(r.status_code, 403)

    def test_without_the_grant_nobody_can_start_a_send(self):
        r = self.client.post('/api/broadcast/send/', {'confirm': 'SEND'},
                             content_type='application/json', **self.auth(self.ptok))
        self.assertEqual(r.status_code, 403)
        self.assertEqual(mail.outbox, [])

    def test_without_the_grant_nobody_can_schedule_one_either(self):
        when = (timezone.now() + timezone.timedelta(hours=1)).isoformat()
        r = self.client.post('/api/broadcast/schedule/', {'at': when},
                             content_type='application/json', **self.auth(self.ptok))
        self.assertEqual(r.status_code, 403)

    def test_signed_out_is_refused_before_anything_else(self):
        self.assertIn(self.client.get('/api/broadcast/').status_code, (401, 403))

    # ── what the screen reads ───────────────────────────────────────────────

    def test_the_screen_counts_the_people_the_send_would_reach(self):
        r = self.client.get('/api/broadcast/', **self.auth(self.gtok))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()['counts']['toMail'], 3)
        self.assertEqual(r.json()['counts']['official'], 2)
        self.assertEqual(r.json()['counts']['personal'], 1)

    def test_the_screen_shows_the_letter_as_the_reader_will_get_it(self):
        html = self.client.get('/api/broadcast/', **self.auth(self.gtok)).json()['preview']
        self.assertIn('Dear Owner Person', html)
        self.assertIn('2027', html)

    def test_the_screen_warns_when_there_is_no_video_at_all(self):
        problems = self.client.get('/api/broadcast/', **self.auth(self.gtok)).json()['problems']
        self.assertTrue(any('no video' in p for p in problems))

    # ── uploads ─────────────────────────────────────────────────────────────

    def test_a_video_is_uploaded_and_then_named_in_the_letter(self):
        r = self.client.post('/api/broadcast/video/file/', {'file': a_video()},
                             **self.auth(self.gtok))
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.assertIsNotNone(r.json()['video'])
        self.assertIn('attached to this mail', r.json()['preview'])

    def test_something_that_is_not_a_video_is_refused(self):
        bad = SimpleUploadedFile('clip.html', b'<script>', content_type='text/html')
        r = self.client.post('/api/broadcast/video/file/', {'file': bad},
                             **self.auth(self.gtok))
        self.assertEqual(r.status_code, 400)

    def test_a_video_too_big_to_deliver_blocks_the_send_with_a_reason(self):
        campaign = BroadcastCampaign.objects.create(key=broadcast.CAMPAIGN)
        campaign.video.save('big.mp4', SimpleUploadedFile(
            'big.mp4', b'0' * (broadcast.MAX_ATTACHMENT_BYTES + 1)), save=True)
        problems = broadcast_run.preflight(campaign)
        self.assertTrue(any('25 MB' in p for p in problems), problems)
        campaign.video.delete(save=True)

    def test_a_joiners_sheet_adds_people_the_directory_has_not_got(self):
        sheet = SimpleUploadedFile(
            'joiners.csv',
            b'Code,Name,Personal E Mail\nSL04681,SHAHRUKH SHAIKH,s.shaikh@example.com\n',
            content_type='text/csv')
        r = self.client.post('/api/broadcast/joiners/file/', {'file': sheet},
                             **self.auth(self.gtok))
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.assertEqual(r.json()['counts']['toMail'], 4)

    # ── the test send ───────────────────────────────────────────────────────

    def test_a_test_send_goes_to_the_caller_and_nobody_else(self):
        r = self.client.post('/api/broadcast/test/', **self.auth(self.gtok))
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.assertEqual([m.to for m in mail.outbox], [['owner@apisindia.com']])

    def test_a_test_send_cannot_be_aimed_at_somebody_else(self):
        self.client.post('/api/broadcast/test/', {'email': 'third@gmail.com'},
                         content_type='application/json', **self.auth(self.gtok))
        self.assertEqual([m.to for m in mail.outbox], [['owner@apisindia.com']],
                         'the address must come from the session, never the body')

    def test_a_test_send_does_not_use_up_the_real_one(self):
        self.client.post('/api/broadcast/test/', **self.auth(self.gtok))
        self.assertEqual(BroadcastMailLog.objects.count(), 0)
        pending, _held, _p = broadcast_run.people_for(BroadcastCampaign.objects.get())
        self.assertIn('owner@apisindia.com', [p.email for p in pending])

    # ── sending ─────────────────────────────────────────────────────────────

    def test_sending_needs_the_word_typed_out(self):
        r = self.client.post('/api/broadcast/send/', {'confirm': 'yes'},
                             content_type='application/json', **self.auth(self.gtok))
        self.assertEqual(r.status_code, 400)
        self.assertEqual(mail.outbox, [])

    def test_a_send_reaches_everybody_once_and_is_recorded(self):
        r = self.client.post('/api/broadcast/send/', {'confirm': 'SEND'},
                             content_type='application/json', **self.auth(self.gtok))
        self.assertEqual(r.status_code, 200, r.content[:300])
        campaign = BroadcastCampaign.objects.get()
        self._settle(campaign)
        self.assertEqual(len(mail.outbox), 3)
        self.assertEqual(BroadcastMailLog.objects.filter(ok=True).count(), 3)

    def test_a_second_send_mails_nobody_twice(self):
        self.client.post('/api/broadcast/send/', {'confirm': 'SEND'},
                         content_type='application/json', **self.auth(self.gtok))
        self._settle(BroadcastCampaign.objects.get())
        first = len(mail.outbox)
        r = self.client.post('/api/broadcast/send/', {'confirm': 'SEND'},
                             content_type='application/json', **self.auth(self.gtok))
        # Nobody left, so it refuses rather than quietly sending a second copy.
        self.assertEqual(r.status_code, 400)
        self.assertEqual(len(mail.outbox), first)

    # ── the schedule ────────────────────────────────────────────────────────

    def test_a_moment_in_the_past_is_refused(self):
        past = (timezone.now() - timezone.timedelta(minutes=5)).isoformat()
        r = self.client.post('/api/broadcast/schedule/', {'at': past},
                             content_type='application/json', **self.auth(self.gtok))
        self.assertEqual(r.status_code, 400)

    def test_scheduling_sends_nothing_yet(self):
        when = (timezone.now() + timezone.timedelta(hours=2)).isoformat()
        r = self.client.post('/api/broadcast/schedule/', {'at': when},
                             content_type='application/json', **self.auth(self.gtok))
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.assertEqual(r.json()['status'], 'scheduled')
        self.assertEqual(mail.outbox, [])

    def test_the_runner_leaves_a_campaign_whose_moment_has_not_come(self):
        BroadcastCampaign.objects.create(
            key=broadcast.CAMPAIGN, status=BroadcastCampaign.Status.SCHEDULED,
            scheduled_for=timezone.now() + timezone.timedelta(hours=2))
        self.assertEqual(list(broadcast_run.due()), [])

    def test_the_runner_picks_up_a_campaign_whose_moment_has_come(self):
        campaign = BroadcastCampaign.objects.create(
            key=broadcast.CAMPAIGN, status=BroadcastCampaign.Status.SCHEDULED,
            scheduled_for=timezone.now() - timezone.timedelta(minutes=1))
        self.assertEqual([c.pk for c in broadcast_run.due()], [campaign.pk])
        broadcast_run.start(campaign)
        self._settle(campaign)
        self.assertEqual(len(mail.outbox), 3)

    def test_a_campaign_leaves_the_queue_the_moment_it_starts(self):
        campaign = BroadcastCampaign.objects.create(
            key=broadcast.CAMPAIGN, status=BroadcastCampaign.Status.SCHEDULED,
            scheduled_for=timezone.now() - timezone.timedelta(minutes=1))
        broadcast_run.start(campaign)
        self.assertEqual(list(broadcast_run.due()), [],
                         'a second runner must not start the same send again')
        self._settle(campaign)

    def test_a_run_that_is_already_going_refuses_a_second_start(self):
        campaign = BroadcastCampaign.objects.create(
            key=broadcast.CAMPAIGN, status=BroadcastCampaign.Status.SENDING)
        started, why = broadcast_run.start(campaign)
        self.assertFalse(started)
        self.assertIn('already', why)

    # ── helper ──────────────────────────────────────────────────────────────

    def _settle(self, campaign):
        """The send ran inline (see broadcast_run.start), so this only
        re-reads the row - it is kept so the tests read as they would if the
        thread were real."""
        campaign.refresh_from_db()
        self.assertFalse(campaign.is_running, 'the send never finished')
