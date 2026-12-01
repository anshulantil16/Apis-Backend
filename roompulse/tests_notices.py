"""The bell in Help Desk's top-right corner.

One case only, for now: a request is raised, the desk APPROVES it, and then
the same person who raised it cancels it -> the desk person it is with (and
whoever approved it) is told. Nothing else reaches the bell.

A notice says what happened to somebody's request, so every check of who
received one is a check of who can see that request.
"""
from django.test import TestCase

from .models import AdminUser, HelpDeskNotice, Room, SupportTicket
from .tests import API, EMPLOYEE, ADMIN_STAFF, IT_STAFF, OTHER_IT, auth


class Base(TestCase):
    def setUp(self):
        AdminUser.objects.create(email=IT_STAFF, name='IT Desk', scope='it_support')
        AdminUser.objects.create(email=OTHER_IT, name='Sana', scope='it_support')
        AdminUser.objects.create(email=ADMIN_STAFF, name='Meena', scope='admin')
        self.room = Room.objects.create(name='Board Room', capacity=10)

    def book(self):
        r = self.client.post(f'{API}/bookings/', {
            'room_id': self.room.id, 'name': 'Priya', 'date': '2099-01-05',
            'start_time': '14:00', 'end_time': '15:00', 'purpose': 'internal_meeting',
            'attendees': 4, 'assigned_to_email': ADMIN_STAFF}, **auth(EMPLOYEE))
        assert r.status_code == 201, r.content[:300]
        return r.json()['id']

    def ask(self):
        r = self.client.post(f'{API}/resource-requests/', {
            'requested_by_name': 'Priya', 'item_name': 'Whiteboard marker', 'quantity': 5,
            'reason': 'Training', 'assigned_to_email': ADMIN_STAFF}, **auth(EMPLOYEE))
        assert r.status_code == 201, r.content[:300]
        return r.json()['id']

    def ticket(self):
        r = self.client.post(f'{API}/tickets/', {
            'subject': 'Laptop will not boot', 'description': 'Blue screen on startup',
            'category': 'other', 'priority': 'high', 'assigned_to_email': IT_STAFF}, **auth(EMPLOYEE))
        assert r.status_code == 201, r.content[:300]
        return r.json()['id']

    def act(self, path, obj_id, email, **body):
        return self.client.patch(f'{API}/{path}/{obj_id}/', body,
                                 content_type='application/json', **auth(email))

    def bell(self, email):
        r = self.client.get(f'{API}/notices/', **auth(email))
        self.assertEqual(r.status_code, 200)
        return r.json()

    def titles(self, email):
        return [n['title'] for n in self.bell(email)['items']]


class ApprovedThenCancelledByTheRequester(Base):

    def test_a_room_booking(self):
        bid = self.book()
        self.act('bookings', bid, ADMIN_STAFF, action='approve')
        self.assertEqual(self.act('bookings', bid, EMPLOYEE, action='cancel').status_code, 200)
        b = self.bell(ADMIN_STAFF)
        self.assertEqual(b['unread'], 1)
        n = b['items'][0]
        self.assertEqual(n['title'], 'Room booking cancelled after approval')
        self.assertIn('Board Room', n['body'])
        self.assertIn('2:00 PM', n['body'])
        self.assertEqual(self.titles(EMPLOYEE), [])          # not told about their own cancel

    def test_an_admin_request(self):
        rid = self.ask()
        self.act('resource-requests', rid, ADMIN_STAFF, action='approve')
        self.act('resource-requests', rid, EMPLOYEE, action='cancel')
        self.assertEqual(self.titles(ADMIN_STAFF), ['Admin request cancelled after approval'])

    def test_an_it_ticket_can_now_be_withdrawn_once_approved(self):
        tid = self.ticket()
        self.act('tickets', tid, IT_STAFF, action='approve')
        r = self.act('tickets', tid, EMPLOYEE, action='cancel')
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.assertEqual(SupportTicket.objects.get(id=tid).status, 'cancelled')
        self.assertEqual(self.titles(IT_STAFF), ['IT ticket cancelled after approval'])
        self.assertEqual(self.titles(OTHER_IT), [])          # a colleague sees nothing

    def test_an_it_ticket_already_being_worked_on_still_cannot_be_cancelled(self):
        tid = self.ticket()
        self.act('tickets', tid, IT_STAFF, action='approve')
        self.act('tickets', tid, IT_STAFF, action='start')
        self.assertEqual(self.act('tickets', tid, EMPLOYEE, action='cancel').status_code, 400)
        self.assertEqual(HelpDeskNotice.objects.count(), 0)

    def test_the_approver_is_told_too_when_it_is_somebody_else(self):
        AdminUser.objects.create(email='lead@apisindia.com', name='Lead', scope='admin')
        bid = self.book()                                  # assigned to ADMIN_STAFF
        self.act('bookings', bid, 'lead@apisindia.com', action='approve')
        self.act('bookings', bid, EMPLOYEE, action='cancel')
        self.assertEqual(len(self.titles(ADMIN_STAFF)), 1)
        self.assertEqual(len(self.titles('lead@apisindia.com')), 1)


class NothingElseReachesTheBell(Base):

    def test_withdrawn_while_still_pending(self):
        self.act('bookings', self.book(), EMPLOYEE, action='cancel')
        self.act('resource-requests', self.ask(), EMPLOYEE, action='cancel')
        self.act('tickets', self.ticket(), EMPLOYEE, action='cancel')
        self.assertEqual(HelpDeskNotice.objects.count(), 0)

    def test_the_desk_cancelling_an_approved_one(self):
        bid = self.book()
        self.act('bookings', bid, ADMIN_STAFF, action='approve')
        self.act('bookings', bid, ADMIN_STAFF, action='cancel', remarks='Room under repair')
        self.assertEqual(HelpDeskNotice.objects.count(), 0)

    def test_raising_approving_and_closing(self):
        tid = self.ticket()
        for a in ('approve', 'start', 'close'):
            self.act('tickets', tid, IT_STAFF, action=a, remarks='ok')
        rid = self.ask()
        self.act('resource-requests', rid, ADMIN_STAFF, action='approve')
        self.act('resource-requests', rid, ADMIN_STAFF, action='fulfil')
        self.assertEqual(HelpDeskNotice.objects.count(), 0)


class TheBellIsPrivate(Base):

    def approved_and_cancelled(self):
        bid = self.book()
        self.act('bookings', bid, ADMIN_STAFF, action='approve')
        self.act('bookings', bid, EMPLOYEE, action='cancel')

    def test_signed_out_is_refused(self):
        self.assertEqual(self.client.get(f'{API}/notices/').status_code, 401)

    def test_you_cannot_read_or_clear_somebody_elses(self):
        self.approved_and_cancelled()
        theirs = HelpDeskNotice.objects.get(recipient_email=ADMIN_STAFF)
        self.assertEqual(self.titles(OTHER_IT), [])
        self.client.post(f'{API}/notices/read/', {'ids': [theirs.id]},
                         content_type='application/json', **auth(OTHER_IT))
        theirs.refresh_from_db()
        self.assertIsNone(theirs.read_at)

    def test_marking_read_clears_the_count(self):
        self.approved_and_cancelled()
        self.client.post(f'{API}/notices/read/', {}, content_type='application/json',
                         **auth(ADMIN_STAFF))
        d = self.bell(ADMIN_STAFF)
        self.assertEqual(d['unread'], 0)
        self.assertTrue(d['items'][0]['read'])
