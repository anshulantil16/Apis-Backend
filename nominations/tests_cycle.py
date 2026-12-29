"""The window, the announcement, and who wins each value.

The announcement tests are the ones that matter: they decide whether a
half-finished count is visible to the whole company, and whether "announced"
accidentally also publishes who voted for whom.
"""
from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from accounts.models import AppKey, PortalSession, PortalUser

from .models import Cycle, Nomination
from .views import results, this_month, value_winners

BASE = '/api/nominations'


class Base(TestCase):
    def setUp(self):
        self.me = PortalUser.objects.create(employee_code='E0', email='me@example.com', name='Me')
        self.boss = PortalUser.objects.create(employee_code='S0', email='boss@example.com',
                                              name='Boss', is_superadmin=True)
        self.hr = PortalUser.objects.create(employee_code='H0', email='hr@example.com', name='HR',
                                            app_access=[AppKey.NOMINATIONS_RESULTS.value])
        self.p = [PortalUser.objects.create(employee_code=f'E{i}', email=f'p{i}@example.com',
                                            name=f'Person {i}', department='Sales')
                  for i in range(1, 8)]
        self.month = this_month()

    def auth(self, u):
        return {'HTTP_AUTHORIZATION': f'Bearer {PortalSession.start(u)}'}

    def put(self, rows, user=None):
        return self.client.put(f'{BASE}/me/', {'nominations': rows}, content_type='application/json',
                               **self.auth(user or self.me))

    def pick(self, n, values=('unity',)):
        return [{'id': u.id, 'values': list(values)} for u in self.p[:n]]


class WindowTests(Base):
    def test_no_cycle_row_means_open_with_no_closing_date(self):
        """Applying the migration must change nothing. A month nobody has
        configured behaves exactly as it did before cycles existed."""
        self.assertEqual(self.put(self.pick(2)).status_code, 200)
        c = self.client.get(f'{BASE}/me/', **self.auth(self.me)).json()['cycle']
        self.assertFalse(c['exists'])
        self.assertTrue(c['isOpen'])
        self.assertIsNone(c['closesOn'])

    def test_a_cycle_with_no_dates_is_still_open(self):
        """Setting a title should not accidentally shut the window."""
        Cycle.objects.create(month=self.month, title='December drive')
        self.assertEqual(self.put(self.pick(2)).status_code, 200)

    def test_past_the_closing_date_the_server_refuses(self):
        """The page is not the authority: a tab left open since yesterday
        would otherwise still save."""
        y = timezone.localdate() - timedelta(days=1)
        Cycle.objects.create(month=self.month, closes_on=y)
        r = self.put(self.pick(2))
        self.assertEqual(r.status_code, 400)
        self.assertIn('closed on', r.json()['error'])
        self.assertEqual(Nomination.objects.count(), 0)

    def test_before_the_opening_date_the_server_refuses(self):
        t = timezone.localdate() + timedelta(days=1)
        Cycle.objects.create(month=self.month, opens_on=t)
        r = self.put(self.pick(2))
        self.assertEqual(r.status_code, 400)
        self.assertIn('open on', r.json()['error'])

    def test_the_last_day_is_inclusive(self):
        Cycle.objects.create(month=self.month, closes_on=timezone.localdate())
        self.assertEqual(self.put(self.pick(2)).status_code, 200)


class AnnounceTests(Base):
    def setUp(self):
        super().setUp()
        self.put(self.pick(3))

    def _results_as(self, user):
        return self.client.get(f'{BASE}/results/?month={self.month}', **self.auth(user))

    def test_an_ordinary_employee_cannot_read_an_unannounced_month(self):
        self.assertEqual(self._results_as(self.me).status_code, 403)

    def test_the_grant_reads_it_before_anybody_announces_anything(self):
        self.assertEqual(self._results_as(self.hr).status_code, 200)

    def test_announcing_opens_it_to_every_employee(self):
        r = self.client.post(f'{BASE}/cycles/announce/', {'month': self.month, 'announce': True},
                             content_type='application/json', **self.auth(self.boss))
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()['announced'])
        self.assertEqual(self._results_as(self.me).status_code, 200)

    def test_an_announced_month_does_not_publish_who_nominated_whom(self):
        """The counts are the announcement. The `by` list is dropped on the
        server, not hidden on the page -- a reader of the network tab must
        learn no more than a reader of the screen."""
        Cycle.objects.create(month=self.month, announced_at=timezone.now())
        public = self._results_as(self.me).json()
        self.assertFalse(public['withBy'])
        self.assertTrue(public['rows'])
        for row in public['rows']:
            self.assertNotIn('by', row)
        # The grant still sees it.
        private = self._results_as(self.hr).json()
        self.assertTrue(private['withBy'])
        self.assertIn('by', private['rows'][0])

    def test_announcing_can_be_taken_back(self):
        Cycle.objects.create(month=self.month, announced_at=timezone.now())
        self.client.post(f'{BASE}/cycles/announce/', {'month': self.month, 'announce': False},
                         content_type='application/json', **self.auth(self.boss))
        self.assertEqual(self._results_as(self.me).status_code, 403)

    def test_a_month_with_nothing_in_it_cannot_be_announced(self):
        r = self.client.post(f'{BASE}/cycles/announce/', {'month': '2020-01', 'announce': True},
                             content_type='application/json', **self.auth(self.boss))
        self.assertEqual(r.status_code, 400)

    def test_only_a_superadmin_controls_the_cycle(self):
        """Not even the results grant: reading the standings early and
        deciding when the company sees them are different questions."""
        for user in (self.me, self.hr):
            self.assertEqual(self.client.get(f'{BASE}/cycles/', **self.auth(user)).status_code, 403)
            self.assertEqual(
                self.client.post(f'{BASE}/cycles/announce/', {'month': self.month},
                                 content_type='application/json', **self.auth(user)).status_code, 403)
        self.assertEqual(self.client.get(f'{BASE}/cycles/', **self.auth(self.boss)).status_code, 200)


class CycleAdminTests(Base):
    def test_a_cycle_is_created_and_changed_through_one_endpoint(self):
        body = {'month': self.month, 'title': 'December drive',
                'opensOn': f'{self.month}-01', 'closesOn': f'{self.month}-28'}
        r = self.client.post(f'{BASE}/cycles/', body, content_type='application/json',
                             **self.auth(self.boss))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()['title'], 'December drive')
        body['title'] = 'Renamed'
        self.client.post(f'{BASE}/cycles/', body, content_type='application/json', **self.auth(self.boss))
        self.assertEqual(Cycle.objects.filter(month=self.month).count(), 1)
        self.assertEqual(Cycle.objects.get(month=self.month).title, 'Renamed')

    def test_a_closing_date_before_the_opening_one_is_refused(self):
        r = self.client.post(f'{BASE}/cycles/',
                             {'month': self.month, 'opensOn': f'{self.month}-20',
                              'closesOn': f'{self.month}-02'},
                             content_type='application/json', **self.auth(self.boss))
        self.assertEqual(r.status_code, 400)

    def test_an_unreadable_date_is_refused_not_treated_as_no_bound(self):
        """Storing junk as None would silently leave the window open."""
        r = self.client.post(f'{BASE}/cycles/', {'month': self.month, 'closesOn': 'next friday'},
                             content_type='application/json', **self.auth(self.boss))
        self.assertEqual(r.status_code, 400)
        self.assertFalse(Cycle.objects.filter(month=self.month).exists())

    def test_a_month_with_nominations_is_listed_even_with_no_cycle_row(self):
        """Somebody nominated before cycles existed; that month still has to
        be announceable."""
        self.put(self.pick(2))
        months = [c['month'] for c in self.client.get(f'{BASE}/cycles/', **self.auth(self.boss)).json()['cycles']]
        self.assertIn(self.month, months)


class WinnerTests(Base):
    def test_the_top_vote_for_each_value_wins_it(self):
        self.put([{'id': self.p[0].id, 'values': ['unity', 'passion']},
                  {'id': self.p[1].id, 'values': ['unity']}])
        self.put([{'id': self.p[0].id, 'values': ['unity']},
                  {'id': self.p[2].id, 'values': ['passion']}], user=self.hr)
        w = {x['value']['key']: x for x in results(self.month)['winners']}
        # Person 1 has two Unity votes, Person 2 has one.
        self.assertEqual([p['person']['name'] for p in w['unity']['people']], ['Person 1'])
        self.assertEqual(w['unity']['top'], 2)
        self.assertFalse(w['unity']['tied'])

    def test_a_tie_lists_everybody_tied_and_says_so(self):
        """Breaking it by sort order would hand somebody an award the data
        does not give them, and nothing afterwards could tell."""
        self.put([{'id': self.p[0].id, 'values': ['integrity']},
                  {'id': self.p[1].id, 'values': ['integrity']}])
        w = {x['value']['key']: x for x in results(self.month)['winners']}
        self.assertTrue(w['integrity']['tied'])
        self.assertEqual(sorted(p['person']['name'] for p in w['integrity']['people']),
                         ['Person 1', 'Person 2'])

    def test_a_value_nobody_was_nominated_for_still_appears_with_nobody(self):
        self.put([{'id': self.p[0].id, 'values': ['unity']},
                  {'id': self.p[1].id, 'values': ['unity']}])
        w = {x['value']['key']: x for x in results(self.month)['winners']}
        self.assertEqual(len(w), 8)
        self.assertEqual(w['creativity']['people'], [])
        self.assertEqual(w['creativity']['top'], 0)

    def test_all_eight_values_are_always_returned_in_order(self):
        self.assertEqual([x['value']['key'] for x in value_winners([])],
                         ['unity', 'passion', 'learning', 'integrity', 'customer',
                          'transformation', 'commitment', 'creativity'])


class ResetTests(Base):
    """The two destructive controls. Both superadmin, both logged, and
    neither allowed to pull the ground out from under a published result."""

    def setUp(self):
        super().setUp()
        self.put(self.pick(3))                       # me sends three
        self.put(self.pick(2), user=self.hr)         # hr sends two

    def clear(self, pid, user=None, month=None):
        return self.client.post(f'{BASE}/cycles/clear/',
                                {'month': month or self.month, 'personId': pid},
                                content_type='application/json', **self.auth(user or self.boss))

    def reset(self, confirm='RESET', user=None):
        return self.client.post(f'{BASE}/cycles/reset/',
                                {'month': self.month, 'confirm': confirm},
                                content_type='application/json', **self.auth(user or self.boss))

    def test_clearing_one_person_frees_them_to_send_again(self):
        """Sending is once a month and there is no unlock anywhere else, so
        this is the answer to a mis-click."""
        r = self.clear(self.me.pk)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()['cleared'], 3)
        self.assertFalse(Nomination.objects.filter(nominator=self.me).exists())
        # ...and nobody else was touched.
        self.assertEqual(Nomination.objects.filter(nominator=self.hr).count(), 2)
        # The lock is off and a fresh send works.
        self.assertFalse(self.client.get(f'{BASE}/me/', **self.auth(self.me)).json()['locked'])
        self.assertEqual(self.put(self.pick(2)).status_code, 200)

    def test_clearing_somebody_who_sent_nothing_says_so(self):
        r = self.clear(self.p[0].pk)
        self.assertEqual(r.status_code, 400)
        self.assertIn('has not sent anything', r.json()['error'])

    def test_reset_deletes_the_whole_month_and_keeps_the_cycle(self):
        Cycle.objects.create(month=self.month, title='December drive')
        r = self.reset()
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()['deleted'], 5)
        self.assertEqual(r.json()['people'], 2)
        self.assertEqual(Nomination.objects.filter(month=self.month).count(), 0)
        # The dates and the name are not the thing being thrown away.
        self.assertEqual(Cycle.objects.get(month=self.month).title, 'December drive')

    def test_reset_needs_the_typed_word(self):
        for bad in ('', 'reset', 'yes', 'RESET '):
            self.assertEqual(self.reset(confirm=bad).status_code, 400, bad)
        self.assertEqual(Nomination.objects.count(), 5)

    def test_neither_may_run_while_the_results_are_announced(self):
        """Deleting rows out from under an announcement would leave a
        published result describing a count that no longer exists."""
        Cycle.objects.create(month=self.month, announced_at=timezone.now())
        for r in (self.reset(), self.clear(self.me.pk)):
            self.assertEqual(r.status_code, 400)
            self.assertIn('announcement back', r.json()['error'])
        self.assertEqual(Nomination.objects.count(), 5)

    def test_taking_the_announcement_back_lets_them_run(self):
        c = Cycle.objects.create(month=self.month, announced_at=timezone.now())
        c.announced_at = None
        c.save()
        self.assertEqual(self.reset().status_code, 200)

    def test_both_are_superadmin_only(self):
        for user in (self.me, self.hr):
            self.assertEqual(self.reset(user=user).status_code, 403)
            self.assertEqual(self.clear(self.me.pk, user=user).status_code, 403)
        self.assertEqual(Nomination.objects.count(), 5)

    def test_an_empty_month_has_nothing_to_reset(self):
        self.assertEqual(
            self.client.post(f'{BASE}/cycles/reset/', {'month': '2020-01', 'confirm': 'RESET'},
                             content_type='application/json', **self.auth(self.boss)).status_code, 400)
