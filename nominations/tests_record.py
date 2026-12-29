"""What the record still says later, and who has taken part.

The snapshot tests are the important ones here. A nomination is read,
exported and announced months after it is made, so the question these pin
down is not "did it save" but "does it still say the same thing once the
directory has moved on" -- which is exactly the kind of drift a passing test
suite would otherwise never notice.
"""
from django.test import TestCase

from accounts.models import AppKey, PortalSession, PortalUser

from .models import Nomination
from .views import participation, results

BASE = '/api/nominations'


class Base(TestCase):
    def setUp(self):
        self.me = PortalUser.objects.create(employee_code='E0', email='me@example.com', name='Me',
                                            department='Quality')
        self.hr = PortalUser.objects.create(employee_code='H0', email='hr@example.com', name='HR',
                                            department='People & Culture',
                                            app_access=[AppKey.NOMINATIONS_RESULTS.value])
        self.p = [PortalUser.objects.create(employee_code=f'E{i}', email=f'p{i}@example.com',
                                            name=f'Person {i}', department='Sales',
                                            designation='Executive')
                  for i in range(1, 8)]

    def auth(self, u):
        return {'HTTP_AUTHORIZATION': f'Bearer {PortalSession.start(u)}'}

    def put(self, rows, user=None):
        return self.client.put(f'{BASE}/me/', {'nominations': rows}, content_type='application/json',
                               **self.auth(user or self.me))

    def pick(self, n, values=('unity',)):
        return [{'id': u.id, 'values': list(values)} for u in self.p[:n]]


class SnapshotTests(Base):
    def test_both_people_are_recorded_as_they_were(self):
        self.assertEqual(self.put(self.pick(2)).status_code, 200)
        n = Nomination.objects.get(nominee=self.p[0])
        self.assertEqual(n.nominee_name, 'Person 1')
        self.assertEqual(n.nominee_code, 'E1')
        self.assertEqual(n.nominee_department, 'Sales')
        self.assertEqual(n.nominee_designation, 'Executive')
        self.assertEqual(n.nominator_name, 'Me')
        self.assertEqual(n.nominator_department, 'Quality')

    def test_a_rename_in_HRMS_does_not_rewrite_a_published_result(self):
        """The one this table exists to survive. HRMS corrects a spelling or
        somebody transfers, and a month that was already announced must still
        read the way it was announced -- otherwise the Excel sent to P&C in
        January disagrees with the screen in March and neither is wrong."""
        self.put(self.pick(2))
        month = Nomination.objects.first().month

        self.p[0].name = 'Person One (transferred)'
        self.p[0].department = 'Engineering'
        self.p[0].save()

        row = next(r for r in results(month)['rows'] if r['person']['id'] == self.p[0].pk)
        self.assertEqual(row['person']['name'], 'Person 1')
        self.assertEqual(row['person']['department'], 'Sales')

    def test_saving_again_refreshes_the_snapshot(self):
        """Saving replaces the month's whole set, so the new rows are written
        against the directory as it is now. A stale snapshot on a row somebody
        just re-saved would be the wrong half of this trade."""
        self.put(self.pick(2))
        self.p[0].department = 'Engineering'
        self.p[0].save()
        self.put(self.pick(2))
        self.assertEqual(Nomination.objects.get(nominee=self.p[0]).nominee_department, 'Engineering')

    def test_results_fall_back_to_the_directory_where_a_column_is_blank(self):
        """A row saved before migration 0002 whose backfill found a blank
        department still has to render a name, not an empty cell."""
        self.put(self.pick(2))
        Nomination.objects.update(nominee_name='', nominator_name='')
        row = results(Nomination.objects.first().month)['rows'][0]
        self.assertTrue(row['person']['name'])
        self.assertTrue(row['by'][0]['name'])


class ParticipationTests(Base):
    def _month(self):
        return self.client.get(f'{BASE}/me/', **self.auth(self.me)).json()['month']

    def test_it_counts_who_joined_in_and_who_has_not(self):
        self.put(self.pick(2))
        d = participation(self._month())
        # 9 accounts, all with an address: me, hr and seven others.
        self.assertEqual(d['counts']['eligible'], 9)
        self.assertEqual(d['counts']['nominated'], 1)
        self.assertEqual(d['counts']['yetToNominate'], 8)
        self.assertNotIn(self.me.pk, [p['id'] for p in d['yetTo']])

    def test_somebody_with_no_email_is_counted_apart_never_chased(self):
        """They cannot sign in at all, so listing them as not having taken
        part produces a reminder list naming people nobody can remind."""
        PortalUser.objects.create(employee_code='E99', email=None, name='No Address',
                                  department='Filling & Packaging')
        d = participation(self._month())
        self.assertEqual(d['counts']['noEmail'], 1)
        self.assertEqual(d['counts']['eligible'], 9)
        self.assertNotIn('No Address', [p['name'] for p in d['yetTo']])

    def test_being_nominated_is_not_taking_part(self):
        """Seven people are nominated and none of them nominated anybody. A
        share read off the results would say 100%."""
        self.put(self.pick(6))
        d = participation(self._month())
        self.assertEqual(d['counts']['nominated'], 1)
        self.assertEqual(d['counts']['share'], round(1 * 100 / 9))

    def test_it_needs_the_results_grant(self):
        self.assertEqual(self.client.get(f'{BASE}/participation/', **self.auth(self.me)).status_code, 403)
        self.assertEqual(self.client.get(f'{BASE}/participation/', **self.auth(self.hr)).status_code, 200)


class PickerTests(Base):
    def test_departments_are_listed_with_counts_and_exclude_me(self):
        r = self.client.get(f'{BASE}/departments/', **self.auth(self.me))
        self.assertEqual(r.status_code, 200)
        by = {d['name']: d['count'] for d in r.json()}
        self.assertEqual(by['Sales'], 7)
        # 'Quality' is the caller's own department and they are its only member.
        self.assertNotIn('Quality', by)

    def test_a_department_can_be_browsed_without_typing_anything(self):
        r = self.client.get(f'{BASE}/people/?department=Sales', **self.auth(self.me))
        self.assertEqual(len(r.json()), 7)

    def test_browsing_still_never_returns_yourself(self):
        PortalUser.objects.filter(pk=self.me.pk).update(department='Sales')
        r = self.client.get(f'{BASE}/people/?department=Sales', **self.auth(self.me))
        self.assertNotIn(self.me.pk, [p['id'] for p in r.json()])

    def test_a_bare_search_still_needs_two_letters(self):
        self.assertEqual(self.client.get(f'{BASE}/people/?q=P', **self.auth(self.me)).json(), [])
        self.assertTrue(self.client.get(f'{BASE}/people/?q=Person', **self.auth(self.me)).json())

    def test_an_inactive_colleague_is_in_neither_list(self):
        PortalUser.objects.filter(pk=self.p[0].pk).update(is_active=False)
        r = self.client.get(f'{BASE}/people/?department=Sales', **self.auth(self.me))
        self.assertEqual(len(r.json()), 6)
