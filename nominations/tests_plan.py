"""The launch plan's asks, and the SECOND step.

From "UPLIFT Stars 2026 - Action Plan & Launch Kit": several colleagues, one
line on what each did, a resolution for the year ahead, and Sales / Head
Office / Plant Stars beside the value winners. The ceiling itself is
`MAX_NOMINEES` and has moved twice -- never write the number in a test.

The resolution is its own step now, not a field on the nomination form --
offered only once the nominations are in, answered yes or no, sent once of
its own, and won by somebody the town hall names rather than anything this
app can count.
"""
from django.test import TestCase

from accounts.models import AppKey, PortalSession, PortalUser

from .models import MAX_RESOLUTION, Nomination, Resolution, ResolutionAward
from .views import star_group, this_month

BASE = '/api/nominations'


class Base(TestCase):
    def setUp(self):
        self.me = PortalUser.objects.create(employee_code='SL001', email='me@example.com', name='Me')
        self.hr = PortalUser.objects.create(employee_code='HO001', email='hr@example.com', name='HR',
                                            app_access=[AppKey.NOMINATIONS_RESULTS.value])
        self.p = [PortalUser.objects.create(employee_code=f'E{i}', email=f'p{i}@example.com',
                                            name=f'Person {i}', department='Sales')
                  for i in range(1, 13)]
        self.month = this_month()

    def auth(self, u):
        return {'HTTP_AUTHORIZATION': f'Bearer {PortalSession.start(u)}'}

    def send(self, rows, user=None, **extra):
        # A resolution is required to send, so one is supplied unless the test
        # says otherwise -- see the note on the other two helpers.
        body = {'nominations': rows, 'resolution': 'A promise for the year.', **extra}
        return self.client.put(f'{BASE}/me/', body,
                               content_type='application/json', **self.auth(user or self.me))

    def pick(self, n, values=('unity',)):
        return [{'id': u.id, 'values': list(values)} for u in self.p[:n]]


class ReasonTests(Base):
    """'Add one line on what they did.'"""

    def test_a_reason_is_saved_against_the_right_colleague(self):
        rows = self.pick(2)
        rows[0]['reason'] = 'Stayed back to clear the Diwali despatch.'
        self.assertEqual(self.send(rows).status_code, 200)
        n = Nomination.objects.get(nominator=self.me, nominee=self.p[0])
        self.assertEqual(n.reason, 'Stayed back to clear the Diwali despatch.')
        self.assertEqual(Nomination.objects.get(nominator=self.me, nominee=self.p[1]).reason, '')

    def test_it_is_optional(self):
        """A nomination with no reason is still a nomination -- refusing one
        would cost more nominations than the reasons are worth."""
        self.assertEqual(self.send(self.pick(2)).status_code, 200)
        self.assertEqual(Nomination.objects.filter(nominator=self.me).count(), 2)

    def test_an_over_long_reason_is_cut_rather_than_refused(self):
        rows = self.pick(2)
        rows[0]['reason'] = 'x' * 900
        self.assertEqual(self.send(rows).status_code, 200)
        self.assertEqual(len(Nomination.objects.get(nominee=self.p[0]).reason), 300)

    def test_the_form_reads_the_reason_back(self):
        rows = self.pick(2)
        rows[0]['reason'] = 'Fixed the line at 2am.'
        self.send(rows)
        body = self.client.get(f'{BASE}/me/', **self.auth(self.me)).json()
        self.assertEqual(body['nominations'][0]['reason'], 'Fixed the line at 2am.')

    def test_the_reason_is_not_published_with_an_announced_round(self):
        """It names a colleague and says what they did, in the nominator's
        own words. It rides with `by`, which an employee never sees."""
        from django.utils import timezone

        from .models import Cycle
        rows = self.pick(2)
        rows[0]['reason'] = 'Private praise.'
        self.send(rows)
        Cycle.objects.create(month=self.month, announced_at=timezone.now())

        grant = self.client.get(f'{BASE}/results/', **self.auth(self.hr)).json()
        self.assertIn('Private praise.', str(grant['rows']))

        # The employee reading the announced round gets the counts and the
        # winners, and no reason anywhere in the payload.
        public = self.client.get(f'{BASE}/results/', **self.auth(self.p[5])).json()
        self.assertNotIn('Private praise.', str(public))


class ResolutionStepTests(Base):
    """The SECOND step: a separate activity, its own send, its own winner."""

    def step(self, body, user=None):
        return self.client.put(f'{BASE}/resolution/', body,
                               content_type='application/json', **self.auth(user or self.me))

    def others(self, who, n=2):
        """Colleagues for `who` to nominate, never `who` themselves -- a test
        about step 2 must not fail on a self-nomination in step 1."""
        return [{'id': u.id, 'values': ['unity']} for u in self.p if u.pk != who.pk][:n]

    def block(self, user=None):
        return self.client.get(f'{BASE}/resolution/',
                               **self.auth(user or self.me)).json()['resolution']

    # --- the order of the two steps

    def test_it_is_refused_until_the_nominations_are_in(self):
        """'This is first step. After this ... then the resolution will be
        2nd step.' The server is what makes that an order rather than a
        sequence the page happens to render."""
        r = self.step({'join': True, 'text': 'Walk 10,000 steps a day.'})
        self.assertEqual(r.status_code, 400)
        self.assertIn('first', r.json()['error'])
        self.assertFalse(Resolution.objects.exists())

    def test_the_form_says_it_is_not_offered_yet(self):
        self.assertFalse(self.block()['eligible'])
        self.send(self.pick(2))
        self.assertTrue(self.block()['eligible'])

    def test_nominating_no_longer_asks_for_one(self):
        """Step 1 does not take a resolution any more -- it is step 2."""
        self.assertEqual(self.send(self.pick(2)).status_code, 200)
        self.assertFalse(Resolution.objects.filter(user=self.me).exists())

    def test_a_resolution_key_on_step_one_is_ignored_not_refused(self):
        """An older bundle still nominates instead of being told off for a
        field that used to be required."""
        r = self.send(self.pick(2), resolution='Left over from the old form.')
        self.assertEqual(r.status_code, 200)
        self.assertFalse(Resolution.objects.filter(user=self.me).exists())

    # --- the yes/no question

    def test_it_asks_before_it_takes_one(self):
        self.send(self.pick(2))
        b = self.block()
        self.assertTrue(b['eligible'])
        self.assertFalse(b['answered'])          # so the page asks
        self.assertFalse(b['locked'])

    def test_saying_no_is_recorded_so_the_page_stops_asking(self):
        self.send(self.pick(2))
        self.assertEqual(self.step({'join': False}).status_code, 200)
        b = self.block()
        self.assertTrue(b['answered'])
        self.assertFalse(b['joined'])
        self.assertFalse(b['locked'])            # a no is not a one-way door
        r = Resolution.objects.get(user=self.me)
        self.assertFalse(r.joined)
        self.assertEqual(r.text, '')
        self.assertEqual(r.user_code, 'SL001')   # snapshotted either way

    def test_somebody_who_said_no_may_change_their_mind(self):
        """Declining is an answer, not a door. Taking one is the door."""
        self.send(self.pick(2))
        self.step({'join': False})
        self.assertEqual(self.step({'join': True, 'text': 'Thought better of it.'}).status_code, 200)
        self.assertEqual(Resolution.objects.get(user=self.me).text, 'Thought better of it.')
        self.assertTrue(self.block()['locked'])

    def test_the_answer_has_to_be_yes_or_no(self):
        self.send(self.pick(2))
        for bad in (None, 'yes', 1, [], {}):
            self.assertEqual(self.step({'join': bad}).status_code, 400, bad)
        self.assertFalse(Resolution.objects.exists())

    # --- saying yes

    def test_yes_with_nothing_written_is_refused_and_costs_nothing(self):
        """'If he says yes ... he will write and submit it.' So a yes needs
        words -- refused before anything is stored, with the question still
        open when the page comes back."""
        self.send(self.pick(2))
        for blank in ('', '   \n ', None):
            self.assertEqual(self.step({'join': True, 'text': blank}).status_code, 400, blank)
        self.assertFalse(Resolution.objects.exists())
        self.assertFalse(self.block()['answered'])
        self.assertEqual(self.step({'join': True, 'text': 'Now it is written.'}).status_code, 200)

    def test_it_is_saved_and_read_back(self):
        self.send(self.pick(2))
        self.step({'join': True, 'text': 'Close every complaint the same week.'})
        r = Resolution.objects.get(month=self.month, user=self.me)
        self.assertEqual(r.text, 'Close every complaint the same week.')
        self.assertTrue(r.joined)
        self.assertTrue(r.took_one)
        self.assertEqual(self.block()['text'], 'Close every complaint the same week.')

    def test_it_is_also_on_step_ones_form(self):
        """One shape, one reader -- `me/` carries the same block so the page
        can offer step 2 the moment step 1 locks."""
        self.send(self.pick(2))
        self.step({'join': True, 'text': 'Mine.'})
        body = self.client.get(f'{BASE}/me/', **self.auth(self.me)).json()
        self.assertEqual(body['resolution']['text'], 'Mine.')
        self.assertTrue(body['resolution']['locked'])

    def test_sent_once(self):
        self.send(self.pick(2))
        self.step({'join': True, 'text': 'First and only.'})
        r = self.step({'join': True, 'text': 'A second thought.'})
        self.assertEqual(r.status_code, 400)
        self.assertIn('already sent', r.json()['error'])
        self.assertEqual(Resolution.objects.get(user=self.me).text, 'First and only.')

    def test_a_sent_resolution_cannot_be_withdrawn_either(self):
        self.send(self.pick(2))
        self.step({'join': True, 'text': 'Mine.'})
        self.assertEqual(self.step({'join': False}).status_code, 400)
        self.assertTrue(Resolution.objects.get(user=self.me).took_one)

    def test_too_long_is_refused_before_anything_is_written(self):
        self.send(self.pick(2))
        self.assertEqual(self.step({'join': True, 'text': 'x' * (MAX_RESOLUTION + 1)}).status_code, 400)
        self.assertFalse(Resolution.objects.exists())
        self.assertEqual(self.step({'join': True, 'text': 'Short one'}).status_code, 200)

    def test_text_that_is_not_text_is_refused(self):
        self.send(self.pick(2))
        for bad in (['x'], {'a': 1}, 999, True):
            self.assertEqual(self.step({'join': True, 'text': bad}).status_code, 400, bad)
        self.assertFalse(Resolution.objects.exists())

    def test_the_window_is_enforced_here_too(self):
        from datetime import timedelta

        from django.utils import timezone

        from .models import Cycle
        self.send(self.pick(2))
        y = timezone.localdate() - timedelta(days=1)
        Cycle.objects.create(month=self.month, opens_on=y - timedelta(days=5), closes_on=y)
        self.assertEqual(self.step({'join': True, 'text': 'Too late.'}).status_code, 400)

    # --- what the rest of the app sees

    def test_clearing_a_send_leaves_the_resolution_alone(self):
        """It is their own promise and its own step, not a nomination."""
        self.send(self.pick(2))
        self.step({'join': True, 'text': 'Mine'})
        Nomination.objects.filter(nominator=self.me).delete()
        self.assertTrue(Resolution.objects.filter(user=self.me).exists())

    def test_resolutions_reach_the_grant_and_not_an_employee(self):
        self.send(self.pick(2))
        self.step({'join': True, 'text': 'Private promise.'})
        grant = self.client.get(f'{BASE}/results/', **self.auth(self.hr)).json()
        self.assertEqual([r['text'] for r in grant['resolutionStep']['people']], ['Private promise.'])
        self.assertEqual(grant['resolutionStep']['counts'],
                         {'answered': 1, 'took': 1, 'declined': 0})

    def test_participation_counts_the_three_states_apart(self):
        self.send(self.pick(2))
        self.step({'join': True, 'text': 'Mine'})
        self.assertEqual(self.send(self.others(self.p[0]), user=self.p[0]).status_code, 200)
        self.assertEqual(self.step({'join': False}, user=self.p[0]).status_code, 200)
        # self.p[1] nominates and never answers
        self.assertEqual(self.send(self.others(self.p[1]), user=self.p[1]).status_code, 200)

        c = self.client.get(f'{BASE}/participation/', **self.auth(self.hr)).json()['counts']
        self.assertEqual(c['resolutions'], 1)          # took one
        self.assertEqual(c['resolutionDeclined'], 1)   # said no
        self.assertEqual(c['resolutionAnswered'], 2)   # answered either way


class ResolutionAwardTests(Base):
    """The second step's winner: recorded by people, never counted."""

    def setUp(self):
        super().setUp()
        self.boss = PortalUser.objects.create(employee_code='HO999', email='boss@example.com',
                                              name='Boss', is_superadmin=True)
        self.send(self.pick(2))
        self.client.put(f'{BASE}/resolution/', {'join': True, 'text': 'Walk every morning.'},
                        content_type='application/json', **self.auth(self.me))

    def award(self, user=None, **body):
        return self.client.post(f'{BASE}/cycles/award/', {'month': self.month, **body},
                                content_type='application/json', **self.auth(user or self.boss))

    def test_a_superadmin_records_it(self):
        r = self.award(personId=self.me.id, note='Did it every single day.')
        self.assertEqual(r.status_code, 200)
        a = ResolutionAward.objects.get(month=self.month, user=self.me)
        self.assertEqual(a.note, 'Did it every single day.')
        self.assertEqual(a.decided_by_name, 'Boss')
        # The promise is snapshotted, because the award is read out
        self.assertEqual(a.resolution_text, 'Walk every morning.')

    def test_nobody_else_can(self):
        for u in (self.me, self.hr):          # hr holds the results grant
            self.assertIn(self.award(user=u, personId=self.me.id).status_code, (403, 401))
        self.assertFalse(ResolutionAward.objects.exists())

    def test_it_cannot_go_to_somebody_who_took_none(self):
        """A winner with no resolution under their name is the one thing the
        board exists to show."""
        r = self.award(personId=self.p[3].id)
        self.assertEqual(r.status_code, 400)
        self.assertFalse(ResolutionAward.objects.exists())

    def test_it_can_be_taken_back(self):
        self.award(personId=self.me.id)
        self.assertEqual(self.award(personId=self.me.id, remove=True).status_code, 200)
        self.assertFalse(ResolutionAward.objects.exists())

    def test_the_same_person_cannot_be_awarded_twice(self):
        self.award(personId=self.me.id, note='One')
        self.award(personId=self.me.id, note='Two')
        self.assertEqual(ResolutionAward.objects.filter(month=self.month, user=self.me).count(), 1)
        self.assertEqual(ResolutionAward.objects.get(user=self.me).note, 'Two')

    def test_it_may_be_recorded_after_the_round_is_announced(self):
        """The town hall is in March, months after the counts were published
        -- refusing it then would make the award unrecordable."""
        from django.utils import timezone

        from .models import Cycle
        Cycle.objects.create(month=self.month, announced_at=timezone.now())
        self.assertEqual(self.award(personId=self.me.id).status_code, 200)

    def test_an_employee_reading_an_announced_round_sees_the_WINNER_only(self):
        """Being named is the announcement; forty other promises are not."""
        from django.utils import timezone

        from .models import Cycle
        # Somebody else really does take one, so the withholding below is
        # proved rather than trivially true on an empty list.
        other = [{'id': u.id, 'values': ['unity']} for u in self.p if u.pk != self.p[0].pk][:2]
        self.assertEqual(self.client.put(f'{BASE}/me/', {'nominations': other},
                                         content_type='application/json',
                                         **self.auth(self.p[0])).status_code, 200)
        self.assertEqual(self.client.put(
            f'{BASE}/resolution/', {'join': True, 'text': 'Somebody elses promise.'},
            content_type='application/json', **self.auth(self.p[0])).status_code, 200)
        self.award(personId=self.me.id, note='Deserved it.')
        Cycle.objects.create(month=self.month, announced_at=timezone.now())

        pub = self.client.get(f'{BASE}/results/', **self.auth(self.p[5])).json()['resolutionStep']
        self.assertEqual([a['name'] for a in pub['awards']], ['Me'])
        self.assertEqual(pub['awards'][0]['text'], 'Walk every morning.')
        self.assertEqual(pub['people'], [])                       # everybody else's: withheld
        self.assertNotIn('Somebody elses promise.', str(pub))

    def test_undecided_says_so_rather_than_drawing_an_empty_board(self):
        step = self.client.get(f'{BASE}/results/', **self.auth(self.hr)).json()['resolutionStep']
        self.assertFalse(step['decided'])
        self.award(personId=self.me.id)
        step = self.client.get(f'{BASE}/results/', **self.auth(self.hr)).json()['resolutionStep']
        self.assertTrue(step['decided'])

class MalformedBodyTests(Base):
    """What the server does with a body no page of ours would ever send.

    The page is not the authority and a malformed request is a refusal, not a
    crash and not a Python repr stored as somebody's promise.
    """

    def test_a_row_that_is_not_an_object_is_refused_not_a_500(self):
        for bad in ('abc', 7, 1.5, True, ['nested']):
            r = self.send([bad, {'id': self.p[1].id, 'values': ['unity']}])
            self.assertEqual(r.status_code, 400, bad)
        self.assertFalse(Nomination.objects.filter(nominator=self.me).exists())

    def test_a_reason_that_is_not_text_is_dropped_not_stringified(self):
        """`str(v)` stored a JSON list as the characters ['a', 'b'] -- in a
        field that gets read out at the review and exported to Excel."""
        rows = self.pick(2)
        rows[0]['reason'] = ['a', 'b']
        self.assertEqual(self.send(rows).status_code, 200)
        self.assertEqual(Nomination.objects.get(nominee=self.p[0]).reason, '')

    # The resolution's own type check lives with step 2, in
    # ResolutionStepTests.test_text_that_is_not_text_is_refused -- it is not
    # a field on this form any more.


class StarTests(Base):
    """'Winners: Sales, Head Office and Plant Stars.'"""

    def test_the_group_comes_from_the_employee_code(self):
        self.assertEqual(star_group('SL0421'), 'sales')
        self.assertEqual(star_group('HO0032'), 'ho')
        self.assertEqual(star_group('NA0004'), 'ho')      # head office too
        self.assertEqual(star_group('RK00197'), 'plant')
        self.assertEqual(star_group('C002548'), 'plant')

    def test_anything_unrecognised_lands_in_plant_not_nowhere(self):
        """Plant is the remainder on purpose -- the roster carries codes the
        portal has never seen, and nobody may fall out of every Star."""
        for code in ('', None, 'ZZ9', '7', 'weird'):
            self.assertEqual(star_group(code), 'plant')

    def test_all_three_always_render_even_with_nobody_in_them(self):
        self.send(self.pick(2))
        stars = self.client.get(f'{BASE}/results/', **self.auth(self.hr)).json()['stars']
        self.assertEqual([g['group']['key'] for g in stars], ['sales', 'ho', 'plant'])

    def test_the_winner_of_each_group_is_its_most_nominated(self):
        sales = PortalUser.objects.create(employee_code='SL900', email='s@x.com', name='Sales Person')
        ho = PortalUser.objects.create(employee_code='HO900', email='h@x.com', name='HO Person')
        plant = PortalUser.objects.create(employee_code='RK900', email='r@x.com', name='Plant Person')
        for u in (self.p[0], self.p[1], self.p[2]):
            self.send([{'id': sales.id, 'values': ['unity']},
                       {'id': ho.id, 'values': ['unity']},
                       {'id': plant.id, 'values': ['unity']}], user=u)
        stars = {g['group']['key']: g for g in
                 self.client.get(f'{BASE}/results/', **self.auth(self.hr)).json()['stars']}
        self.assertEqual(stars['sales']['people'][0]['person']['name'], 'Sales Person')
        self.assertEqual(stars['ho']['people'][0]['person']['name'], 'HO Person')
        self.assertEqual(stars['plant']['people'][0]['person']['name'], 'Plant Person')
        self.assertEqual(stars['sales']['top'], 3)

    def test_a_tie_lists_everybody_tied(self):
        a = PortalUser.objects.create(employee_code='SL901', email='a@x.com', name='A')
        b = PortalUser.objects.create(employee_code='SL902', email='b@x.com', name='B')
        self.send([{'id': a.id, 'values': ['unity']},
                   {'id': b.id, 'values': ['unity']}], user=self.p[0])
        sales = [g for g in self.client.get(f'{BASE}/results/', **self.auth(self.hr)).json()['stars']
                 if g['group']['key'] == 'sales'][0]
        self.assertTrue(sales['tied'])
        self.assertEqual(sorted(p['person']['name'] for p in sales['people']), ['A', 'B'])

    def test_an_employee_reading_an_announced_round_still_gets_the_stars(self):
        """They are the announcement -- unlike the reasons and resolutions."""
        from .models import Cycle
        from django.utils import timezone
        self.send(self.pick(2))
        Cycle.objects.create(month=self.month, announced_at=timezone.now())
        body = self.client.get(f'{BASE}/results/', **self.auth(self.p[5])).json()
        self.assertEqual(len(body['stars']), 3)
        self.assertEqual(body['resolutions'], [])
        self.assertNotIn('by', body['rows'][0])
