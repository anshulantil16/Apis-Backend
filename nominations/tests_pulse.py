"""The pulse -- the standings every employee sees on the nomination page.

Asked for on 30-12-2026 so that people fill the form early. It is the ONLY
place this app shows participation to somebody without the results grant, so
most of what is pinned here is what it must NOT say: no names, no picks, and
no department small enough that its share points at a person.
"""
from django.core.cache import cache
from django.test import TestCase

from accounts.models import PortalSession, PortalUser

from .models import Nomination
from .views import PULSE_MIN_DEPT, PULSE_MIN_VOICES, this_month

BASE = '/api/nominations'


class PulseTests(TestCase):
    def setUp(self):
        cache.clear()   # it is cached for a minute; a test must not read the last one
        self.month = this_month()
        self.big = self._dept('Filling', PULSE_MIN_DEPT + 3, 'F')
        self.small = self._dept('Costing', PULSE_MIN_DEPT - 2, 'C')
        self.me = self.big[0]

    def tearDown(self):
        cache.clear()

    def _dept(self, name, n, tag):
        return [PortalUser.objects.create(employee_code=f'{tag}{i}', email=f'{tag}{i}@x.com',
                                          name=f'{name} {i}', department=name)
                for i in range(n)]

    def auth(self, u):
        return {'HTTP_AUTHORIZATION': f'Bearer {PortalSession.start(u)}'}

    def nominate(self, who, nominee=None):
        """One nomination, written straight in -- the form's own rules are
        tested elsewhere and this is about the counting. `nominee` matters
        only where one person sends two, since nobody may be named twice."""
        nominee = nominee or self.small[0]
        Nomination.objects.create(month=self.month, nominator=who, nominee=nominee,
                                  values=['unity'], nominator_department=who.department or '',
                                  nominator_name=who.name, nominee_name=nominee.name)
        cache.clear()

    def pulse(self, user=None):
        return self.client.get(f'{BASE}/me/', **self.auth(user or self.me)).json()['pulse']

    # ── what it counts ────────────────────────────────────────────────────

    def test_everybody_sees_it_without_the_results_grant(self):
        self.assertNotIn('nominations-results', self.me.app_access or [])
        self.assertIn('eligible', self.pulse())

    def test_the_company_share_counts_people_not_rows(self):
        self.nominate(self.big[1])
        p = self.pulse()
        self.assertEqual(p['sent'], 1)
        self.assertEqual(p['eligible'], len(self.big) + len(self.small))
        self.assertEqual(p['share'], round(100 / p['eligible']))

    def test_somebody_with_no_email_is_not_in_the_eligible_count(self):
        """They cannot sign in, so counting them puts a floor under every
        share that no amount of nominating could lift."""
        before = self.pulse()['eligible']
        PortalUser.objects.create(employee_code='NOMAIL', email='', name='No Email',
                                  department='Filling')
        cache.clear()
        self.assertEqual(self.pulse()['eligible'], before)

    def test_an_inactive_person_is_not_counted(self):
        before = self.pulse()['eligible']
        PortalUser.objects.create(employee_code='GONE', email='gone@x.com', name='Gone',
                                  department='Filling', is_active=False)
        cache.clear()
        self.assertEqual(self.pulse()['eligible'], before)

    def test_sent_today_counts_distinct_people(self):
        self.nominate(self.big[1], nominee=self.small[0])
        self.nominate(self.big[1], nominee=self.small[1])   # same person, second row
        self.assertEqual(Nomination.objects.count(), 2)
        self.assertEqual(self.pulse()['today'], 1)

    # ── the privacy floor, which is the whole of its safety ────────────────

    def test_a_department_under_the_floor_is_never_ranked(self):
        for u in self.small:
            self.nominate(u)            # 100%, and it must still not appear
        names = [d['department'] for d in self.pulse()['top']]
        self.assertNotIn('Costing', names)

    def test_a_department_under_the_floor_is_still_in_the_company_total(self):
        """Not ranked is not uncounted -- it must not quietly lower the share."""
        self.nominate(self.small[0])
        self.assertEqual(self.pulse()['sent'], 1)
        self.assertIn(self.small[0], self.small)

    def test_the_readers_own_small_department_gets_no_figures_either(self):
        """The tempting exception -- 'they know their own team' -- and it
        leaks: in a three-person team, '1 of 3' where you are the 1 tells you
        about the other two."""
        self.nominate(self.small[0])
        mine = self.pulse(user=self.small[1])['mine']
        self.assertFalse(mine['ranked'])
        self.assertEqual(mine['department'], 'Costing')
        self.assertNotIn('sent', mine)
        self.assertNotIn('people', mine)
        self.assertNotIn('share', mine)

    def test_it_carries_no_names_anywhere(self):
        self.nominate(self.big[1])
        blob = str(self.pulse())
        for u in self.big + self.small:
            self.assertNotIn(u.name, blob)

    def test_there_is_no_list_of_who_has_not_sent(self):
        self.nominate(self.big[1])
        p = self.pulse()
        self.assertNotIn('people', p)
        self.assertNotIn('yetToNominate', p)
        for d in p['top']:
            self.assertEqual(set(d) - {'department', 'people', 'sent', 'share', 'rank'}, set())

    def test_there_is_no_bottom_five(self):
        self.assertNotIn('bottom', self.pulse())

    # ── the reader's own department ───────────────────────────────────────

    def test_a_big_enough_department_gets_its_rank(self):
        self.nominate(self.big[1])
        mine = self.pulse()['mine']
        self.assertTrue(mine['ranked'])
        self.assertEqual(mine['department'], 'Filling')
        self.assertEqual(mine['sent'], 1)
        self.assertEqual(mine['rank'], 1)

    def test_a_department_nobody_has_sent_from_reads_zero_not_missing(self):
        """'Be the first from Filling' is the whole point of sending a nil."""
        mine = self.pulse()['mine']
        self.assertTrue(mine['ranked'])
        self.assertEqual(mine['sent'], 0)
        self.assertEqual(mine['share'], 0)

    def test_the_department_comes_from_the_snapshot_not_the_live_row(self):
        """A transfer must not move somebody's nomination between departments
        after the fact -- the results read the snapshot for the same reason."""
        who = self.big[1]
        self.nominate(who)
        who.department = 'Costing'
        who.save(update_fields=['department'])
        cache.clear()
        top = {d['department']: d for d in self.pulse()['top']}
        self.assertEqual(top['Filling']['sent'], 1)

    def test_a_blank_department_is_grouped_not_dropped(self):
        for i in range(PULSE_MIN_DEPT):
            PortalUser.objects.create(employee_code=f'B{i}', email=f'b{i}@x.com',
                                      name=f'Blank {i}', department='')
        cache.clear()
        self.assertIn('Not stated', [d['department'] for d in self.pulse()['top']])

    def test_ranking_prefers_the_bigger_department_on_an_equal_share(self):
        """A hundred people at 60% is a bigger thing than eight at 63%, and
        ordering on the percentage alone keeps putting small teams on top."""
        other = self._dept('Quality', PULSE_MIN_DEPT, 'Q')
        for u in self.big:
            self.nominate(u)
        for u in other:
            self.nominate(u)
        top = self.pulse()['top']
        self.assertEqual([d['department'] for d in top[:2]], ['Filling', 'Quality'])
        self.assertEqual(top[0]['share'], 100)


class PulseFreshnessTests(TestCase):
    """The band is cached for a minute, and the cache must never be what
    somebody sees at the two moments it matters: their own send, and a reset.
    """

    def setUp(self):
        cache.clear()
        self.month = this_month()
        self.me = PortalUser.objects.create(employee_code='F0', email='f0@x.com',
                                            name='Me', department='Filling')
        self.boss = PortalUser.objects.create(employee_code='HO9', email='boss@x.com',
                                              name='Boss', department='Filling',
                                              is_superadmin=True)
        self.others = [PortalUser.objects.create(employee_code=f'F{i}', email=f'f{i}@x.com',
                                                 name=f'Mate {i}', department='Filling')
                       for i in range(1, PULSE_MIN_DEPT + 2)]

    def tearDown(self):
        cache.clear()

    def auth(self, u):
        return {'HTTP_AUTHORIZATION': f'Bearer {PortalSession.start(u)}'}

    def test_the_answer_to_your_own_send_already_counts_it(self):
        """Most of why the band is on the page is seeing your own send move
        it. A minute of staleness there reads as the send not having worked."""
        self.client.get(f'{BASE}/me/', **self.auth(self.me))     # warms the cache at 0
        body = self.client.put(
            f'{BASE}/me/',
            {'nominations': [{'id': self.others[0].id, 'values': ['unity']},
                             {'id': self.others[1].id, 'values': ['unity']}]},
            content_type='application/json', **self.auth(self.me)).json()
        self.assertEqual(body['pulse']['sent'], 1)
        self.assertEqual(body['pulse']['mine']['sent'], 1)

    def test_a_reset_does_not_leave_the_band_counting_deleted_rows(self):
        self.client.put(f'{BASE}/me/',
                        {'nominations': [{'id': self.others[0].id, 'values': ['unity']},
                                         {'id': self.others[1].id, 'values': ['unity']}]},
                        content_type='application/json', **self.auth(self.me))
        self.client.get(f'{BASE}/me/', **self.auth(self.boss))   # warm it at 1
        self.client.post(f'{BASE}/cycles/reset/', {'month': self.month, 'confirm': 'RESET'},
                         content_type='application/json', **self.auth(self.boss))
        self.assertEqual(Nomination.objects.count(), 0)
        self.assertEqual(self.client.get(f'{BASE}/me/', **self.auth(self.me)).json()['pulse']['sent'], 0)

    def test_clearing_one_person_refreshes_it_too(self):
        self.client.put(f'{BASE}/me/',
                        {'nominations': [{'id': self.others[0].id, 'values': ['unity']},
                                         {'id': self.others[1].id, 'values': ['unity']}]},
                        content_type='application/json', **self.auth(self.me))
        self.client.get(f'{BASE}/me/', **self.auth(self.boss))
        self.client.post(f'{BASE}/cycles/clear/', {'month': self.month, 'personId': self.me.id},
                         content_type='application/json', **self.auth(self.boss))
        self.assertEqual(self.client.get(f'{BASE}/me/', **self.auth(self.me)).json()['pulse']['sent'], 0)


class PulseValueShareTests(TestCase):
    """Which values the company is mentioning -- published to everybody.

    The two things worth pinning are the floor (a round with one sender would
    be reading that person's own ticks back out) and the denominator: the
    shares are of NOMINATIONS and do not add up to 100, because every card
    ticks up to MAX_VALUES.
    """

    def setUp(self):
        cache.clear()
        self.month = this_month()
        self.folk = [PortalUser.objects.create(employee_code=f'V{i}', email=f'v{i}@x.com',
                                               name=f'Voice {i}', department='Filling')
                     for i in range(PULSE_MIN_VOICES + 4)]
        self.me = self.folk[0]

    def tearDown(self):
        cache.clear()

    def auth(self, u):
        return {'HTTP_AUTHORIZATION': f'Bearer {PortalSession.start(u)}'}

    def row(self, who, nominee, values):
        Nomination.objects.create(month=self.month, nominator=who, nominee=nominee,
                                  values=list(values), nominator_department=who.department or '',
                                  nominator_name=who.name, nominee_name=nominee.name)
        cache.clear()

    def pulse(self, user=None):
        return self.client.get(f'{BASE}/me/', **self.auth(user or self.me)).json()['pulse']

    def senders(self, n, values=('unity',)):
        """n different people each sending one nomination."""
        for i in range(n):
            self.row(self.folk[i], self.folk[-1], values)

    # ── the floor ─────────────────────────────────────────────────────────

    def test_nothing_is_published_until_enough_people_have_sent(self):
        self.senders(PULSE_MIN_VOICES - 1)
        self.assertEqual(self.pulse()['values'], [])

    def test_one_enthusiast_sending_many_is_still_one_voice(self):
        """Counted in PEOPLE, not rows -- eight nominations is one opinion."""
        for i in range(8):
            self.row(self.me, self.folk[i + 1], ['unity'])
        self.assertEqual(self.pulse()['nominations'], 8)
        self.assertEqual(self.pulse()['values'], [])

    def test_it_appears_once_the_floor_is_reached(self):
        self.senders(PULSE_MIN_VOICES)
        self.assertEqual(len(self.pulse()['values']), 8)

    def test_it_is_all_eight_or_none_never_a_partial_board(self):
        """A missing value would read as having no mentions."""
        self.senders(PULSE_MIN_VOICES)
        vals = self.pulse()['values']
        self.assertEqual(len(vals), 8)
        self.assertEqual(sum(1 for v in vals if v['share'] == 0), 7)

    # ── the denominator ───────────────────────────────────────────────────

    def test_the_share_is_of_nominations_not_of_people(self):
        self.senders(PULSE_MIN_VOICES, values=('unity',))
        p = self.pulse()
        self.assertEqual(p['nominations'], PULSE_MIN_VOICES)
        unity = [v for v in p['values'] if v['key'] == 'unity'][0]
        self.assertEqual(unity['picks'], PULSE_MIN_VOICES)
        self.assertEqual(unity['share'], 100)

    def test_the_shares_are_allowed_to_exceed_a_hundred_together(self):
        """Every card ticks up to MAX_VALUES, so these are not parts of one
        whole -- which is why the page draws bars and never a pie."""
        self.senders(PULSE_MIN_VOICES, values=('unity', 'passion', 'integrity'))
        total = sum(v['share'] for v in self.pulse()['values'])
        self.assertEqual(total, 300)

    def test_a_value_ticked_twice_on_one_card_counts_once(self):
        self.senders(PULSE_MIN_VOICES - 1)
        self.row(self.folk[PULSE_MIN_VOICES - 1], self.folk[-1], ['unity', 'unity'])
        unity = [v for v in self.pulse()['values'] if v['key'] == 'unity'][0]
        self.assertEqual(unity['picks'], PULSE_MIN_VOICES)

    def test_an_unknown_value_key_is_ignored_not_listed(self):
        self.senders(PULSE_MIN_VOICES - 1)
        self.row(self.folk[PULSE_MIN_VOICES - 1], self.folk[-1], ['unity', 'not-a-value'])
        keys = [v['key'] for v in self.pulse()['values']]
        self.assertEqual(len(keys), 8)
        self.assertNotIn('not-a-value', keys)

    # ── the order ─────────────────────────────────────────────────────────

    def test_the_most_mentioned_is_first_and_carries_rank_one(self):
        self.senders(PULSE_MIN_VOICES, values=('passion',))
        self.row(self.folk[0], self.folk[-2], ['unity'])
        vals = self.pulse()['values']
        self.assertEqual(vals[0]['key'], 'passion')
        self.assertEqual(vals[0]['rank'], 1)
        self.assertEqual([v['rank'] for v in vals], list(range(1, 9)))

    def test_everybody_sees_it_without_the_results_grant(self):
        self.assertNotIn('nominations-results', self.me.app_access or [])
        self.senders(PULSE_MIN_VOICES)
        self.assertEqual(len(self.pulse()['values']), 8)

    def test_it_names_no_person(self):
        self.senders(PULSE_MIN_VOICES)
        blob = str(self.pulse()['values'])
        for u in self.folk:
            self.assertNotIn(u.name, blob)

