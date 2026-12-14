"""Booking create/list/approve/reject/cancel + per-room day calendar."""
from datetime import datetime, date as date_cls, time as time_cls
from django.utils import timezone
from ..api_base import HelpDeskAPIView
from rest_framework.response import Response

from .. import notice_store, notify
from ..models import Room, BookingRequest
from ..people import apply_names
from ..handover import transfer as handover, trail_for
from ..status import expire_stale_bookings, find_conflicts
from ..timefmt import ampm, span
from ..assignment import admin_queue_for, raised_by, resolve as resolve_assignee
from .perms import require_role, actor_role, require_signed_in


def _parse_date(s):
    try:
        return datetime.strptime(str(s).strip(), '%Y-%m-%d').date()
    except (ValueError, AttributeError):
        return None


def _parse_time(s):
    try:
        return datetime.strptime(str(s).strip(), '%H:%M').time()
    except (ValueError, AttributeError):
        return None


def _brief(b, trails=None):
    """`trails` is the page's handover trail from trail_for(), so a 200-row
    list costs one query for it rather than 200."""
    return {
        'id': b.id, 'room_id': b.room_id, 'room_name': str(b.room),
        'requested_by_name': b.requested_by_name, 'requested_by_email': b.requested_by_email,
        'department': b.department, 'date': b.date.isoformat(),
        'start_time': b.start_time.strftime('%H:%M'), 'end_time': b.end_time.strftime('%H:%M'),
        'purpose': b.purpose, 'purpose_label': b.get_purpose_display(),
        'purpose_detail': b.purpose_detail, 'attendees': b.attendees,
        'status': b.status, 'reviewed_by': b.reviewed_by,
        'assigned_to_email': b.assigned_to_email,
        'assigned_to_name': b.assigned_to_name,
        'reviewed_at': b.reviewed_at.isoformat() if b.reviewed_at else None,
        'admin_remarks': b.admin_remarks, 'created_at': b.created_at.isoformat(),
        # Who has had this before now, and why they passed it on.
        'transfers': (trails if trails is not None
                      else trail_for('room', [b.id])).get(b.id, []),
        'released_at': b.released_at.isoformat() if b.released_at else None,
        'released_by': b.released_by, 'release_reason': b.release_reason,
    }


class BookingListView(HelpDeskAPIView):
    """GET: bookings, filtered by room / date / status / mine=<email>.
    POST: create a booking request.
       - Employee → always Pending, regardless of what they send.
       - Admin/Super Admin → auto-approved (this is them booking directly,
         the digital equivalent of the old "admin just does it" email reply).
    """

    def get(self, request):
        # Signed in, and an employee sees only their own. This list was open
        # to anyone who knew the URL, and `mine` let them name whose rows to
        # read -- the same shape of hole the ticket queue had.
        if (err := require_signed_in(request)):
            return err
        # A request whose slot has come and gone is not waiting on anybody.
        expire_stale_bookings()
        role, email = actor_role(request)
        qs = BookingRequest.objects.select_related('room').all()
        # Who sees what: roompulse/assignment.py.
        qs = admin_queue_for(qs, role, email)
        room_id = request.query_params.get('room')
        if room_id:
            qs = qs.filter(room_id=room_id)
        d = _parse_date(request.query_params.get('date'))
        if d:
            qs = qs.filter(date=d)
        status = request.query_params.get('status')
        if status:
            qs = qs.filter(status=status)
        mine = request.query_params.get('mine')
        if mine:
            who = mine.strip().lower()
            qs = (raised_by(BookingRequest.objects.select_related('room'), who)
                  if who == (email or '').lower() or role == 'super_admin'
                  else raised_by(qs, who))
        try:
            limit = max(1, min(500, int(request.query_params.get('limit', 200))))
        except (TypeError, ValueError):
            limit = 200
        page = list(qs[:limit])
        trails = trail_for('room', [b.id for b in page])
        rows = apply_names([_brief(b, trails) for b in page],
                           ('requested_by_email', 'requested_by_name'),
                           ('assigned_to_email', 'assigned_to_name'))
        return Response({'results': rows, 'count': qs.count()})

    def post(self, request):
        # Identity from the session, never the body: otherwise anyone can
        # file this in a colleague's name and the record of who asked for
        # what is worth nothing.
        if (err := require_signed_in(request)):
            return err
        role, email = actor_role(request)
        d = request.data

        try:
            room = Room.objects.get(id=d.get('room_id'), is_active=True)
        except (Room.DoesNotExist, TypeError, ValueError):
            return Response({'error': 'Room not found or no longer available.'}, status=404)

        booking_date = _parse_date(d.get('date'))
        start_time = _parse_time(d.get('start_time'))
        end_time = _parse_time(d.get('end_time'))
        if not booking_date:
            return Response({'error': 'A valid date (YYYY-MM-DD) is required.'}, status=400)
        if not start_time or not end_time:
            return Response({'error': 'Start and end time (HH:MM) are required.'}, status=400)
        if end_time <= start_time:
            return Response({'error': 'End time must be after start time.'}, status=400)
        if booking_date < timezone.localdate():
            return Response({'error': 'Cannot book a room in the past.'}, status=400)
        # And not a slot earlier TODAY. The date check alone let somebody book
        # 09:00-10:00 at three in the afternoon: as an employee the request
        # was accepted and then expired by the next screen that loaded, which
        # reads as the system losing it; as an admin it was auto-approved, and
        # the room's history gained a confirmed meeting that never happened.
        if booking_date == timezone.localdate() and end_time <= timezone.localtime().time():
            return Response({'error': 'That slot has already finished. '
                                      'Pick a time still to come.'}, status=400)

        name = str(d.get('requested_by_name') or d.get('name') or '').strip()
        if not name:
            return Response({'error': 'Your name is required.'}, status=400)

        purpose = str(d.get('purpose') or 'internal_meeting').strip()
        valid_purposes = {c[0] for c in BookingRequest.PURPOSE_CHOICES}
        if purpose not in valid_purposes:
            purpose = 'other'
        try:
            attendees = max(1, int(d.get('attendees') or 1))
        except (TypeError, ValueError):
            attendees = 1
        if attendees > room.capacity:
            return Response({
                'error': f'{room} seats {room.capacity}, but {attendees} attendees were requested. '
                         f'Choose a larger room or reduce attendees.',
            }, status=400)

        auto_approve = role in ('admin', 'super_admin')
        if auto_approve:
            conflicts = find_conflicts(BookingRequest.objects.filter(room=room, status='approved'),
                                       booking_date, start_time, end_time)
            if conflicts:
                c = conflicts[0]
                return Response({
                    'error': f'{room} is already booked {span(c.start_time, c.end_time)}'
                             f' by {c.requested_by_name} '
                             f'for "{c.get_purpose_display()}".',
                    'conflict': _brief(c),
                }, status=409)

        # Addressed to somebody on the desk, from the roster, before
        # anything is written. A request nobody owns is what this replaces.
        # The conference rooms are at Head Office, so a booking is an HO
        # request: only HO admins (or admins with no location set yet) may
        # be given it.
        chosen = resolve_assignee('admin', d.get('assigned_to_email'), 'ho')
        if isinstance(chosen, str):
            return Response({'error': chosen}, status=400)
        assigned_email, assigned_name = chosen

        booking = BookingRequest.objects.create(
            assigned_to_email=assigned_email, assigned_to_name=assigned_name,
            room=room, requested_by_name=name[:200], requested_by_email=email,
            department=str(d.get('department') or '').strip()[:150],
            date=booking_date, start_time=start_time, end_time=end_time,
            purpose=purpose, purpose_detail=str(d.get('purpose_detail') or '').strip()[:300],
            attendees=attendees,
            status='approved' if auto_approve else 'pending',
            reviewed_by=email if auto_approve else '',
            reviewed_at=timezone.now() if auto_approve else None,
        )
        # The desk hears about new work, the requester hears it arrived.
        notify.raised('booking', booking, booking.purpose_detail)

        return Response({
            'id': booking.id, 'status': booking.status,
            'message': (f'Booked. {room} is confirmed for you.' if auto_approve
                       else f'Request sent — {room} will be confirmed once an admin approves it.'),
            'booking': _brief(booking),
        }, status=201)


class BookingActionView(HelpDeskAPIView):
    """PATCH { action: 'approve'|'reject'|'cancel'|'release', remarks? }

    - approve/reject: Admin or Super Admin only.
    - cancel: the requester themself (any status not already cancelled), or
      Admin/Super Admin (any booking, any status). The meeting did not happen.
    - release: Admin or Super Admin only, and only on a meeting running right
      now. The meeting happened but finished early; the room goes free from
      this moment while the booking keeps its record.
    """

    def patch(self, request, booking_id):
        # Authentication before authorisation. Without this an expired
        # session reaches the role check as role=None and is answered "you are
        # not an admin", which is both wrong and unactionable -- and a 403
        # does not make the client drop the dead session the way a 401 does.
        if (err := require_signed_in(request)):
            return err
        try:
            booking = BookingRequest.objects.select_related('room').get(id=booking_id)
        except BookingRequest.DoesNotExist:
            return Response({'error': 'Booking not found.'}, status=404)

        action = str(request.data.get('action') or '').strip()
        role, email = actor_role(request)

        if action in ('approve', 'reject'):
            if role not in ('admin', 'super_admin'):
                return Response({'error': 'Only an admin can approve or reject bookings.'},
                                status=403)
            # Approving a slot that has already passed grants nothing, and
            # leaves an "approved" booking for a meeting that did not happen
            # sitting in the room's history. Rejecting it is no better -- the
            # person was not turned down, they were not answered.
            if booking.status == 'pending':
                expire_stale_bookings()
                booking.refresh_from_db()
            if booking.status == 'expired':
                return Response({
                    'error': 'That slot has already passed, so there is nothing '
                             'left to approve. Ask them to book again.'}, status=400)
            if booking.status != 'pending':
                return Response({'error': f'This booking is already {booking.status}.'}, status=400)

            if action == 'approve':
                conflicts = find_conflicts(
                    BookingRequest.objects.filter(room=booking.room, status='approved'),
                    booking.date, booking.start_time, booking.end_time, exclude_id=booking.id)
                if conflicts:
                    c = conflicts[0]
                    return Response({
                        'error': f'Cannot approve — conflicts with an existing booking by '
                                 f'{c.requested_by_name} ({span(c.start_time, c.end_time)}).',
                        'conflict': _brief(c),
                    }, status=409)
                booking.status = 'approved'
            else:
                booking.status = 'rejected'
            booking.reviewed_by = email
            booking.reviewed_at = timezone.now()
            booking.admin_remarks = str(request.data.get('remarks') or '').strip()[:300]
            booking.save()
            notify.moved('booking', booking, booking.status, email,
                         booking.admin_remarks)
            return Response({'message': f'Booking {booking.status}.', 'booking': _brief(booking)})

        if action == 'transfer':
            # Pass it on without answering it. Unlike a ticket there is only
            # one live stage here -- approving IS the outcome -- so this is
            # only ever "somebody else should decide this".
            if role not in ('admin', 'super_admin'):
                return Response({'error': 'Only an admin can pass a booking on.'},
                                status=403)
            # A slot that has passed is nobody's to answer, so it is nobody's
            # to hand over either. Expire first, or a request that lapsed
            # since the screen loaded gets passed to somebody as live work.
            if booking.status == 'pending':
                expire_stale_bookings()
                booking.refresh_from_db()
            if booking.status != 'pending':
                return Response({'error': f'This booking is already {booking.status}, '
                                          f'so there is nothing to pass on.'}, status=400)
            moved = handover('room', booking, 'admin',
                             request.data.get('to_email'), email, role,
                             request.data.get('remarks'))
            if isinstance(moved, str):
                return Response({'error': moved}, status=400)
            notify.transferred('booking', booking, moved.to_email, moved.to_name,
                               email, moved.reason)
            return Response({'message': f'Passed to {moved.to_name or moved.to_email}.',
                             'booking': _brief(booking)})

        if action == 'release':
            # The meeting finished early, so give the room back now instead
            # of leaving it showing Occupied until its booked end. Nothing is
            # rewritten: the booking keeps its times and stays approved, and
            # `status.effective_end` is what treats the room as free from
            # here. Cancelling is the other, different thing -- it says the
            # meeting never happened.
            if role not in ('admin', 'super_admin'):
                return Response({'error': 'Only an admin can free a room early.'}, status=403)
            if booking.status != 'approved':
                return Response({'error': f'This booking is {booking.status}, not in progress.'},
                                status=400)
            if booking.released_at:
                return Response({'error': 'This room has already been freed.'}, status=400)

            now = timezone.localtime()
            if booking.date != now.date() or not (booking.start_time <= now.time() < booking.end_time):
                return Response({'error': 'Only a meeting happening right now can be ended early.'},
                                status=400)

            booking.released_at = now
            booking.released_by = email
            booking.release_reason = str(request.data.get('remarks') or '').strip()[:300]
            booking.save(update_fields=['released_at', 'released_by', 'release_reason', 'updated_at'])
            notify.moved('booking', booking, 'released', email,
                         booking.release_reason,
                         extra=[('Freed at', ampm(now))])
            return Response({
                'message': (f'{booking.room} is free. The meeting by '
                            f'{booking.requested_by_name} was ended at {ampm(now)}.'),
                'booking': _brief(booking),
            })

        if action == 'cancel':
            is_owner = email == booking.requested_by_email.lower()
            is_staff = role in ('admin', 'super_admin')
            if not (is_owner or is_staff):
                return Response({'error': 'You can only cancel your own bookings.'}, status=403)
            if booking.status == 'cancelled':
                return Response({'error': 'This booking is already cancelled.'}, status=400)
            # Before the cancel overwrites them: the bell needs to know it had
            # been approved, and by whom (roompulse/notice_store.py).
            was, approved_by = booking.status, booking.reviewed_by
            booking.status = 'cancelled'
            booking.reviewed_by = email
            booking.reviewed_at = timezone.now()
            if is_staff and not is_owner:
                booking.admin_remarks = str(request.data.get('remarks') or '').strip()[:300]
            booking.save()
            notify.moved('booking', booking, 'cancelled', email,
                         booking.admin_remarks)
            notice_store.approved_then_cancelled('booking', booking, was, approved_by, email)
            return Response({'message': 'Booking cancelled.', 'booking': _brief(booking)})

        return Response({'error': 'Invalid action.'}, status=400)


class RoomCalendarView(HelpDeskAPIView):
    """Full day timeline for one room — every non-cancelled booking, so
    Admin can see pending requests alongside confirmed ones for that day."""

    def get(self, request, room_id):
        # A day's bookings carry who booked the room and what for. This was
        # readable by anyone who knew the URL.
        if (err := require_signed_in(request)):
            return err
        d = _parse_date(request.query_params.get('date')) or timezone.localdate()
        try:
            room = Room.objects.get(id=room_id)
        except Room.DoesNotExist:
            return Response({'error': 'Room not found.'}, status=404)
        # A request nobody answered before its slot passed did not occupy the
        # room, so it does not belong on the room's day either -- same reason
        # a cancelled one does not. Expire first, or a slot that passed since
        # the last screen load is still sitting here as 'pending'.
        expire_stale_bookings()
        bookings = (BookingRequest.objects.filter(room=room, date=d)
                   .exclude(status__in=('cancelled', 'expired')).order_by('start_time'))
        return Response({
            'room': {'id': room.id, 'name': str(room), 'capacity': room.capacity},
            'date': d.isoformat(),
            # By the name the company knows them by, like every other list.
            # This one was left reading whatever was typed into the form.
            'bookings': apply_names([_brief(b) for b in bookings],
                                    ('requested_by_email', 'requested_by_name'),
                                    ('assigned_to_email', 'assigned_to_name')),
        })
