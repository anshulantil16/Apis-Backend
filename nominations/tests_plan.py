"""The four things the launch plan asks for that the first build did not do.

From "APIS UPLIFT Stars 2026 - Action Plan & Launch Kit": up to ten
colleagues, one line on what each did, a resolution for the year ahead, and
Sales / Head Office / Plant Stars beside the value winners.
"""
from django.test import TestCase

from accounts.models import AppKey, PortalSession, PortalUser

from .models import MAX_RESOLUTION, Nomination, Resolution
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


class ResolutionTests(Base):
    """'Everyone participating also takes one resolution.'"""

    def test_it_is_saved_with_the_nominations(self):
        self.assertEqual(self.send(self.pick(2), resolution='Walk 10,000 steps a day.').status_code, 200)
        r = Resolution.objects.get(month=self.month, user=self.me)
        self.assertEqual(r.text, 'Walk 10,000 steps a day.')
        self.assertEqual(r.user_code, 'SL001')      # snapshotted, like the nominations

    def test_it_is_required_and_nothing_is_written_without_one(self):
        """By request. The resolution is half of what the plan asks of a
        participant, and an optional box at the foot of a long form is one
        most people scroll past -- nominating is the lever that gets the
        promise written.

        Checked before the save, like the length, so a forgotten resolution
        cannot cost somebody their one irreversible send."""
        r = self.send(self.pick(2), resolution='')
        self.assertEqual(r.status_code, 400)
        self.assertFalse(Nomination.objects.filter(nominator=self.me).exists())
        self.assertFalse(Resolution.objects.filter(user=self.me).exists())
        # ...and they can still send, because a refusal never uses up the go.
        self.assertEqual(self.send(self.pick(2), resolution='Mine').status_code, 200)

    def test_whitespace_is_not_a_resolution(self):
        self.assertEqual(self.send(self.pick(2), resolution='   \n  ').status_code, 400)

    def test_a_missing_field_is_refused_the_same_way(self):
        """An older page that does not send the key at all must not slip
        through -- the server is the authority, not the form."""
        r = self.client.put(f'{BASE}/me/', {'nominations': self.pick(2)},
                            content_type='application/json', **self.auth(self.me))
        self.assertEqual(r.status_code, 400)
        self.assertFalse(Nomination.objects.filter(nominator=self.me).exists())

    def test_one_per_person_per_round(self):
        self.send(self.pick(2), resolution='First')
        Resolution.objects.update_or_create(month=self.month, user=self.me,
                                            defaults={'text': 'Second'})
        self.assertEqual(Resolution.objects.filter(month=self.month, user=self.me).count(), 1)

    def test_too_long_is_refused_before_anything_is_written(self):
        """A resolution nobody can store must not cost somebody their one send."""
        r = self.send(self.pick(2), resolution='x' * (MAX_RESOLUTION + 1))
        self.assertEqual(r.status_code, 400)
        self.assertFalse(Nomination.objects.filter(nominator=self.me).exists())
        self.assertEqual(self.send(self.pick(2), resolution='Short one').status_code, 200)

    def test_the_form_reads_it_back(self):
        self.send(self.pick(2), resolution='Learn Power BI.')
        body = self.client.get(f'{BASE}/me/', **self.auth(self.me)).json()
        self.assertEqual(body['resolution'], 'Learn Power BI.')

    def test_clearing_a_send_leaves_the_resolution_alone(self):
        """It is their own promise, not a nomination about a colleague."""
        self.send(self.pick(2), resolution='Mine')
        Nomination.objects.filter(nominator=self.me).delete()
        self.assertTrue(Resolution.objects.filter(user=self.me).exists())

    def test_resolutions_reach_the_grant_and_not_an_employee(self):
        self.send(self.pick(2), resolution='Private promise.')
        grant = self.client.get(f'{BASE}/results/', **self.auth(self.hr)).json()
        self.assertEqual([r['text'] for r in grant['resolutions']], ['Private promise.'])

    def test_participation_counts_them(self):
        self.send(self.pick(2), resolution='Mine')
        body = self.client.get(f'{BASE}/participation/', **self.auth(self.hr)).json()
        self.assertEqual(body['counts']['resolutions'], 1)
        mine = [p for p in body['people'] if p['id'] == self.me.id][0]
        self.assertEqual(mine['resolution'], 'Mine')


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

    def test_a_resolution_that_is_not_text_is_refused(self):
        """Dropped to '' by `_text`, which the required check then refuses --
        rather than storing "['x']" or "True" as their promise."""
        for bad in (['x'], {'a': 1}, 999, True):
            r = self.send(self.pick(2), resolution=bad)
            self.assertEqual(r.status_code, 400, bad)
        self.assertFalse(Resolution.objects.filter(user=self.me).exists())
        self.assertFalse(Nomination.objects.filter(nominator=self.me).exists())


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
