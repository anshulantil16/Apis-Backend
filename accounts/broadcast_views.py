"""Company Mailer - the screen behind `accounts/broadcast.py`.

  GET    /api/broadcast/              the campaign, who it reaches, what is wrong
  PATCH  /api/broadcast/              {title, subject?, videoUrl, domain, skip}
  POST   /api/broadcast/video/        multipart "file": the video to attach
  DELETE /api/broadcast/video/
  POST   /api/broadcast/joiners/      multipart "file": .xlsx of people not in HRMS
  DELETE /api/broadcast/joiners/
  POST   /api/broadcast/test/         send the real letter to the caller, only
  POST   /api/broadcast/send/         start the run now
  POST   /api/broadcast/schedule/     {"at": ISO datetime} or {"at": null}
  GET    /api/broadcast/log/?failed=1 who it reached, newest first

**Every endpoint needs `AppKey.COMPANY_MAILER`**, and that grant is the
narrowest in the portal by intent: one press here mails every employee from
the company's address and cannot be taken back. `require_app` is on the
read endpoints too -- who has an address and who has not is a directory-wide
fact and not something an ungranted tile should answer.

**A test send goes to the caller's own address and nowhere else.** It is
taken from the session, never from the request body, so this endpoint cannot
be used to mail an arbitrary person; and it writes no log row, so trying the
letter five times does not mark anybody done for the real run.
"""
import time

from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework.response import Response

from . import broadcast, broadcast_run
from .auth import SessionRequiredAPIView, require_app
from .models import AppKey, BroadcastCampaign, BroadcastMailLog
from .moderation import log_activity

# What a video may be. Checked by extension and refused otherwise: this file
# is attached to a mail going to the whole company, and an .html or .svg
# "video" is a script somebody would be invited to open.
VIDEO_EXTS = {'.mp4', '.mov', '.m4v', '.webm'}
SHEET_EXTS = {'.xlsx', '.xlsm', '.csv'}
MAX_UPLOAD = 60 * 1024 * 1024    # bytes; bigger than a mail can carry, on purpose


def _campaign():
    """The campaign being worked on. One at a time, by design: a screen that
    can prepare several company-wide mails at once is a screen somebody sends
    the wrong one from."""
    row, _ = BroadcastCampaign.objects.get_or_create(
        key=broadcast.CAMPAIGN,
        defaults={'title': 'New Year 2027'})
    return row


def _ext(name):
    return ('.' + name.rsplit('.', 1)[-1].lower()) if '.' in (name or '') else ''


def _payload(campaign, user=None):
    pending, held, sheet_problems = broadcast_run.people_for(campaign)
    done = broadcast_run.progress(campaign)
    official = sum(1 for p in pending if broadcast.is_official(p.email))
    from .models import PortalUser
    from django.db.models import Q
    no_address = (PortalUser.objects.filter(is_active=True)
                  .filter(Q(email__isnull=True) | Q(email='')).count())
    return {
        'key': campaign.key,
        'title': campaign.title,
        'status': campaign.status,
        'statusLabel': campaign.get_status_display(),
        'video': ({'name': campaign.video.name,
                   'sizeMb': round(campaign.video.size / 1048576, 1)}
                  if campaign.video else None),
        'videoUrl': campaign.video_url,
        'joiners': ({'name': campaign.joiners.name} if campaign.joiners else None),
        'domain': campaign.domain or 'all',
        'skip': campaign.skip,
        'scheduledFor': campaign.scheduled_for.isoformat() if campaign.scheduled_for else None,
        'startedAt': campaign.started_at.isoformat() if campaign.started_at else None,
        'finishedAt': campaign.finished_at.isoformat() if campaign.finished_at else None,
        'note': campaign.note,
        'counts': {
            'toMail': len(pending),
            'official': official,
            'personal': len(pending) - official,
            'heldBack': len(held),
            'noAddress': no_address,
            'sent': done['sent'],
            'failed': done['failed'],
        },
        'heldBack': [{'code': p.employee_code, 'name': p.name} for p in held[:50]],
        'sheetProblems': sheet_problems[:20],
        'problems': broadcast_run.preflight(campaign),
        'maxAttachmentMb': round(broadcast.MAX_ATTACHMENT_BYTES / 1048576),
        'testTo': user.email if user else '',
        'preview': broadcast.build_mail(
            user.name if user else 'Employee Name',
            campaign.video.name if campaign.video else '',
            campaign.video_url)[2],
    }


class BroadcastView(SessionRequiredAPIView):
    """The campaign, and the settings on it."""

    def get(self, request):
        user, err = require_app(request, AppKey.COMPANY_MAILER)
        if err:
            return err
        return Response(_payload(_campaign(), user))

    def patch(self, request):
        user, err = require_app(request, AppKey.COMPANY_MAILER)
        if err:
            return err
        campaign = _campaign()
        if campaign.is_running:
            return Response({'error': 'It is going out - nothing can be changed now.'},
                            status=409)
        data = request.data
        if 'title' in data:
            campaign.title = str(data.get('title') or '')[:200]
        if 'videoUrl' in data:
            campaign.video_url = str(data.get('videoUrl') or '')[:200]
        if 'domain' in data:
            which = str(data.get('domain') or 'all')
            if which not in {'all', 'official', 'personal'}:
                return Response({'error': 'Pick all, official or personal.'}, status=400)
            campaign.domain = which
        if 'skip' in data:
            campaign.skip = str(data.get('skip') or '')[:5000]
        campaign.created_by = campaign.created_by or (user.email or '')
        campaign.save()
        return Response(_payload(campaign, user))


class BroadcastFileView(SessionRequiredAPIView):
    """The video and the joiners sheet. `which` is 'video' or 'joiners'."""

    def post(self, request, which):
        user, err = require_app(request, AppKey.COMPANY_MAILER)
        if err:
            return err
        campaign = _campaign()
        if campaign.is_running:
            return Response({'error': 'It is going out - nothing can be changed now.'},
                            status=409)
        f = request.FILES.get('file')
        if not f:
            return Response({'error': 'No file was sent.'}, status=400)
        allowed = VIDEO_EXTS if which == 'video' else SHEET_EXTS
        if _ext(f.name) not in allowed:
            return Response({'error': f'{f.name} is not a '
                                      + ('video' if which == 'video' else 'spreadsheet')
                                      + '. Allowed: ' + ', '.join(sorted(allowed))},
                            status=400)
        if f.size > MAX_UPLOAD:
            return Response({'error': f'{f.name} is too big to upload.'}, status=400)

        field = campaign.video if which == 'video' else campaign.joiners
        if field:
            field.delete(save=False)
        # A fixed name per campaign, so re-uploading replaces rather than
        # leaving video_1.mp4, video_2.mp4 behind and attaching the wrong one.
        name = f'{campaign.key}-{which}{_ext(f.name)}'
        getattr(campaign, which).save(name, f, save=True)
        log_activity(user, 'updated', object_type='broadcast', request=request,
                     summary=f'Company Mailer: uploaded {which} {f.name}')
        return Response(_payload(campaign, user))

    def delete(self, request, which):
        user, err = require_app(request, AppKey.COMPANY_MAILER)
        if err:
            return err
        campaign = _campaign()
        if campaign.is_running:
            return Response({'error': 'It is going out - nothing can be changed now.'},
                            status=409)
        field = getattr(campaign, which)
        if field:
            field.delete(save=True)
        return Response(_payload(campaign, user))


class BroadcastTestView(SessionRequiredAPIView):
    """Send the real letter to the caller, and to nobody else."""

    def post(self, request):
        user, err = require_app(request, AppKey.COMPANY_MAILER)
        if err:
            return err
        if not user.email:
            return Response({'error': 'Your account has no address to send to.'},
                            status=400)
        campaign = _campaign()
        try:
            attachment = broadcast_run.attachment_for(campaign)
        except ValueError as e:
            return Response({'error': str(e)}, status=400)
        began = time.monotonic()
        conn = broadcast._connection()
        try:
            # campaign='test-send' and then deleted: a proof-read must never
            # count as the real send for this person.
            ok, error = broadcast.send_one(user, conn, attachment,
                                           campaign.video_url, campaign='test-send')
        finally:
            try:
                conn.close()
            except Exception:                                   # noqa: BLE001
                pass
        BroadcastMailLog.objects.filter(campaign='test-send').delete()
        if not ok:
            return Response({'error': f'It did not send: {error}'}, status=502)
        # How long one real mail took, so the screen can say what the whole
        # run will cost instead of anybody estimating it. With a video
        # attached this is the single most useful number on the page: the
        # difference between a ten-minute run and an overnight one is
        # measured here, once, before 700 people are committed to.
        return Response({'ok': True, 'sentTo': user.email,
                         'seconds': round(time.monotonic() - began, 1)})


class BroadcastSendView(SessionRequiredAPIView):
    """Start the run now."""

    def post(self, request):
        user, err = require_app(request, AppKey.COMPANY_MAILER)
        if err:
            return err
        campaign = _campaign()
        if str(request.data.get('confirm') or '') != 'SEND':
            return Response({'error': 'Type SEND to confirm.'}, status=400)
        blocking = [p for p in broadcast_run.preflight(campaign)
                    if 'no video' not in p]
        if blocking:
            return Response({'error': blocking[0]}, status=400)
        started, why = broadcast_run.start(campaign)
        if not started:
            return Response({'error': why}, status=409)
        log_activity(user, 'updated', object_type='broadcast', request=request,
                     summary=f'Company Mailer: started sending "{campaign.title}"')
        campaign.refresh_from_db()
        return Response(_payload(campaign, user))


class BroadcastScheduleView(SessionRequiredAPIView):
    """Set or clear the moment it goes."""

    def post(self, request):
        user, err = require_app(request, AppKey.COMPANY_MAILER)
        if err:
            return err
        campaign = _campaign()
        if campaign.is_running:
            return Response({'error': 'It is going out already.'}, status=409)
        raw = request.data.get('at')
        if not raw:
            campaign.scheduled_for = None
            campaign.status = BroadcastCampaign.Status.DRAFT
            campaign.save()
            return Response(_payload(campaign, user))
        when = parse_datetime(str(raw))
        if when is None:
            return Response({'error': 'That is not a date and time.'}, status=400)
        if timezone.is_naive(when):
            when = timezone.make_aware(when, timezone.get_current_timezone())
        if when < timezone.now():
            return Response({'error': 'That moment has already passed.'}, status=400)
        campaign.scheduled_for = when
        campaign.status = BroadcastCampaign.Status.SCHEDULED
        campaign.save()
        log_activity(user, 'updated', object_type='broadcast', request=request,
                     summary=f'Company Mailer: scheduled "{campaign.title}" for '
                             f'{timezone.localtime(when):%d-%m-%Y %H:%M}')
        return Response(_payload(campaign, user))


class BroadcastLogView(SessionRequiredAPIView):
    """Who it reached, and who it did not."""

    def get(self, request):
        _user, err = require_app(request, AppKey.COMPANY_MAILER)
        if err:
            return err
        rows = BroadcastMailLog.objects.filter(campaign=_campaign().key)
        if request.query_params.get('failed'):
            rows = rows.filter(ok=False)
        return Response({'rows': [
            {'name': r.name, 'code': r.employee_code, 'address': r.address,
             'ok': r.ok, 'error': r.error,
             'sentAt': r.sent_at.isoformat()}
            for r in rows[:500]]})
