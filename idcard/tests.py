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
