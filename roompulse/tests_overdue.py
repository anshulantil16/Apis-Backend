"""Requests not done in 2 working days, shown one step above the handler:

  HO IT with Kunal -> Devender;  other HO IT, HO admin, bookings -> Pankaj;
  Plant IT and Plant admin -> Praveen.
"""
from datetime import datetime, timedelta
from unittest import mock

from django.test import TestCase
from django.utils import timezone

from accounts.models import PortalUser

from config.tz import IST

from .models import AdminUser, BookingRequest, ResourceRequest, Room, SupportTicket
from .overdue import escalation_problems, same_person, working_time
from .tests import API, EMPLOYEE, auth

PANKAJ = 'pankaj.t@apisindia.com'
DEVENDER = 'devender.k@apisindia.com'
KUNAL = 'kunal.p@apisindia.com'
RAVI = 'ravi.s@apisindia.com'
KANCHAN = 'kanchan.j@apisindia.com'
AMANDEEP = 'amandeep@apisindia.com'
PRAVEEN = 'praveen.s@apisindia.com'


def at(y, m, d, h=10):
    return datetime(y, m, d, h, tzinfo=IST)


class WorkingTime(TestCase):
    def test_sundays_do_not_count(self):
        # Sat 10:00 -> Mon 10:00 is one working day, not two.
        self.assertEqual(working_time(at(2026, 12, 5), at(2026, 12, 7)), timedelta(days=1))

    def test_weekdays_count_in_full(self):
        self.assertEqual(working_time(at(2026, 12, 1), at(2026, 12, 3)), timedelta(days=2))

    def test_names(self):
        self.assertTrue(same_person('Devender Kumar Singh', 'Devender Kumar'))
        self.assertFalse(same_person('Ravi Sharma', 'Praveen Sharma'))
        self.assertFalse(same_person('', 'Pankaj Tripathi'))


class Overdue(TestCase):
    def setUp(self):
        for email, name, scope, loc in (
                (PANKAJ, 'Pankaj Tripathi', 'admin', 'ho'),
                (DEVENDER, 'Devender Kumar', 'it_support', 'ho'),
                (KUNAL, 'Kunal Parewa', 'it_support', 'ho'),
                (RAVI, 'Ravi Sharma', 'it_support', 'plant'),
                (KANCHAN, 'Kanchan Juneja', 'admin', 'ho'),
                (AMANDEEP, 'Amandeep', 'admin', 'plant'),
                (PRAVEEN, 'Praveen Sharma', 'admin', 'plant')):
            AdminUser.objects.create(email=email, name=name, scope=scope, location=loc)
        self.room = Room.objects.create(name='Board Room', capacity=10)
        self.now = at(2026, 12, 4, 12)          # a Friday
        self.old = at(2026, 12, 1)              # 3 working days before

    def make(self, model, handler, raised=None, **extra):
        obj = model.objects.create(requested_by_name='Priya', requested_by_email=EMPLOYEE,
                                   assigned_to_email=handler, **extra)
        model.objects.filter(pk=obj.pk).update(created_at=raised or self.old)
        return obj

    def ticket(self, handler, location='ho', raised=None, status='pending'):
        return self.make(SupportTicket, handler, raised, subject='Laptop will not boot',
                         location=location, status=status)

    def ask(self, handler, location='ho', status='pending'):
        return self.make(ResourceRequest, handler, item_name='Chair', location=location, status=status)

    def get(self, email):
        with mock.patch('roompulse.overdue.timezone.now', return_value=self.now):
            r = self.client.get(f'{API}/overdue/', **auth(email))
        self.assertEqual(r.status_code, 200)
        return [(i['kind'], i['id']) for i in r.json()['items']]

    def test_kunals_ho_ticket_goes_to_devender_only(self):
        t = self.ticket(KUNAL)
        self.assertEqual(self.get(DEVENDER), [('ticket', t.id)])
        self.assertEqual(self.get(PANKAJ), [])
        self.assertEqual(self.get(KUNAL), [])

    def test_devenders_ho_ticket_goes_to_pankaj(self):
        t = self.ticket(DEVENDER)
        self.assertEqual(self.get(PANKAJ), [('ticket', t.id)])
        self.assertEqual(self.get(DEVENDER), [])

    def test_ho_admin_and_bookings_go_to_pankaj(self):
        a = self.ask(KANCHAN, status='approved')
        b = self.make(BookingRequest, KANCHAN, room=self.room, date=at(2026, 12, 20).date(),
                      start_time='14:00', end_time='15:00', status='pending')
        self.assertEqual(sorted(self.get(PANKAJ)), sorted([('resource', a.id), ('booking', b.id)]))
        self.assertEqual(self.get(KANCHAN), [])

    def test_plant_it_and_plant_admin_go_to_praveen(self):
        t = self.ticket(RAVI, location='plant')
        a = self.ask(AMANDEEP, location='plant')
        self.assertEqual(sorted(self.get(PRAVEEN)), sorted([('ticket', t.id), ('resource', a.id)]))
        self.assertEqual(self.get(PANKAJ), [])

    def test_anybody_not_named_tells_nobody(self):
        other = 'someone.it@apisindia.com'
        AdminUser.objects.create(email=other, name='Someone Else', scope='it_support', location='ho')
        self.ticket(other)
        for who in (PANKAJ, DEVENDER, PRAVEEN):
            self.assertEqual(self.get(who), [])

    def test_nobody_is_told_about_their_own(self):
        self.ask(PRAVEEN, location='plant')
        self.assertEqual(self.get(PRAVEEN), [])

    def test_the_sunday_is_skipped(self):
        # Raised Sat 5 Dec 12:00; by Tue 8 Dec 11:00 just under 2 working days.
        self.ticket(DEVENDER, raised=at(2026, 12, 5, 12))
        self.now = at(2026, 12, 8, 11)
        self.assertEqual(self.get(PANKAJ), [])
        self.now = at(2026, 12, 8, 13)
        self.assertEqual(len(self.get(PANKAJ)), 1)

    def test_a_new_one_is_not_overdue_yet(self):
        self.ticket(DEVENDER, raised=at(2026, 12, 3, 11))
        self.assertEqual(self.get(PANKAJ), [])

    def test_done_ones_and_ones_without_a_location_drop_off(self):
        self.ticket(DEVENDER, status='closed')
        self.ticket(DEVENDER, status='cancelled')
        self.ticket(DEVENDER, location='')
        self.ask(KANCHAN, status='fulfilled')
        self.assertEqual(self.get(PANKAJ), [])

    def test_it_keeps_showing_until_it_is_resolved(self):
        t = self.ticket(DEVENDER)
        self.assertEqual(len(self.get(PANKAJ)), 1)
        self.assertEqual(len(self.get(PANKAJ)), 1)
        SupportTicket.objects.filter(pk=t.pk).update(status='closed')
        self.assertEqual(self.get(PANKAJ), [])

    def test_the_person_who_raised_it_sees_nothing(self):
        self.ticket(DEVENDER)
        self.assertEqual(self.get(EMPLOYEE), [])

    def test_signed_out_is_refused(self):
        self.assertEqual(self.client.get(f'{API}/overdue/').status_code, 401)

    # ── "Got it" ends it for good ──────────────────────────────────────────
    def ack(self, email, items):
        with mock.patch('roompulse.overdue.timezone.now', return_value=self.now):
            r = self.client.post(f'{API}/overdue/ack/', {'items': items},
                                 content_type='application/json', **auth(email))
        self.assertEqual(r.status_code, 200)
        return r.json()['acknowledged']

    def test_got_it_stops_that_request_for_good(self):
        b = self.make(BookingRequest, KANCHAN, room=self.room, date=at(2026, 12, 20).date(),
                      start_time='14:00', end_time='15:00', status='pending')
        self.assertEqual(self.get(PANKAJ), [('booking', b.id)])
        self.assertEqual(self.ack(PANKAJ, [{'kind': 'booking', 'id': b.id}]), 1)
        self.assertEqual(self.get(PANKAJ), [])
        self.now += timedelta(days=5)                     # still unresolved days later
        self.assertEqual(self.get(PANKAJ), [])
        self.assertEqual(self.ack(PANKAJ, [{'kind': 'booking', 'id': b.id}]), 0)   # twice is harmless

    def test_got_it_on_one_leaves_a_newer_one_alerting(self):
        t1 = self.ticket(DEVENDER)
        self.ack(PANKAJ, [{'kind': 'ticket', 'id': t1.id}])
        t2 = self.ticket(DEVENDER)
        self.assertEqual(self.get(PANKAJ), [('ticket', t2.id)])

    def test_one_persons_got_it_silences_nobody_else(self):
        t = self.ticket(KUNAL)
        # Pankaj is not told about Kunal's ticket, so his "Got it" records nothing...
        self.assertEqual(self.ack(PANKAJ, [{'kind': 'ticket', 'id': t.id}]), 0)
        # ...and Devender, whose alert it is, still gets it.
        self.assertEqual(self.get(DEVENDER), [('ticket', t.id)])

    def test_got_it_ignores_junk(self):
        self.assertEqual(self.ack(PANKAJ, [{'kind': 'ticket', 'id': 'x'}, 'nonsense', {}]), 0)

    def test_got_it_signed_out_is_refused(self):
        r = self.client.post(f'{API}/overdue/ack/', {'items': []}, content_type='application/json')
        self.assertEqual(r.status_code, 401)

    def test_a_second_person_of_the_same_name_is_told_NOTHING(self):
        """The live directory holds both "PRAVEEN SHARMA" and "Praveen Kumar
        Sharma" — two people. Names are matched loosely on purpose, to cope
        with a middle name in HRMS, so the roster's "Praveen Sharma" matches
        them both. Showing one of them the other's requests is the failure
        that does not look like one, so an ambiguous rung tells nobody.
        """
        other = 'praveen.ks@apisindia.com'
        PortalUser.objects.create(email=other, employee_code='PK1',
                                  name='Praveen Kumar Sharma')
        self.ticket(RAVI, location='plant')
        self.assertEqual(self.get(other), [], 'the other Praveen must see nothing')
        self.assertEqual(self.get(PRAVEEN), [],
                         'and it fails closed: neither of them is guessed at')

    def test_one_person_spelt_two_ways_is_still_one_person(self):
        """The same safeguard must not fire on one person written twice —
        roster "Praveen Sharma", directory "PRAVEEN  SHARMA", one address."""
        PortalUser.objects.create(email=PRAVEEN, employee_code='P1',
                                  name='PRAVEEN  SHARMA')
        t = self.ticket(RAVI, location='plant')
        self.assertEqual(self.get(PRAVEEN), [('ticket', t.id)])


class EscalationSetup(TestCase):
    """A rung nobody answers to is reported, because it fails in silence:
    the request just sits there and the person who should have been told
    never learns it exists."""

    def test_a_name_matching_nobody_is_reported(self):
        said = ' '.join(escalation_problems())
        self.assertIn('Kunal Parewa', said)
        self.assertIn('not in the directory or the Help Desk roster', said)

    def test_a_name_matching_two_people_is_reported_with_both(self):
        AdminUser.objects.create(email='praveen.s@apisindia.com', name='Praveen Sharma',
                                 scope='admin', location='plant')
        PortalUser.objects.create(email='praveen.ks@apisindia.com', employee_code='PK1',
                                  name='Praveen Kumar Sharma')
        said = [p for p in escalation_problems() if 'Praveen Sharma' in p]
        self.assertEqual(len(said), 1, escalation_problems())
        self.assertIn('matches 2 different people', said[0])
        self.assertIn('praveen.s@apisindia.com', said[0])
        self.assertIn('praveen.ks@apisindia.com', said[0])

    def test_a_rung_that_resolves_is_not_reported(self):
        for email, name in (('kunal.p@apisindia.com', 'Kunal Parewa'),
                            ('devender.k@apisindia.com', 'Devender Kumar')):
            PortalUser.objects.create(email=email, employee_code=email[:3], name=name)
        said = ' '.join(escalation_problems())
        self.assertNotIn('Kunal Parewa', said)
        self.assertNotIn('Devender Kumar', said)

    def _two_praveens(self):
        AdminUser.objects.create(email='praveen.s@apisindia.com', name='Praveen Sharma',
                                 scope='admin', location='plant')
        PortalUser.objects.create(email='praveen.ks@apisindia.com', employee_code='PK1',
                                  name='Praveen Kumar Sharma')

    def _plant_desks(self, ravi_pick, amandeep_pick):
        for email, name, scope, pick in (
                ('ravi.s@apisindia.com', 'Ravi Sharma', 'it_support', ravi_pick),
                ('amandeep@apisindia.com', 'Amandeep', 'admin', amandeep_pick)):
            AdminUser.objects.create(email=email, name=name, scope=scope, location='plant',
                                     manager_email=pick, manager_name='Picked Person' if pick else '')

    def test_an_ambiguous_rung_everyone_has_overridden_is_not_reported(self):
        """Both Plant rungs point at the ambiguous "Praveen Sharma". Once the
        Super Admin has picked a manager for BOTH handlers, the default is
        unused and the complaint is noise -- worse, it tells them to do the
        thing they have just done."""
        self._two_praveens()
        self._plant_desks('pankaj.t@apisindia.com', 'pankaj.t@apisindia.com')
        self.assertFalse([p for p in escalation_problems() if 'Praveen Sharma' in p],
                         escalation_problems())

    def test_it_is_still_reported_while_one_handler_relies_on_it(self):
        """The safeguard is not a mute button: Amandeep still falls back to
        the default, so the ambiguity still costs somebody their alert."""
        self._two_praveens()
        self._plant_desks('pankaj.t@apisindia.com', '')
        said = [p for p in escalation_problems() if 'Praveen Sharma' in p]
        self.assertEqual(len(said), 1, escalation_problems())
        self.assertIn('matches 2 different people', said[0])

    def test_it_reaches_the_super_admin_overview(self):
        self.assertTrue(any('Kunal Parewa' in p for p in escalation_problems()),
                        'the overview appends these to its problems list')


class ManagerPickedUnderManage(Overdue):
    """The Super Admin picks each person's manager; that wins over the default."""

    def pick(self, person_email, manager_email, who=None):
        from .views.auth import SUPER_ADMIN_EMAIL
        row = AdminUser.objects.get(email=person_email)
        return self.client.patch(f'{API}/admins/', {'id': row.id, 'manager_email': manager_email},
                                 content_type='application/json', **auth(who or SUPER_ADMIN_EMAIL))

    def test_the_picked_manager_is_alerted_instead_of_the_default(self):
        t = self.ticket(KUNAL)
        self.assertEqual(self.pick(KUNAL, PANKAJ).status_code, 200)
        self.assertEqual(self.get(PANKAJ), [('ticket', t.id)])
        self.assertEqual(self.get(DEVENDER), [])

    def test_clearing_it_goes_back_to_the_default(self):
        t = self.ticket(KUNAL)
        self.pick(KUNAL, PANKAJ)
        self.assertEqual(self.pick(KUNAL, '').status_code, 200)
        self.assertEqual(self.get(DEVENDER), [('ticket', t.id)])
        self.assertEqual(self.get(PANKAJ), [])

    def test_somebody_not_named_by_default_can_be_given_a_manager(self):
        other = 'someone.it@apisindia.com'
        AdminUser.objects.create(email=other, name='Someone Else', scope='it_support', location='ho')
        t = self.ticket(other)
        self.pick(other, DEVENDER)
        self.assertEqual(self.get(DEVENDER), [('ticket', t.id)])

    def test_the_roster_shows_the_picked_and_the_default_manager(self):
        from .views.auth import SUPER_ADMIN_EMAIL
        self.pick(RAVI, PANKAJ)
        rows = {r['email']: r for r in self.client.get(f'{API}/admins/', **auth(SUPER_ADMIN_EMAIL)).json()['results']}
        self.assertEqual(rows[RAVI]['manager_email'], PANKAJ)
        self.assertEqual(rows[RAVI]['manager_name'], 'Pankaj Tripathi')
        self.assertEqual(rows[KUNAL]['manager_email'], '')
        self.assertEqual(rows[KUNAL]['manager_default'], 'Devender Kumar')

    def test_only_the_super_admin_can_pick(self):
        self.assertEqual(self.pick(KUNAL, PANKAJ, who=DEVENDER).status_code, 403)
        self.assertEqual(AdminUser.objects.get(email=KUNAL).manager_email, '')

    def test_not_themselves_and_not_somebody_unknown(self):
        self.assertEqual(self.pick(KUNAL, KUNAL).status_code, 400)
        self.assertEqual(self.pick(KUNAL, 'stranger@gmail.com').status_code, 400)
