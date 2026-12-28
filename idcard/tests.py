"""My ID card: own card only, photo resized and kept off media/, the two
self-entered details validated."""
import io

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase

from accounts.models import PortalSession, PortalUser

from . import views
from .models import IdCardDetails


def png(w=900, h=600):
    from PIL import Image
    out = io.BytesIO()
    Image.new('RGB', (w, h), (200, 120, 40)).save(out, 'PNG')
    return out.getvalue()


class MyCardTests(TestCase):
    def setUp(self):
        self.me = PortalUser.objects.create(employee_code='SL0001', email='me@example.com', name='Card Holder',
                                            department='Sales (GT)', designation='ASE', office_mobile='9000000001')
        self.other = PortalUser.objects.create(employee_code='SL0002', email='other@example.com', name='Other')
        self.auth = {'HTTP_AUTHORIZATION': f'Bearer {PortalSession.start(self.me)}'}

    def test_signed_out_gets_nothing(self):
        self.assertEqual(self.client.get('/api/idcard/me/').status_code, 401)

    def test_the_card_is_the_callers_own(self):
        body = self.client.get('/api/idcard/me/', **self.auth).json()
        self.assertEqual(body['employeeCode'], 'SL0001')
        self.assertEqual(body['mobile'], '9000000001')
        self.assertEqual(body['mobileSource'], 'hrms')
        self.assertIsNone(body['photo'])

    def test_a_photo_is_resized_to_passport_size_and_kept_in_the_database(self):
        from PIL import Image
        r = self.client.post('/api/idcard/me/photo/', {'photo': SimpleUploadedFile('me.png', png(), 'image/png')},
                             **self.auth)
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()['photo'].startswith('data:image/jpeg;base64,'))
        stored = IdCardDetails.objects.get(user=self.me).photo
        self.assertEqual(Image.open(io.BytesIO(bytes(stored))).size, views.PHOTO_SIZE)
        self.assertFalse(IdCardDetails.objects.filter(user=self.other).exists())

    def test_a_file_that_is_not_a_photo_is_refused(self):
        r = self.client.post('/api/idcard/me/photo/',
                             {'photo': SimpleUploadedFile('x.png', b'not an image', 'image/png')}, **self.auth)
        self.assertEqual(r.status_code, 400)

    def test_removing_the_photo(self):
        self.client.post('/api/idcard/me/photo/', {'photo': SimpleUploadedFile('me.png', png(), 'image/png')},
                         **self.auth)
        r = self.client.delete('/api/idcard/me/photo/', **self.auth)
        self.assertIsNone(r.json()['photo'])

    def test_blood_group_and_numbers_are_checked(self):
        ok = self.client.patch('/api/idcard/me/', {'bloodGroup': 'AB-', 'emergencyMobile': '97740 82346'},
                               content_type='application/json', **self.auth)
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(ok.json()['bloodGroup'], 'AB-')
        self.assertEqual(ok.json()['emergencyMobile'], '9774082346')
        bad = self.client.patch('/api/idcard/me/', {'bloodGroup': 'Z+'}, content_type='application/json', **self.auth)
        self.assertEqual(bad.status_code, 400)
        bad = self.client.patch('/api/idcard/me/', {'emergencyMobile': '12'}, content_type='application/json',
                                **self.auth)
        self.assertEqual(bad.status_code, 400)

    def test_own_entry_wins_over_hrms_and_hrms_spellings_are_read(self):
        self.me.hrms_raw = {'BloodGroup': 'B Positive'}
        self.me.save()
        body = self.client.get('/api/idcard/me/', **self.auth).json()
        self.assertEqual((body['bloodGroup'], body['bloodGroupSource']), ('B+', 'hrms'))
        body = self.client.patch('/api/idcard/me/', {'bloodGroup': 'O-'}, content_type='application/json',
                                 **self.auth).json()
        self.assertEqual((body['bloodGroup'], body['bloodGroupSource']), ('O-', 'self'))
        self.assertEqual(views._blood('ab -ve'), 'AB-')
        self.assertEqual(views._blood('unknown'), '')


class IdentityCardsToolTests(TestCase):
    def setUp(self):
        from accounts.models import AppKey
        self.admin = PortalUser.objects.create(employee_code='HR0001', email='hr@example.com', name='HR',
                                               app_access=[AppKey.IDENTITY_CARDS.value])
        self.plain = PortalUser.objects.create(employee_code='EM0001', email='em@example.com', name='Employee')
        self.a = PortalUser.objects.create(employee_code='SL0101', email='a@example.com', name='Asha', department='Sales')
        self.b = PortalUser.objects.create(employee_code='SL0102', email='b@example.com', name='Bharat', department='IT')
        IdCardDetails.objects.create(user=self.a, photo=views.passport_jpeg(png()), blood_group='A+')
        IdCardDetails.objects.create(user=self.b, emergency_mobile='9000000002')
        self.auth = {'HTTP_AUTHORIZATION': f'Bearer {PortalSession.start(self.admin)}'}

    def get(self, qs=''):
        return self.client.get(f'/api/idcard/all/{qs}', **self.auth)

    def test_it_is_granted_not_open(self):
        plain = {'HTTP_AUTHORIZATION': f'Bearer {PortalSession.start(self.plain)}'}
        self.assertEqual(self.client.get('/api/idcard/all/', **plain).status_code, 403)
        self.assertEqual(self.client.get(f'/api/idcard/people/{self.a.pk}/', **plain).status_code, 403)

    def test_every_saved_card_is_listed_with_a_small_photo(self):
        body = self.get().json()
        self.assertEqual(body['counts'], {'cards': 2, 'withPhoto': 1, 'withoutPhoto': 1,
                                          'withBloodGroup': 1, 'withEmergency': 1})
        asha = next(r for r in body['rows'] if r['name'] == 'Asha')
        self.assertTrue(asha['thumb'].startswith('data:image/jpeg'))

    def test_filters(self):
        from datetime import timedelta
        from django.utils import timezone
        today = timezone.localdate()
        self.assertEqual(self.get(f'?from={today}&to={today}').json()['counts']['cards'], 2)
        self.assertEqual(self.get(f'?to={today - timedelta(days=1)}').json()['counts']['cards'], 0)
        self.assertEqual([r['name'] for r in self.get('?photo=yes').json()['rows']], ['Asha'])
        self.assertEqual([r['name'] for r in self.get('?q=it').json()['rows']], ['Bharat'])

    def test_one_persons_full_card(self):
        body = self.client.get(f'/api/idcard/people/{self.a.pk}/', **self.auth).json()
        self.assertEqual(body['employeeCode'], 'SL0101')
        self.assertTrue(body['photo'].startswith('data:image/jpeg'))

    def test_download_is_an_excel_of_the_same_filtered_cards(self):
        import io
        import openpyxl
        from django.utils import timezone
        today = timezone.localdate()
        plain = {'HTTP_AUTHORIZATION': f'Bearer {PortalSession.start(self.plain)}'}
        self.assertEqual(self.client.get('/api/idcard/all/download/', **plain).status_code, 403)

        r = self.client.get(f'/api/idcard/all/download/?from={today}&to={today}', **self.auth)
        self.assertEqual(r.status_code, 200)
        self.assertIn(f'Identity-Cards_{today:%d-%m-%Y}_to_{today:%d-%m-%Y}.xlsx', r['Content-Disposition'])
        ws = openpyxl.load_workbook(io.BytesIO(r.content)).active
        names = [ws.cell(row=i, column=2).value for i in range(5, ws.max_row + 1)]
        self.assertEqual(sorted(names), ['Asha', 'Bharat'])
        self.assertEqual(len(ws._images), 1)        # Asha's photo, Bharat has none

        r = self.client.get('/api/idcard/all/download/?photo=no', **self.auth)
        ws = openpyxl.load_workbook(io.BytesIO(r.content)).active
        self.assertEqual(ws.cell(row=5, column=2).value, 'Bharat')
        self.assertEqual(ws.max_row, 5)
