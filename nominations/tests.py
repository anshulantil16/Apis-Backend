import io

from django.test import TestCase

from accounts.models import AppKey, PortalSession, PortalUser

from .models import MAX_NOMINEES, Nomination

BASE = '/api/nominations'


class NominationTests(TestCase):
    def setUp(self):
        self.me = PortalUser.objects.create(employee_code='E0', email='me@example.com', name='Me')
        self.hr = PortalUser.objects.create(employee_code='H0', email='hr@example.com', name='HR',
                                            app_access=[AppKey.NOMINATIONS_RESULTS.value])
        self.p = [PortalUser.objects.create(employee_code=f'E{i}', email=f'p{i}@example.com',
                                            name=f'Person {i}', department='Sales')
                  for i in range(1, 13)]

    def auth(self, u):
        return {'HTTP_AUTHORIZATION': f'Bearer {PortalSession.start(u)}'}

    def put(self, rows, user=None, **extra):
        # A resolution is required to send, so every helper supplies one by
        # default -- a test about the nomination rules should fail on the rule
        # it is about, not on a field it never meant to leave out. Pass
        # resolution='' to test the requirement itself.
        body = {'nominations': rows, 'resolution': 'A promise for the year.', **extra}
        return self.client.put(f'{BASE}/me/', body, content_type='application/json',
                               **self.auth(user or self.me))

    def pick(self, n, values=('unity',)):
        return [{'id': u.id, 'values': list(values)} for u in self.p[:n]]

    def test_needs_a_sign_in_but_no_grant(self):
        self.assertEqual(self.client.get(f'{BASE}/me/').status_code, 401)
        body = self.client.get(f'{BASE}/me/', **self.auth(self.me)).json()
        self.assertEqual(len(body['values']), 8)
        self.assertEqual((body['min'], body['max'], body['maxValues']), (2, 8, 4))
        self.assertFalse(body['canSeeResults'])

    def test_two_to_eight_colleagues(self):
        """A refused send does not use up the one go, so the too-few and
        too-many attempts can be followed by a real one."""
        self.assertEqual(self.put(self.pick(1)).status_code, 400)
        self.assertEqual(self.put(self.pick(9)).status_code, 400)
        self.assertEqual(self.put(self.pick(2)).status_code, 200)
        self.assertEqual(Nomination.objects.filter(nominator=self.me).count(), 2)

    def test_the_whole_allowance_is_allowed(self):
        """Reads MAX_NOMINEES rather than a literal: the number has moved
        twice (six, ten, now eight) and a test that hard-codes it is a second
        place to edit and a second place to forget."""
        other = PortalUser.objects.create(employee_code='E90', email='other@example.com', name='Other')
        self.assertEqual(self.put(self.pick(MAX_NOMINEES), user=other).status_code, 200)
        self.assertEqual(Nomination.objects.filter(nominator=other).count(), MAX_NOMINEES)

    def test_one_over_the_allowance_is_refused(self):
        self.assertEqual(self.put(self.pick(MAX_NOMINEES + 1)).status_code, 400)
        self.assertFalse(Nomination.objects.filter(nominator=self.me).exists())

    def test_it_can_only_be_sent_once(self):
        """It used to replace the month's set. A nomination is something you
        say about a colleague, not a draft adjusted until the deadline, so
        the second send is refused and the first one stands."""
        self.assertEqual(self.put(self.pick(3)).status_code, 200)
        again = self.put([{'id': self.p[5].id, 'values': ['passion']},
                          {'id': self.p[6].id, 'values': ['passion']}])
        self.assertEqual(again.status_code, 400)
        self.assertIn('already sent', again.json()['error'])
        self.assertEqual(sorted(Nomination.objects.values_list('nominee__name', flat=True)),
                         ['Person 1', 'Person 2', 'Person 3'])

    def test_the_form_says_it_is_locked(self):
        body = self.client.get(f'{BASE}/me/', **self.auth(self.me)).json()
        self.assertFalse(body['locked'])
        self.put(self.pick(2))
        body = self.client.get(f'{BASE}/me/', **self.auth(self.me)).json()
        self.assertTrue(body['locked'])
        self.assertEqual(len(body['nominations']), 2)

    def test_no_self_nomination_and_nobody_twice(self):
        r = self.put([{'id': self.me.id, 'values': ['unity']}] + self.pick(1))
        self.assertEqual(r.status_code, 400)
        self.assertIn('yourself', r.json()['error'])
        self.assertEqual(self.put(self.pick(1) + self.pick(1)).status_code, 400)
        names = [p['name'] for p in self.client.get(f'{BASE}/people/?q=e', **self.auth(self.me)).json()]
        self.assertNotIn('Me', names)

    def test_one_to_four_values_from_the_list(self):
        self.assertEqual(self.put(self.pick(2, ())).status_code, 400)
        five = ('unity', 'passion', 'learning', 'integrity', 'customer')
        self.assertEqual(self.put(self.pick(2, five)).status_code, 400)
        self.assertEqual(self.put(self.pick(2, ('unity', 'bravery'))).status_code, 400)
        r = self.put(self.pick(2, ('creativity', 'unity', 'integrity', 'commitment')))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()['nominations'][0]['values'], ['unity', 'integrity', 'commitment', 'creativity'])

    def test_a_leaver_cannot_be_nominated(self):
        self.p[0].is_active = False
        self.p[0].save()
        self.assertEqual(self.put(self.pick(2)).status_code, 400)

    def test_results_are_granted_and_counted(self):
        self.assertEqual(self.client.get(f'{BASE}/results/', **self.auth(self.me)).status_code, 403)
        self.put(self.pick(2, ('unity', 'passion')))
        self.put([{'id': self.p[0].id, 'values': ['unity']}, {'id': self.me.id, 'values': ['learning']}],
                 user=self.hr)
        body = self.client.get(f'{BASE}/results/', **self.auth(self.hr)).json()
        self.assertEqual(body['counts'], {'nominators': 2, 'nominees': 3, 'nominations': 4})
        top = body['rows'][0]
        self.assertEqual((top['person']['name'], top['count']), ('Person 1', 2))
        self.assertEqual(top['values']['unity'], 2)
        self.assertEqual(body['valueTotals']['unity'], 3)

        import openpyxl
        r = self.client.get(f'{BASE}/results/download/', **self.auth(self.hr))
        self.assertEqual(r.status_code, 200)
        wb = openpyxl.load_workbook(io.BytesIO(r.content))
        self.assertEqual(wb['By nominee'].cell(row=5, column=2).value, 'Person 1')
        self.assertEqual(wb['Every nomination'].max_row, 4 + 4)
