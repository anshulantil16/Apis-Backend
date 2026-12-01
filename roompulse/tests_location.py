"""HO or Plant on IT tickets and admin requests; room bookings are HO only.

Each IT / admin person on the roster has a location the Super Admin sets
(Manage). A ticket or request says where it is from, and may only go to
somebody for that place -- checked on the server, not just in the dropdown.
"""
from django.test import TestCase

from .models import AdminUser, ResourceRequest, Room, SupportTicket
from .tests import API, EMPLOYEE, auth
from .views.auth import SUPER_ADMIN_EMAIL

HO_IT, PLANT_IT = 'devender.it@apisindia.com', 'ravi.it@apisindia.com'
HO_ADMIN, PLANT_ADMIN = 'kanchan.admin@apisindia.com', 'amandeep.admin@apisindia.com'


class Base(TestCase):
    def setUp(self):
        AdminUser.objects.create(email=HO_IT, name='Devender Kumar', scope='it_support', location='ho')
        AdminUser.objects.create(email=PLANT_IT, name='Ravi Sharma', scope='it_support', location='plant')
        AdminUser.objects.create(email=HO_ADMIN, name='Kanchan Juneja', scope='admin', location='ho')
        AdminUser.objects.create(email=PLANT_ADMIN, name='Amandeep', scope='admin', location='plant')

    def ticket(self, location, to):
        return self.client.post(f'{API}/tickets/', {
            'subject': 'Laptop will not boot', 'description': 'Blue screen', 'category': 'other',
            'priority': 'high', 'location': location, 'assigned_to_email': to}, **auth(EMPLOYEE))

    def ask(self, location, to):
        return self.client.post(f'{API}/resource-requests/', {
            'requested_by_name': 'Priya', 'item_name': 'Stapler', 'quantity': 1,
            'location': location, 'assigned_to_email': to}, **auth(EMPLOYEE))


class ItTickets(Base):

    def test_an_ho_ticket_goes_to_ho_it_and_keeps_its_location(self):
        r = self.ticket('ho', HO_IT)
        self.assertEqual(r.status_code, 201, r.content[:200])
        t = SupportTicket.objects.get(id=r.json()['id'])
        self.assertEqual((t.location, t.assigned_to_email), ('ho', HO_IT))
        self.assertEqual(r.json()['ticket']['location_label'], 'HO')

    def test_an_ho_ticket_cannot_be_sent_to_the_plant_it_person(self):
        r = self.ticket('ho', PLANT_IT)
        self.assertEqual(r.status_code, 400)
        self.assertIn('Plant', r.json()['error'])
        self.assertEqual(SupportTicket.objects.count(), 0)

    def test_a_made_up_location_is_refused(self):
        self.assertEqual(self.ticket('mars', HO_IT).status_code, 400)


class AdminRequests(Base):

    def test_a_plant_request_goes_to_the_plant_admin(self):
        r = self.ask('plant', PLANT_ADMIN)
        self.assertEqual(r.status_code, 201, r.content[:200])
        self.assertEqual(ResourceRequest.objects.get(id=r.json()['id']).location, 'plant')

    def test_a_plant_request_cannot_go_to_an_ho_admin(self):
        self.assertEqual(self.ask('plant', HO_ADMIN).status_code, 400)


class RoomBookingsAreHoOnly(Base):

    def book(self, to):
        room = Room.objects.create(name='Board Room', capacity=10)
        return self.client.post(f'{API}/bookings/', {
            'room_id': room.id, 'name': 'Priya', 'date': '2099-01-05', 'start_time': '10:00',
            'end_time': '11:00', 'purpose': 'internal_meeting', 'attendees': 4,
            'assigned_to_email': to}, **auth(EMPLOYEE))

    def test_an_ho_admin_can_take_a_booking(self):
        self.assertEqual(self.book(HO_ADMIN).status_code, 201)

    def test_the_plant_admin_cannot(self):
        self.assertEqual(self.book(PLANT_ADMIN).status_code, 400)


class TheRosterSaysWhoIsWhere(Base):

    def test_the_picker_carries_each_persons_location(self):
        r = self.client.get(f'{API}/desk-staff/?desk=it', **auth(EMPLOYEE)).json()
        self.assertEqual({p['email']: p['location'] for p in r['results']},
                         {HO_IT: 'ho', PLANT_IT: 'plant'})

    def test_only_the_super_admin_can_set_a_location(self):
        row = AdminUser.objects.get(email=PLANT_IT)
        body = {'id': row.id, 'location': 'ho'}
        r = self.client.patch(f'{API}/admins/', body, content_type='application/json', **auth(HO_IT))
        self.assertEqual(r.status_code, 403)
        r = self.client.patch(f'{API}/admins/', body, content_type='application/json',
                              **auth(SUPER_ADMIN_EMAIL))
        self.assertEqual(r.status_code, 200, r.content[:200])
        row.refresh_from_db()
        self.assertEqual(row.location, 'ho')
