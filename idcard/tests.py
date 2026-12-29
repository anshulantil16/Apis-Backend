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
        # Asha and Chetan: complete. Chetan's blood group comes from HRMS and
        # his mobile is the HRMS work number - as printed on the card.
        # Bharat: no photo. Divya: everything but the emergency number.
        self.c = PortalUser.objects.create(employee_code='SL0103', email='c@example.com', name='Chetan',
                                           department='Sales', office_mobile='9111111111',
                                           hrms_raw={'BloodGroup': 'O Positive'})
        self.d = PortalUser.objects.create(employee_code='SL0104', email='d@example.com', name='Divya', department='IT')
        IdCardDetails.objects.create(user=self.a, photo=views.passport_jpeg(png()), blood_group='A+',
                                     emergency_mobile='9000000001', mobile='9000000011')
        IdCardDetails.objects.create(user=self.b, blood_group='B+', emergency_mobile='9000000002', mobile='9000000012')
        IdCardDetails.objects.create(user=self.c, photo=views.passport_jpeg(png()), emergency_mobile='9000000003')
        IdCardDetails.objects.create(user=self.d, photo=views.passport_jpeg(png()), blood_group='AB-', mobile='9000000014')
        self.auth = {'HTTP_AUTHORIZATION': f'Bearer {PortalSession.start(self.admin)}'}

    def get(self, qs=''):
        return self.client.get(f'/api/idcard/all/{qs}', **self.auth)

    def test_it_is_granted_not_open(self):
        plain = {'HTTP_AUTHORIZATION': f'Bearer {PortalSession.start(self.plain)}'}
        self.assertEqual(self.client.get('/api/idcard/all/', **plain).status_code, 403)
        self.assertEqual(self.client.get(f'/api/idcard/people/{self.a.pk}/', **plain).status_code, 403)

    def test_only_complete_cards_are_listed(self):
        body = self.get().json()
        self.assertEqual(body['counts'], {'cards': 2, 'incomplete': 2})
        self.assertEqual(sorted(r['name'] for r in body['rows']), ['Asha', 'Chetan'])
        chetan = next(r for r in body['rows'] if r['name'] == 'Chetan')
        self.assertEqual((chetan['bloodGroup'], chetan['mobile']), ('O+', '9111111111'))
        self.assertTrue(chetan['thumb'].startswith('data:image/jpeg'))

    def test_filters(self):
        from datetime import timedelta
        from django.utils import timezone
        today = timezone.localdate()
        self.assertEqual(self.get(f'?from={today}&to={today}').json()['counts']['cards'], 2)
        self.assertEqual(self.get(f'?to={today - timedelta(days=1)}').json()['counts'], {'cards': 0, 'incomplete': 0})
        self.assertEqual([r['name'] for r in self.get('?q=chet').json()['rows']], ['Chetan'])
        self.assertEqual(self.get('?q=it').json()['counts'], {'cards': 0, 'incomplete': 2})

    def test_one_persons_full_card(self):
        body = self.client.get(f'/api/idcard/people/{self.a.pk}/', **self.auth).json()
        self.assertEqual(body['employeeCode'], 'SL0101')
        self.assertTrue(body['photo'].startswith('data:image/jpeg'))

    def test_download_holds_only_complete_cards(self):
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
        self.assertEqual(sorted(names), ['Asha', 'Chetan'])
        self.assertEqual(len(ws._images), 2)

    def test_hr_can_make_a_card_for_somebody(self):
        e = PortalUser.objects.create(employee_code='SL0199', email='e@example.com', name='Esha', department='Sales')
        plain = {'HTTP_AUTHORIZATION': f'Bearer {PortalSession.start(self.plain)}'}
        self.assertEqual(self.client.get('/api/idcard/directory/?q=esha', **plain).status_code, 403)
        self.assertEqual(self.client.patch(f'/api/idcard/people/{e.pk}/', {'bloodGroup': 'A+'},
                                           content_type='application/json', **plain).status_code, 403)

        hits = self.client.get('/api/idcard/directory/?q=esha', **self.auth).json()
        self.assertEqual([(h['name'], h['card']) for h in hits], [('Esha', 'none')])
        bad = self.client.patch(f'/api/idcard/people/{e.pk}/', {'bloodGroup': 'Z'},
                                content_type='application/json', **self.auth)
        self.assertEqual(bad.status_code, 400)
        r = self.client.patch(f'/api/idcard/people/{e.pk}/',
                              {'bloodGroup': 'B-', 'emergencyMobile': '9000000005', 'mobile': '9000000015'},
                              content_type='application/json', **self.auth)
        self.assertEqual(r.json()['bloodGroup'], 'B-')
        self.assertEqual(self.client.get('/api/idcard/directory/?q=esha', **self.auth).json()[0]['card'], 'started')
        from django.core.files.uploadedfile import SimpleUploadedFile
        up = SimpleUploadedFile('p.png', png(), content_type='image/png')
        r = self.client.post(f'/api/idcard/people/{e.pk}/photo/', {'photo': up}, **self.auth)
        self.assertTrue(r.json()['photo'].startswith('data:image/jpeg'))
        self.assertEqual(self.client.get('/api/idcard/directory/?q=esha', **self.auth).json()[0]['card'], 'complete')
        self.assertIn('Esha', [x['name'] for x in self.get().json()['rows']])
        # the employee sees what HR made, on their own card
        mine = {'HTTP_AUTHORIZATION': f'Bearer {PortalSession.start(e)}'}
        self.assertEqual(self.client.get('/api/idcard/me/', **mine).json()['emergencyMobile'], '9000000005')

    def test_reset_is_super_admin_only_and_needs_the_word(self):
        url = '/api/idcard/reset/'
        self.assertFalse(self.get().json()['canReset'])
        r = self.client.post(url, {'confirm': 'RESET'}, content_type='application/json', **self.auth)
        self.assertEqual(r.status_code, 403)
        self.assertEqual(IdCardDetails.objects.count(), 4)
        boss = PortalUser.objects.create(employee_code='SA0001', email='sa@example.com', name='Boss', is_superadmin=True)
        sa = {'HTTP_AUTHORIZATION': f'Bearer {PortalSession.start(boss)}'}
        self.assertTrue(self.client.get('/api/idcard/all/', **sa).json()['canReset'])
        r = self.client.post(url, {'confirm': 'yes'}, content_type='application/json', **sa)
        self.assertEqual(r.status_code, 400)
        r = self.client.post(url, {'confirm': 'reset'}, content_type='application/json', **sa)
        self.assertEqual(r.json()['removed'], {'cards': 4, 'photos': 3})
        self.assertEqual(IdCardDetails.objects.count(), 0)
        self.assertEqual(PortalUser.objects.filter(pk=self.a.pk).count(), 1)
