"""Item/resource requests — anything Admin provides that isn't a room
(stationery, IT equipment, furniture, pantry, printing, ...).

Mirrors bookings.py's approve/reject/cancel shape, plus one extra action
rooms don't need: 'fulfil' — approving a stationery request only means "yes,
get them one", it isn't done until someone hands it over.
"""
from datetime import datetime
from django.utils import timezone
from ..api_base import HelpDeskAPIView
from rest_framework.response import Response

from .. import notice_store, notify
from ..models import ResourceRequest
from ..people import apply_names
from ..assignment import admin_queue_for, clean_location, raised_by, resolve as resolve_assignee
from ..handover import transfer as handover, trail_for
from .perms import actor_role, require_signed_in


def _parse_date(s):
    try:
        return datetime.strptime(str(s).strip(), '%Y-%m-%d').date()
    except (ValueError, AttributeError):
        return None


def _brief(r, trails=None):
    """`trails` is the page's handover trail from trail_for(), so a 200-row
    list costs one query for it rather than 200."""
    return {
        'id': r.id, 'kind': 'resource',
        'requested_by_name': r.requested_by_name, 'requested_by_email': r.requested_by_email,
        'department': r.department,
        'category': r.category, 'category_label': r.get_category_display(),
        'item_name': r.item_name, 'quantity': r.quantity,
        'urgency': r.urgency, 'urgency_label': r.get_urgency_display(),
        'reason': r.reason, 'needed_by': r.needed_by.isoformat() if r.needed_by else None,
        'location': r.location, 'location_label': r.get_location_display() if r.location else '',
        'status': r.status, 'reviewed_by': r.reviewed_by,
        'assigned_to_email': r.assigned_to_email,
        'assigned_to_name': r.assigned_to_name,
        # Who has had this before now, and why they passed it on.
        'transfers': (trails if trails is not None
                      else trail_for('item', [r.id])).get(r.id, []),
        'reviewed_at': r.reviewed_at.isoformat() if r.reviewed_at else None,
        'admin_remarks': r.admin_remarks,
        'fulfilled_by': r.fulfilled_by,
        'fulfilled_at': r.fulfilled_at.isoformat() if r.fulfilled_at else None,
        'created_at': r.created_at.isoformat(),
    }


class ResourceRequestListView(HelpDeskAPIView):
    """GET: requests, filtered by category / status / mine=<email>.
    POST: create a request.
       - Employee → always Pending.
       - Admin/Super Admin → auto-approved (they're recording something
         they're already arranging themselves — same convention as rooms).
    """

    def get(self, request):
        # Signed in, and an employee sees only their own. This list was open
        # to anyone who knew the URL, and `mine` let them name whose rows to
        # read -- the same shape of hole the ticket queue had.
        if (err := require_signed_in(request)):
            return err
        role, email = actor_role(request)
        qs = ResourceRequest.objects.all()
        # Who sees what: roompulse/assignment.py.
        qs = admin_queue_for(qs, role, email)
        category = request.query_params.get('category')
        if category:
            qs = qs.filter(category=category)
        status = request.query_params.get('status')
        if status:
            qs = qs.filter(status=status)
        mine = request.query_params.get('mine')
        if mine:
            who = mine.strip().lower()
            qs = (raised_by(ResourceRequest.objects.all(), who)
                  if who == (email or '').lower() or role == 'super_admin'
                  else raised_by(qs, who))
        try:
            limit = max(1, min(500, int(request.query_params.get('limit', 200))))
        except (TypeError, ValueError):
            limit = 200
        page = list(qs[:limit])
        trails = trail_for('item', [r.id for r in page])
        rows = apply_names([_brief(r, trails) for r in page],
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

        name = str(d.get('requested_by_name') or d.get('name') or '').strip()
        if not name:
            return Response({'error': 'Your name is required.'}, status=400)

        item_name = str(d.get('item_name') or '').strip()
        if not item_name:
            return Response({'error': 'What do you need? (item name is required)'}, status=400)

        category = str(d.get('category') or 'other').strip()
        if category not in {c[0] for c in ResourceRequest.CATEGORY_CHOICES}:
            category = 'other'
        urgency = str(d.get('urgency') or 'normal').strip()
        if urgency not in {c[0] for c in ResourceRequest.URGENCY_CHOICES}:
            urgency = 'normal'
        try:
            quantity = max(1, int(d.get('quantity') or 1))
        except (TypeError, ValueError):
            quantity = 1

        auto_approve = role in ('admin', 'super_admin')
        # Addressed to somebody on the desk, from the roster, before
        # anything is written. A request nobody owns is what this replaces.
        # HO or Plant: which admins may take it (their roster location).
        location = clean_location(d.get('location'))
        if d.get('location') and not location:
            return Response({'error': 'Choose HO or Plant.'}, status=400)
        chosen = resolve_assignee('admin', d.get('assigned_to_email'), location)
        if isinstance(chosen, str):
            return Response({'error': chosen}, status=400)
        assigned_email, assigned_name = chosen

        req = ResourceRequest.objects.create(
            location=location,
            assigned_to_email=assigned_email, assigned_to_name=assigned_name,
            requested_by_name=name[:200], requested_by_email=email,
            department=str(d.get('department') or '').strip()[:150],
            category=category, item_name=item_name[:200], quantity=quantity,
            urgency=urgency, reason=str(d.get('reason') or '').strip()[:300],
            needed_by=_parse_date(d.get('needed_by')),
            status='approved' if auto_approve else 'pending',
            reviewed_by=email if auto_approve else '',
            reviewed_at=timezone.now() if auto_approve else None,
        )
        # The desk hears about new work, the requester hears that it
        # arrived. See roompulse/notify.py.
        notify.raised('resource', req, req.reason)

        return Response({
            'id': req.id, 'status': req.status,
            'message': ('Recorded and approved.' if auto_approve
                       else 'Request sent — an admin will review it shortly.'),
            'request': _brief(req),
        }, status=201)


class ResourceRequestActionView(HelpDeskAPIView):
    """PATCH { action: 'approve'|'reject'|'fulfil'|'cancel', email, remarks? }

    - approve/reject: Admin or Super Admin only, from 'pending'.
    - fulfil: Admin or Super Admin only, from 'approved' — marks the item as
      actually handed over.
    - cancel: the requester themself, or Admin/Super Admin, from any status
      that isn't already a terminal one (fulfilled/cancelled).
    """

    def patch(self, request, request_id):
        # Authentication before authorisation. Without this an expired
        # session reaches the role check as role=None and is answered "you are
        # not an admin", which is both wrong and unactionable -- and a 403
        # does not make the client drop the dead session the way a 401 does.
        if (err := require_signed_in(request)):
            return err
        try:
            req = ResourceRequest.objects.get(id=request_id)
        except ResourceRequest.DoesNotExist:
            return Response({'error': 'Request not found.'}, status=404)

        action = str(request.data.get('action') or '').strip()
        role, email = actor_role(request)
        is_staff = role in ('admin', 'super_admin')

        if action in ('approve', 'reject'):
            if not is_staff:
                return Response({'error': 'Only an admin can approve or reject requests.'}, status=403)
            if req.status != 'pending':
                return Response({'error': f'This request is already {req.status}.'}, status=400)
            req.status = 'approved' if action == 'approve' else 'rejected'
            req.reviewed_by = email
            req.reviewed_at = timezone.now()
            req.admin_remarks = str(request.data.get('remarks') or '').strip()[:300]
            req.save()
            notify.moved('resource', req, req.status, email, req.admin_remarks)
            return Response({'message': f'Request {req.status}.', 'request': _brief(req)})

        if action == 'transfer':
            # Pass it on without deciding it. Whoever raised this picked a
            # name from a list; if they picked the wrong one, the choice left
            # was to answer it anyway or leave it sitting, and a request
            # sitting with the wrong person is indistinguishable from one
            # nobody has got to.
            if not is_staff:
                return Response({'error': 'Only an admin can pass a request on.'},
                                status=403)
            # Still live: waiting for a decision, or agreed and not yet handed
            # over -- the handover is real work and can move. Fulfilled,
            # rejected and cancelled are finished.
            if req.status not in ('pending', 'approved'):
                return Response({'error': f'This request is already {req.status}, '
                                          f'so there is nothing to pass on.'}, status=400)
            moved = handover('item', req, 'admin',
                             request.data.get('to_email'), email, role,
                             request.data.get('remarks'))
            if isinstance(moved, str):
                return Response({'error': moved}, status=400)
            notify.transferred('resource', req, moved.to_email, moved.to_name,
                               email, moved.reason)
            return Response({'message': f'Passed to {moved.to_name or moved.to_email}.',
                             'request': _brief(req)})

        if action == 'fulfil':
            if not is_staff:
                return Response({'error': 'Only an admin can mark a request fulfilled.'}, status=403)
            if req.status != 'approved':
                return Response({'error': 'Only an approved request can be marked fulfilled.'}, status=400)
            req.status = 'fulfilled'
            req.fulfilled_by = email
            req.fulfilled_at = timezone.now()
            req.save()
            notify.moved('resource', req, 'fulfilled', email,
                         str(request.data.get('remarks') or '').strip()[:300])
            return Response({'message': 'Marked as fulfilled.', 'request': _brief(req)})

        if action == 'cancel':
            is_owner = email == req.requested_by_email.lower()
            if not (is_owner or is_staff):
                return Response({'error': 'You can only cancel your own requests.'}, status=403)
            if req.status in ('cancelled', 'fulfilled'):
                return Response({'error': f'This request is already {req.status}.'}, status=400)
            # Before the cancel overwrites them (see roompulse/notice_store.py).
            was, approved_by = req.status, req.reviewed_by
            req.status = 'cancelled'
            req.reviewed_by = email
            req.reviewed_at = timezone.now()
            if is_staff and not is_owner:
                req.admin_remarks = str(request.data.get('remarks') or '').strip()[:300]
            req.save()
            notify.moved('resource', req, 'cancelled', email, req.admin_remarks)
            notice_store.approved_then_cancelled('resource', req, was, approved_by, email)
            return Response({'message': 'Request cancelled.', 'request': _brief(req)})

        return Response({'error': 'Invalid action.'}, status=400)
