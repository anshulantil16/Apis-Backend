"""PO receipt reminders: sheet reading, overdue / due-soon windows, the mail, the gate."""
import io
from datetime import date, datetime
from unittest import mock

import openpyxl
from django.core import mail
from django.core.management import call_command
from django.test import Client, TestCase, override_settings

from accounts.models import AppKey, PortalSession, PortalUser
from pms import po_reminder as po
from pms.models import PoMailLog, PoReceiptLine, PoReminderConfig

HEADERS = ['Document No.', 'Purchase Status', 'Order Date', 'Buy-from Vendor No.', 'Vendor Name',
           'Freight Liability', 'No.', 'Remarks', 'Indent No.', 'Indent Line No.', 'Brand',
           'Product Group Code', 'Description', 'Item Category Code', 'Unit of Measure Code',
           'Order Type', 'Pack Size', 'Packing Type', 'Quantity with Tolerance',
           'Quantity without Tolerance', 'Quantity Received', 'Outstanding Quantity',
           'Direct Unit Cost Excl. VAT', 'Expected Receipt Date', 'Item Over-Receipt Code',
           'GST Group Code']
TODAY = date(2026, 12, 18)


def line(vendor, item, desc, expected, status='Released', order='01-11-26'):
    r = [''] * len(HEADERS)
    r[0], r[1], r[2], r[4], r[6], r[12], r[23] = 'PO-1', status, order, vendor, item, desc, expected
    r[3] = 'V0001'   # "Buy-from Vendor No." must not be read as "No."
    return r


def xlsx(rows, headers=HEADERS):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(headers)
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    buf.name = 'po.xlsx'
    return buf


def client_for(code, grant=True):
    u = PortalUser.objects.create(
        employee_code=code, name=f'User {code}', email=f'{code.lower()}@apisindia.com',
        app_access=[AppKey.OFFER_LETTERS.value] if grant else [])
    c = Client()
    c.defaults['HTTP_AUTHORIZATION'] = f'Bearer {PortalSession.start(u)}'
    return c, u


SHEET = [
    line('Overdue Ten', 'RM-001', 'Honey drum', '08-12-26'),            # 10 days overdue
    line('Overdue Max', 'RM-002', 'Sugar', '18-11-26'),                 # 30 days: kept
    line('Too Old', 'RM-003', 'Jar', '17-11-26'),                       # 31 days: left out
    line('Due Today', 'RM-004', 'Cap', '18-12-26'),
    line('Due Seven', 'RM-005', 'Label', datetime(2026, 12, 25)),       # today + 7: kept
    line('Due Eight', 'RM-006', 'Carton', '26-12-26'),                  # today + 8: left out
    line('Bad Date', 'RM-007', 'Box', 'soon'),
    line('No Date', 'RM-008', 'Tape', None),
]


@mock.patch('django.utils.timezone.localdate', return_value=TODAY)
@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
                   EMAIL_DEV_ONLY=True)
class PoReminders(TestCase):

    def upload(self, c, rows=SHEET):
        return c.post('/api/pms/po/upload/', {'file': xlsx(rows)})

    def test_windows_seven_days_ahead_and_at_most_30_overdue(self, _):
        c, _u = client_for('HO0001')
        r = self.upload(c)
        self.assertEqual(r.status_code, 200, r.content)
        d = r.json()
        self.assertEqual(d['uploaded']['rows'], 6)
        self.assertEqual((d['uploaded']['skipped'], d['uploaded']['blank']), (1, 1))
        self.assertEqual([x['vendor'] for x in d['overdue']], ['Overdue Max', 'Overdue Ten'])
        self.assertEqual([x['daysOverdue'] for x in d['overdue']], [30, 10])
        self.assertEqual([x['vendor'] for x in d['dueSoon']], ['Due Today', 'Due Seven'])
        self.assertEqual(d['dueSoon'][1]['dueSoon'], '25-12-2026')
        self.assertIsNone(d['dueSoon'][0]['daysOverdue'])

    def test_reads_the_named_columns_only(self, _):
        c, _u = client_for('HO0001')
        self.upload(c)
        row = PoReceiptLine.objects.get(vendor_name='Overdue Ten')
        self.assertEqual((row.item_no, row.description, row.status, row.order_date),
                         ('RM-001', 'Honey drum', 'Released', date(2026, 11, 1)))

    def test_mail_has_the_eight_columns_and_leaves_out_the_rest(self, _):
        c, _u = client_for('HO0001')
        self.upload(c)
        overdue, due_soon = po.due(TODAY)
        subject, text, html = po.build_mail('Roshan', TODAY, overdue, due_soon)
        self.assertIn('2 overdue, 2 due in next 7 days', subject)
        for h in po.OVERDUE_COLUMNS + po.DUE_COLUMNS:
            self.assertIn(h, html)
        # Two tables, DUE IN NEXT 7 DAYS on top, OVERDUE under it.
        self.assertEqual(html.count('<table'), 2)
        self.assertLess(html.index('DUE IN NEXT 7 DAYS'), html.index('OVERDUE'))
        self.assertLess(html.index('Due Seven'), html.index('OVERDUE'))
        self.assertGreater(html.index('Overdue Ten'), html.index('OVERDUE'))
        self.assertLess(text.index('DUE IN NEXT 7 DAYS'), text.index('OVERDUE'))
        self.assertIn('Dear Roshan,', text)
        self.assertNotIn('Too Old', html)
        self.assertNotIn('Due Eight', html)
        self.assertIn('Automation Team', text)

    def test_every_line_is_in_the_body_and_nothing_is_attached(self, _):
        c, _u = client_for('HO0001')
        many = [line(f'Vendor {i:02}', f'RM-{i}', 'Thing', '10-12-26') for i in range(25)]
        self.upload(c, SHEET + many)
        c.post('/api/pms/po/settings/', {'recipients': [{'name': 'R', 'email': 'r@apisindia.com'}]},
               content_type='application/json')
        self.assertEqual(c.post('/api/pms/po/send/', {'mode': 'now'},
                                content_type='application/json').status_code, 200)
        m = mail.outbox[0]
        html = m.alternatives[0][0]
        self.assertIn('27 overdue', m.subject)
        self.assertEqual(m.attachments, [])
        for i in range(25):
            self.assertIn(f'Vendor {i:02}', html)

    def test_download_is_the_same_workbook_and_gated(self, _):
        c, _u = client_for('HO0001')
        self.upload(c)
        r = c.get('/api/pms/po/download/')
        self.assertEqual(r.status_code, 200)
        self.assertIn('PO_Receipts_18-12-2026.xlsx', r['Content-Disposition'])
        wb = openpyxl.load_workbook(io.BytesIO(r.content))
        self.assertEqual(wb.sheetnames, ['Due in next 7 days', 'Overdue'])
        c2, _u2 = client_for('HO0009', grant=False)
        self.assertEqual(c2.get('/api/pms/po/download/').status_code, 403)

    def test_needs_the_letters_grant(self, _):
        c, _u = client_for('HO0002', grant=False)
        self.assertEqual(c.get('/api/pms/po/').status_code, 403)
        self.assertEqual(self.upload(c).status_code, 403)

    def test_cc_once_and_never_on_a_test(self, _):
        c, _u = client_for('HO0001')
        self.upload(c)
        r = c.post('/api/pms/po/settings/', {
            'recipients': [{'name': 'Roshan', 'email': 'roshan@apisindia.com'},
                           {'name': 'Madan', 'email': 'madan@apisindia.com'}],
            'cc': ['anshul@apisindia.com', 'roshan@apisindia.com'], 'autoEnabled': True,
        }, content_type='application/json')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()['config']['cc'], ['anshul@apisindia.com'])

        self.assertEqual(c.post('/api/pms/po/send/', {'mode': 'now'},
                                content_type='application/json').status_code, 200)
        self.assertEqual(len(mail.outbox), 2)
        self.assertEqual([m.cc for m in mail.outbox], [['anshul@apisindia.com'], []])

        mail.outbox.clear()
        self.assertEqual(c.post('/api/pms/po/send/', {'mode': 'test'},
                                content_type='application/json').status_code, 200)
        self.assertEqual([(m.to, m.cc) for m in mail.outbox], [(['ho0001@apisindia.com'], [])])

    def test_daily_job_once_a_day_and_only_when_on(self, _):
        c, _u = client_for('HO0001')
        self.upload(c)
        call_command('send_po_reminders')
        self.assertEqual(len(mail.outbox), 0)     # switched off
        cfg = PoReminderConfig.get()
        cfg.recipients, cfg.auto_enabled = [{'name': 'R', 'email': 'r@apisindia.com'}], True
        cfg.save()
        call_command('send_po_reminders')
        call_command('send_po_reminders')         # second run the same day
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(PoMailLog.objects.filter(kind='auto', ok=True).count(), 1)

    def test_daily_job_silent_when_nothing_is_due(self, _):
        c, _u = client_for('HO0001')
        self.upload(c, [line('Far', 'X', 'Y', '01-03-27'), line('Ancient', 'X', 'Y', '01-01-25')])
        cfg = PoReminderConfig.get()
        cfg.recipients, cfg.auto_enabled = [{'name': 'R', 'email': 'r@apisindia.com'}], True
        cfg.save()
        call_command('send_po_reminders')
        self.assertEqual(len(mail.outbox), 0)

    def test_upload_replaces_the_list(self, _):
        c, _u = client_for('HO0001')
        self.upload(c)
        self.upload(c, [line('Only One', 'Z', 'Z', '20-12-26')])
        self.assertEqual(list(PoReceiptLine.objects.values_list('vendor_name', flat=True)),
                         ['Only One'])

    def test_rows_hidden_by_an_excel_filter_are_left_out(self, _):
        # A filter hides rows, it does not delete them: the upload must match what the
        # person saw in Excel, not every row the file holds.
        c, _u = client_for('HO0001')
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.append(HEADERS)
        ws.append(line('Kept', 'K1', 'Seen', '20-12-26'))
        ws.append(line('Filtered Away', 'F1', 'Hidden', '20-12-26'))
        ws.append(line('Also Kept', 'K2', 'Seen', '19-12-26'))
        ws.row_dimensions[3].hidden = True
        buf = io.BytesIO()
        wb.save(buf)
        buf.seek(0)
        buf.name = 'po.xlsx'
        r = c.post('/api/pms/po/upload/', {'file': buf})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()['uploaded']['hidden'], 1)
        self.assertEqual(sorted(PoReceiptLine.objects.values_list('vendor_name', flat=True)),
                         ['Also Kept', 'Kept'])

    def test_missing_headers_are_refused(self, _):
        c, _u = client_for('HO0001')
        r = c.post('/api/pms/po/upload/', {'file': xlsx([['a', 'b']], headers=['Vendor', 'Date'])})
        self.assertEqual(r.status_code, 400)
        self.assertIn('Expected Receipt Date', r.json()['error'])
