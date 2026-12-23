"""FSSAI licence reminders: sheet reading, who is due, the mail, the gate."""
import io
from datetime import date, datetime, timedelta
from unittest import mock

import openpyxl
from django.core import mail
from django.core.management import call_command
from django.core.management.base import CommandError
from django.conf import settings
from django.test import Client, TestCase, override_settings

from accounts.models import AppKey, PortalSession, PortalUser
from pms import fssai
from pms.models import FssaiCustomer, FssaiMailLog, FssaiReminderConfig

HEADERS = ['No.', 'Name', 'City', 'Customer Posting Group', 'Customer Price Group',
           'FSSAI License Start Date', 'FSSAI License End Date']
TODAY = date(2026, 12, 14)


def xlsx(rows, headers=HEADERS):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(headers)
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    buf.name = 'customers.xlsx'
    return buf


def client_for(code, grant=True, email=None):
    u = PortalUser.objects.create(
        employee_code=code, name=f'User {code}', email=email or f'{code.lower()}@apisindia.com',
        app_access=[AppKey.OFFER_LETTERS.value] if grant else [])
    c = Client()
    c.defaults['HTTP_AUTHORIZATION'] = f'Bearer {PortalSession.start(u)}'
    return c, u


SHEET = [
    ['C000052', 'Goyal Enterprises', 'Delhi', 'B2C', 'GT DISTR', '18-07-26', '17-07-27'],
    ['C000201', 'P M G Enterprises', 'Haldwani', 'B2C', 'GT SS', '07-08-25', '04-09-26'],
    ['C000300', 'Due Tomorrow Traders', 'Agra', 'B2C', 'GT SS', '01-01-26', '15-12-26'],
    ['C000301', 'Due Today Traders', 'Agra', 'B2C', 'GT SS', '01-01-26', '14-12-26'],
    ['C000302', 'Three Days Out', 'Agra', 'B2C', 'GT SS', '01-01-26', '17-12-26'],
    ['C000303', 'Excel Date Ltd', 'Agra', 'B2C', 'GT SS', None, datetime(2026, 12, 16)],
    ['C000304', 'Bad Date Co', 'Agra', 'B2C', 'GT SS', None, 'soon'],
    ['C000305', 'No Licence Ltd', 'Agra', 'B2C', 'GT SS', None, None],
]


@mock.patch('django.utils.timezone.localdate', return_value=TODAY)
@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
                   EMAIL_DEV_ONLY=True)
class FssaiReminders(TestCase):

    def upload(self, c, rows=SHEET):
        return c.post('/api/pms/fssai/upload/', {'file': xlsx(rows)})

    def test_dates_are_day_first(self, _):
        self.assertEqual(fssai.parse_date('04-09-26'), date(2026, 9, 4))
        self.assertEqual(fssai.parse_date('04/09/2026'), date(2026, 9, 4))
        self.assertEqual(fssai.parse_date(datetime(2026, 9, 4, 0, 0)), date(2026, 9, 4))
        self.assertIsNone(fssai.parse_date('31-02-26'))
        self.assertIsNone(fssai.parse_date('soon'))

    def test_upload_sorts_expired_and_expiring(self, _):
        c, _u = client_for('FS1')
        r = self.upload(c)
        self.assertEqual(r.status_code, 200, r.content)
        d = r.json()
        self.assertEqual(d['uploaded']['rows'], 6)
        self.assertEqual(d['uploaded']['skipped'], 1)          # "soon" reported, not guessed
        self.assertEqual(d['uploaded']['blank'], 1)            # no licence on record
        self.assertEqual([x['code'] for x in d['expired']], ['C000201'])
        # today, +1, +2 are in; +3 is not
        self.assertEqual([x['code'] for x in d['expiring']], ['C000301', 'C000300', 'C000303'])
        self.assertIn('EXPIRING IN 2 DAYS', d['preview']['text'])
        self.assertIn('<table', d['preview']['html'])
        self.assertIn('C000201 | P M G Enterprises | 04-09-2026', d['preview']['text'])

    def test_a_new_upload_replaces_the_list(self, _):
        c, _u = client_for('FS2')
        self.upload(c)
        self.upload(c, SHEET[:1])
        self.assertEqual(FssaiCustomer.objects.count(), 1)

    def test_needs_the_letters_grant(self, _):
        c, _u = client_for('FS3', grant=False)
        self.assertEqual(c.get('/api/pms/fssai/').status_code, 403)
        self.assertEqual(self.upload(c).status_code, 403)
        self.assertEqual(Client().get('/api/pms/fssai/').status_code, 401)

    def test_test_send_goes_only_to_the_caller(self, _):
        c, u = client_for('FS4')
        self.upload(c)
        c.post('/api/pms/fssai/settings/', {'recipients': [
            {'name': 'Ravi', 'email': 'ravi@example.com'}], 'signedBy': 'Anshul'},
            content_type='application/json')
        r = c.post('/api/pms/fssai/send/', {'mode': 'test'}, content_type='application/json')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual([m.to for m in mail.outbox], [[u.email]])

    def test_send_now_mails_each_person_separately(self, _):
        c, _u = client_for('FS5')
        self.upload(c)
        r = c.post('/api/pms/fssai/settings/', {'recipients': [
            {'name': 'Ravi', 'email': 'ravi@example.com'},
            {'name': 'Neha', 'email': 'neha@example.com'}], 'signedBy': 'Anshul'},
            content_type='application/json')
        self.assertEqual(r.status_code, 200, r.content)
        r = c.post('/api/pms/fssai/send/', {'mode': 'now'}, content_type='application/json')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(sorted(m.to[0] for m in mail.outbox), ['neha@example.com', 'ravi@example.com'])
        body = next(m.body for m in mail.outbox if m.to == ['neha@example.com'])
        self.assertTrue(body.startswith('Dear Neha,'))
        self.assertIn('as on 14-12-2026', body)
        self.assertTrue(body.endswith('Regards,\nAutomation Team\nAPIS India Limited'))
        self.assertNotIn('Kindly collect', body)
        self.assertEqual(len(mail.outbox[0].alternatives), 1)   # html version too

    def test_bad_recipient_is_refused(self, _):
        c, _u = client_for('FS6')
        r = c.post('/api/pms/fssai/settings/', {'recipients': [{'name': 'X', 'email': 'nope'}]},
                   content_type='application/json')
        self.assertEqual(r.status_code, 400)
        r = c.post('/api/pms/fssai/settings/', {'recipients': [
            {'name': str(i), 'email': f'p{i}@example.com'} for i in range(6)]},
            content_type='application/json')
        self.assertEqual(r.status_code, 400)

    def test_daily_job_sends_once_a_day_and_only_when_on(self, _):
        c, _u = client_for('FS7')
        self.upload(c)
        cfg = FssaiReminderConfig.get()
        cfg.recipients = [{'name': 'Ravi', 'email': 'ravi@example.com'}]
        cfg.save()
        call_command('send_fssai_reminders', stdout=io.StringIO())
        self.assertEqual(len(mail.outbox), 0)                 # switched off
        cfg.auto_enabled = True
        cfg.save()
        call_command('send_fssai_reminders', stdout=io.StringIO())
        call_command('send_fssai_reminders', stdout=io.StringIO())
        self.assertEqual(len(mail.outbox), 1)                 # not twice
        self.assertEqual(FssaiMailLog.objects.filter(kind='auto', ok=True).count(), 1)

    def test_daily_job_is_silent_when_nobody_is_due(self, _):
        c, _u = client_for('FS8')
        self.upload(c, SHEET[:1])                              # ends 2027
        cfg = FssaiReminderConfig.get()
        cfg.recipients = [{'name': 'Ravi', 'email': 'ravi@example.com'}]
        cfg.auto_enabled = True
        cfg.save()
        call_command('send_fssai_reminders', stdout=io.StringIO())
        self.assertEqual(len(mail.outbox), 0)

    def test_history_summary_for_the_hub(self, _):
        c, _u = client_for('FS9')
        self.upload(c)
        c.post('/api/pms/fssai/send/', {'mode': 'test'}, content_type='application/json')
        d = c.get('/api/pms/fssai/history/?limit=1').json()
        self.assertEqual(d['summary'], {'total': 1, 'sent': 1})

    def test_cc_gets_one_copy_and_never_the_test(self, _):
        c, u = client_for('FS10')
        self.upload(c)
        r = c.post('/api/pms/fssai/settings/', {
            'recipients': [{'name': 'Ravi', 'email': 'ravi@example.com'},
                           {'name': 'Neha', 'email': 'neha@example.com'}],
            'cc': ['Boss@Example.com', 'ravi@example.com', ''],
        }, content_type='application/json')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()['config']['cc'], ['boss@example.com'])   # recipient dropped

        c.post('/api/pms/fssai/send/', {'mode': 'test'}, content_type='application/json')
        self.assertEqual([m.cc for m in mail.outbox], [[]])                 # test: no CC
        mail.outbox.clear()

        c.post('/api/pms/fssai/send/', {'mode': 'now'}, content_type='application/json')
        self.assertEqual(sum(m.cc.count('boss@example.com') for m in mail.outbox), 1)
        self.assertEqual(FssaiMailLog.objects.filter(kind='manual').get().cc, ['boss@example.com'])

        r = c.post('/api/pms/fssai/settings/', {'recipients': [], 'cc': ['nope']},
                   content_type='application/json')
        self.assertEqual(r.status_code, 400)

LOCMEM = 'django.core.mail.backends.locmem.EmailBackend'


class WhichAccountTheReminderGoesOutFrom(TestCase):
    """It leaves the company on a schedule with nobody watching, so the
    sender is choosable — but a server that has not been given the pair
    must keep sending exactly as it did, from the letters account."""

    def test_its_own_account_is_used_where_one_is_set(self):
        with self.settings(FSSAI_EMAIL_HOST_USER='apisfunclub@apisindia.com',
                           EMAIL_DEV_ONLY=False, EMAIL_BACKEND=LOCMEM):
            self.assertEqual(settings.FSSAI_EMAIL_HOST_USER, 'apisfunclub@apisindia.com')

    def test_unset_it_falls_back_to_the_letters_account(self):
        """Read off the module, not re-derived: an import-time default that
        stops matching is exactly the silence this guards against."""
        import config.settings as conf
        self.assertEqual(conf.FSSAI_EMAIL_HOST_USER or conf.OFFER_LETTER_EMAIL_HOST_USER,
                         conf.OFFER_LETTER_EMAIL_HOST_USER)


class ErpImportRefusesAPartialDownload(TestCase):
    """A half-finished ERP export must not quietly replace the whole customer
    list: it would still be dated today and marked 'ERP auto-download', and the
    only visible sign would be a much shorter mail."""

    def setUp(self):
        from pms.management.commands.download_erp_customers import Command
        self.cmd = Command()
        self.cmd.stdout = io.StringIO()

    def _write(self, rows):
        import tempfile
        from pathlib import Path
        buf = xlsx(rows)
        path = Path(tempfile.mkdtemp()) / 'customers_20261223_090000.xlsx'
        path.write_bytes(buf.getvalue())
        return path

    def test_a_much_smaller_download_is_refused_and_the_list_is_kept(self):
        FssaiCustomer.objects.create(code='C000052', name='Goyal Enterprises',
                                     end_date=date(2027, 7, 17))
        cfg = FssaiReminderConfig.get()
        cfg.row_count = 600
        cfg.file_name = 'yesterday.xlsx'
        cfg.save()

        with self.assertRaises(CommandError) as caught:
            self.cmd._import(self._write(SHEET[:2]))

        self.assertIn('part of the export', str(caught.exception))
        cfg.refresh_from_db()
        self.assertEqual(cfg.row_count, 600)
        self.assertEqual(cfg.file_name, 'yesterday.xlsx')
        self.assertEqual(FssaiCustomer.objects.count(), 1)

    def test_allow_shrink_imports_it_anyway(self):
        cfg = FssaiReminderConfig.get()
        cfg.row_count = 600
        cfg.save()

        self.cmd._import(self._write(SHEET[:2]), allow_shrink=True)

        cfg.refresh_from_db()
        self.assertEqual(cfg.row_count, 2)
        self.assertEqual(cfg.uploaded_by, 'ERP auto-download')

    def test_the_first_ever_download_has_nothing_to_compare_against(self):
        self.assertEqual(FssaiReminderConfig.get().row_count, 0)

        self.cmd._import(self._write(SHEET[:2]))

        self.assertEqual(FssaiReminderConfig.get().row_count, 2)

    def test_a_normal_sized_download_still_replaces_the_list(self):
        cfg = FssaiReminderConfig.get()
        cfg.row_count = 8
        cfg.save()

        self.cmd._import(self._write(SHEET))

        self.assertEqual(FssaiReminderConfig.get().row_count, 6)
