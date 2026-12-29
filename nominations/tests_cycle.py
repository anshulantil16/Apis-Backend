"""The window, the announcement, and who wins each value.

The announcement tests are the ones that matter: they decide whether a
half-finished count is visible to the whole company, and whether "announced"
accidentally also publishes who voted for whom.
"""
from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from accounts.models import AppKey, PortalSession, PortalUser

from .models import Cycle, Nomination, Resolution, ResolutionAward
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

    # ── Both steps, not one ──────────────────────────────────────────────
    # Reported from use on 29-12-2026: "the resolution is not getting reset".

    def take(self, user, text='A promise for the year.'):
        return self.client.put(f'{BASE}/resolution/', {'join': True, 'text': text},
                               content_type='application/json', **self.auth(user))

    def test_reset_clears_the_resolutions_and_the_awards_too(self):
        """Reset means the ROUND, not one of its steps. Leaving step 2 behind
        made a wiped round read as nobody nominating and everybody having
        promised, with the .xlsx still listing all of it."""
        self.assertEqual(self.take(self.me).status_code, 200)
        self.assertEqual(self.take(self.hr).status_code, 200)
        self.client.post(f'{BASE}/cycles/award/', {'month': self.month, 'personId': self.me.pk},
                         content_type='application/json', **self.auth(self.boss))
        self.assertEqual(Resolution.objects.filter(month=self.month).count(), 2)
        self.assertEqual(ResolutionAward.objects.filter(month=self.month).count(), 1)

        r = self.reset()
        self.assertEqual(r.status_code, 200)
        self.assertEqual((r.json()['resolutions'], r.json()['awards']), (2, 1))
        self.assertFalse(Resolution.objects.filter(month=self.month).exists())
        self.assertFalse(ResolutionAward.objects.filter(month=self.month).exists())
        self.assertFalse(Nomination.objects.filter(month=self.month).exists())

    def test_a_round_left_holding_only_resolutions_can_still_be_reset(self):
        """The refusal counted nominations alone, so once those were gone the
        rest could never be cleared -- it answered "nothing to delete" over a
        full table. That is the other half of the same report."""
        self.take(self.me)
        Nomination.objects.filter(month=self.month).delete()
        r = self.reset()
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()['resolutions'], 1)
        self.assertFalse(Resolution.objects.filter(month=self.month).exists())

    def test_the_setup_row_carries_both_counts_so_the_button_can_enable(self):
        self.take(self.me)
        Nomination.objects.filter(month=self.month).delete()
        row = [c for c in self.client.get(f'{BASE}/cycles/', **self.auth(self.boss)).json()['cycles']
               if c['month'] == self.month][0]
        self.assertEqual(row['nominations'], 0)
        self.assertEqual(row['resolutions'], 1)

    def test_clearing_one_person_clears_both_their_steps(self):
        """"They can send again" has to mean both sends. Cleared of their
        nominations alone, somebody came back to a step 2 they could neither
        change nor re-answer -- and could not even see, since step 2 is not
        offered without nominations in the round."""
        self.take(self.me)
        self.take(self.hr)
        r = self.clear(self.me.pk)
        self.assertEqual(r.status_code, 200)
        self.assertEqual((r.json()['cleared'], r.json()['resolutions']), (3, 1))
        self.assertFalse(Resolution.objects.filter(month=self.month, user=self.me).exists())
        # ...and nobody else's promise was touched.
        self.assertTrue(Resolution.objects.filter(month=self.month, user=self.hr).exists())
        # They can now do both steps over.
        self.assertEqual(self.put(self.pick(2)).status_code, 200)
        self.assertEqual(self.take(self.me, 'A second go.').status_code, 200)

    def test_clearing_somebody_who_only_answered_step_two_still_works(self):
        self.take(self.me)
        Nomination.objects.filter(month=self.month, nominator=self.me).delete()
        self.assertEqual(self.clear(self.me.pk).status_code, 200)
        self.assertFalse(Resolution.objects.filter(user=self.me).exists())

    def test_an_empty_month_has_nothing_to_reset(self):
        self.assertEqual(
            self.client.post(f'{BASE}/cycles/reset/', {'month': '2020-01', 'confirm': 'RESET'},
                             content_type='application/json', **self.auth(self.boss)).status_code, 400)


class PeriodNameTests(Base):
    """What the round is called -- and that it is never a calendar month.

    The activity is a company-wide exercise a super admin opens and closes,
    not something that happens every December. The page printed
    "December 2026" in the hero, the tab, the form heading and four
    sentences, which told every employee the opposite. The only name there
    is is `Cycle.title`; with none set the screens leave the period out.
    """

    def label(self, user=None):
        r = self.client.get(f'{BASE}/me/', **self.auth(user or self.me))
        self.assertEqual(r.status_code, 200)
        return r.json()['monthLabel']

    def test_no_cycle_row_means_no_name_at_all(self):
        self.assertEqual(self.label(), '')

    def test_a_cycle_with_no_title_still_has_no_name(self):
        Cycle.objects.create(month=self.month)
        self.assertEqual(self.label(), '')

    def test_the_title_is_the_name(self):
        Cycle.objects.create(month=self.month, title='APIS UPLIFT Stars 2026')
        self.assertEqual(self.label(), 'APIS UPLIFT Stars 2026')

    def test_whitespace_only_is_not_a_name(self):
        Cycle.objects.create(month=self.month, title='   ')
        self.assertEqual(self.label(), '')

    def test_the_month_name_is_never_produced(self):
        """The guard against the whole bug: no label may be built from the key."""
        from datetime import date as _d
        for title in ('', 'APIS UPLIFT Stars 2026'):
            Cycle.objects.update_or_create(month=self.month, defaults={'title': title})
            got = self.label()
            month_name = _d(int(self.month[:4]), int(self.month[5:7]), 1).strftime('%B')
            self.assertNotIn(month_name, got)
            self.assertNotIn(self.month, got)

    def test_the_already_sent_refusal_reads_without_a_name(self):
        self.put(self.pick(2))
        r = self.put(self.pick(3))
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.json()['error'],
                         'You have already sent your nominations. They cannot be changed.')

    def test_the_already_sent_refusal_uses_the_name_when_there_is_one(self):
        Cycle.objects.create(month=self.month, title='UPLIFT Stars 2026')
        self.put(self.pick(2))
        r = self.put(self.pick(3))
        self.assertIn('for UPLIFT Stars 2026', r.json()['error'])

    def test_results_and_participation_carry_the_same_name(self):
        Cycle.objects.create(month=self.month, title='UPLIFT Stars 2026')
        self.put(self.pick(2))
        for path in ('results', 'participation'):
            r = self.client.get(f'{BASE}/{path}/', **self.auth(self.hr))
            self.assertEqual(r.json()['monthLabel'], 'UPLIFT Stars 2026', path)

    def test_the_admin_picker_keeps_the_key_so_unnamed_rounds_differ(self):
        """`label` may be blank; `key` is what tells two rounds apart."""
        self.put(self.pick(2))
        r = self.client.get(f'{BASE}/results/', **self.auth(self.hr)).json()
        self.assertTrue(all(m['key'] for m in r['months']))

    def test_clearing_someone_says_so_without_inventing_a_month(self):
        r = self.client.post(f'{BASE}/cycles/clear/',
                             {'month': self.month, 'personId': self.p[0].id},
                             content_type='application/json', **self.auth(self.boss))
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.json()['error'], f'{self.p[0].name} has not sent anything.')


class CurrentRoundTests(Base):
    """Which round the form writes to, so a second one can be run at all.

    The live round used to be the calendar month, which meant a round could
    not be started, repeated or carried over a month end: a December round
    closing on 5 January moved itself to an empty January round at midnight
    on the 31st, and announcing one left no way to begin the next.
    """

    def dated(self, month, lo, hi, **kw):
        return Cycle.objects.create(month=month, opens_on=lo, closes_on=hi, **kw)

    def test_with_no_cycles_it_is_the_calendar_month(self):
        from .views import current_round
        self.assertEqual(current_round(), this_month())

    def test_a_titled_cycle_with_no_dates_does_not_take_over(self):
        """Otherwise every round ever named stays a candidate forever."""
        from .views import current_round
        Cycle.objects.create(month='2020-01', title='Some old round')
        self.assertEqual(current_round(), this_month())

    def test_an_open_dated_cycle_wins_over_the_calendar(self):
        from .views import current_round
        today = timezone.localdate()
        self.dated('2020-05', today - timedelta(days=3), today + timedelta(days=3),
                   title='UPLIFT Stars')
        self.assertEqual(current_round(), '2020-05')

    def test_a_round_that_runs_past_the_month_end_keeps_the_form(self):
        """The real case: nominations close on 5 January, not 31 December."""
        from .views import current_round
        today = timezone.localdate()
        self.dated('2026-12', today - timedelta(days=20), today + timedelta(days=7))
        self.assertEqual(current_round(), '2026-12')
        r = self.client.get(f'{BASE}/me/', **self.auth(self.me)).json()
        self.assertEqual(r['month'], '2026-12')

    def test_a_shut_cycle_does_not_take_over(self):
        from .views import current_round
        today = timezone.localdate()
        self.dated('2020-05', today - timedelta(days=30), today - timedelta(days=1))
        self.assertEqual(current_round(), this_month())

    def test_an_announced_round_hands_over_to_the_next(self):
        """Announce one, open the next -- the whole of the user's question."""
        from .views import current_round
        today = timezone.localdate()
        done = self.dated('2020-05', today - timedelta(days=9), today + timedelta(days=9),
                          title='Round one')
        done.announced_at = timezone.now()
        done.save()
        self.assertEqual(current_round(), this_month())
        self.dated('2020-06', today, today + timedelta(days=5), title='Round two')
        self.assertEqual(current_round(), '2020-06')

    def test_the_newest_key_wins_when_two_overlap(self):
        from .views import current_round
        today = timezone.localdate()
        self.dated('2020-05', today - timedelta(days=5), today + timedelta(days=5))
        self.dated('2020-06', today - timedelta(days=5), today + timedelta(days=5))
        self.assertEqual(current_round(), '2020-06')

    def test_a_superadmin_can_create_a_round_for_any_month(self):
        """Including one in the future -- that is how the next one is started."""
        r = self.client.post(f'{BASE}/cycles/', {
            'month': '2027-03', 'title': 'APIS UPLIFT Stars 2027',
            'opensOn': '2027-03-01', 'closesOn': '2027-03-31',
        }, content_type='application/json', **self.auth(self.boss))
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()['title'], 'APIS UPLIFT Stars 2027')
        self.assertTrue(Cycle.objects.filter(month='2027-03').exists())

    def test_the_cycle_list_names_the_live_round(self):
        today = timezone.localdate()
        self.dated('2020-05', today - timedelta(days=1), today + timedelta(days=1))
        r = self.client.get(f'{BASE}/cycles/', **self.auth(self.boss)).json()
        self.assertEqual(r['currentRound'], '2020-05')
        self.assertIn('2020-05', [c['month'] for c in r['cycles']])

    def test_an_ordinary_employee_cannot_create_a_round(self):
        r = self.client.post(f'{BASE}/cycles/', {'month': '2027-03'},
                             content_type='application/json', **self.auth(self.me))
        self.assertEqual(r.status_code, 403)
        self.assertFalse(Cycle.objects.filter(month='2027-03').exists())
