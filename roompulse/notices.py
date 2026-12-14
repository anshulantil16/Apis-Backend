"""The bell in Help Desk's top-right corner: every step of a room booking,
an admin request or an IT ticket that is news for you.

    GET  /api/roompulse/notices/        -> {'unread': n, 'items': [...]}  (newest 30)
    POST /api/roompulse/notices/read/   -> mark yours read: {'ids': [..]} or all

The notices are written by notice_store.add(), called from notify.py at the
same points, and for the same one person, as the Help Desk emails: a new
request to the person it is assigned to; approved / rejected / started /
resolved / fulfilled / confirmed / released to whoever raised it; a
cancellation to the other side; a hand-over to the new holder and to the
requester. Nobody is told about what they did themselves.

Nobody ever sees a notice addressed to somebody else: identity is the Help
Desk session (views/perms.py), never an email in the request.
"""
from django.utils import timezone
from rest_framework.response import Response
from .api_base import HelpDeskAPIView

from .models import HelpDeskNotice
from .views.perms import actor_role, require_signed_in


def _row(n):
    return {
        'id': n.id, 'kind': n.kind, 'object_id': n.object_id, 'action': n.action,
        'title': n.title, 'body': n.body, 'actor': n.actor_name,
        'at': timezone.localtime(n.created_at).strftime('%d %b, %I:%M %p'),
        'read': n.read_at is not None,
    }


class NoticeListView(HelpDeskAPIView):
    """Your own notices, newest first."""

    def get(self, request):
        if (err := require_signed_in(request)):
            return err
        _, email = actor_role(request)
        mine = HelpDeskNotice.objects.filter(recipient_email=email.lower())
        return Response({
            'unread': mine.filter(read_at__isnull=True).count(),
            'items': [_row(n) for n in mine[:30]],
        })


class NoticeReadView(HelpDeskAPIView):
    """Mark your notices read: the ids given, or all of them."""

    def post(self, request):
        if (err := require_signed_in(request)):
            return err
        _, email = actor_role(request)
        mine = HelpDeskNotice.objects.filter(recipient_email=email.lower(), read_at__isnull=True)
        ids = request.data.get('ids') if isinstance(request.data, dict) else None
        if isinstance(ids, list):
            mine = mine.filter(id__in=[i for i in ids if isinstance(i, int)])
        n = mine.update(read_at=timezone.now())
        return Response({'marked': n})
