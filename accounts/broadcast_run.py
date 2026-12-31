"""Running a `BroadcastCampaign` - the one path the screen and the clock share.

The management command, the Send button and the scheduled runner all end up
in `start()`. There is no second implementation of a company-wide mail, which
matters more here than in most places: the failure mode of a duplicate code
path is seven hundred people getting the greeting twice.

**The send happens on a thread and the request returns at once.** A run is
hundreds of SMTP conversations and can last hours with a video attached; a
browser cannot hold that open, and a gunicorn worker blocked on it is a
worker not serving the portal. The screen then reads progress out of
`BroadcastMailLog`, which the send writes a row to per person anyway, so
progress costs nothing extra to report.

**Nothing here decides who gets mailed on its own.** The campaign row carries
the domain narrowing, the skip list and the joiners sheet; `people_for()`
turns those into a list and is the only place that happens, so the Send
button and the dry run on the screen can never disagree about who is in.
"""
import threading

from django.utils import timezone

from . import broadcast


def people_for(campaign):
    """(to mail, held back, sheet problems) for a campaign, in send order.

    Everybody already mailed under this campaign key is excluded, so this is
    literally the list a Send would work through - the screen shows the same
    number the run will do.
    """
    extras, problems = [], []
    if campaign.joiners:
        try:
            extras, problems = broadcast.read_people_file(campaign.joiners.path)
            extras = broadcast.not_in_directory(extras)
        except ValueError as e:
            problems = [str(e)]
            extras = []

    done = broadcast.already_sent(campaign.key)
    everyone = list(broadcast.recipients()) + extras
    pending = [p for p in everyone if (p.email or '').lower() not in done]
    pending = broadcast.by_domain(pending, campaign.domain or 'all')
    pending, held = broadcast.skipped(pending, broadcast.parse_skips(campaign.skip))
    return pending, held, problems


def attachment_for(campaign):
    """The video as (name, bytes, type), or None. Raises ValueError if it is
    too big to be delivered - checked here, before a run starts, for the same
    reason the command checks it: an oversized attachment is not a slow send,
    it is every recipient failing identically."""
    if not campaign.video:
        return None
    return broadcast.read_attachment(campaign.video.path)


def preflight(campaign):
    """What is wrong with this campaign, as plain sentences. Empty = ready.

    The screen shows these beside a disabled Send button, so somebody finds
    out about a 40 MB video while there is still time to do something about
    it rather than at the moment they press the button.
    """
    problems = []
    if campaign.video:
        try:
            attachment_for(campaign)
        except ValueError as e:
            problems.append(str(e))
    if not campaign.video and not campaign.video_url:
        problems.append('No video and no video link: the mail will go out with '
                        'no video in it.')
    pending, _held, sheet_problems = people_for(campaign)
    problems += [f'Joiners sheet: {p}' for p in sheet_problems]
    if not pending:
        problems.append('There is nobody left to mail for this campaign.')
    return problems


def _run(campaign_id, sleep):
    """The body of a send, on its own thread. Never raises out of the thread."""
    from .models import BroadcastCampaign
    campaign = BroadcastCampaign.objects.get(pk=campaign_id)
    try:
        attachment = attachment_for(campaign)
        pending, _held, _problems = people_for(campaign)
        sent, failed = broadcast.send_all(
            pending, attachment, campaign.video_url, campaign.key, sleep=sleep)
        campaign.sent_count += sent
        campaign.failed_count = failed
        campaign.status = (BroadcastCampaign.Status.SENT if not failed
                           else BroadcastCampaign.Status.FAILED)
        campaign.note = ('' if not failed else
                         f'{failed} did not go out. Press Send again to retry '
                         f'just those - nobody is mailed twice.')
    except Exception as e:                                      # noqa: BLE001
        # A run that dies must not leave the campaign reading "going out"
        # forever, with no way to start it again.
        campaign.status = BroadcastCampaign.Status.FAILED
        campaign.note = f'{type(e).__name__}: {e}'[:500]
    finally:
        campaign.finished_at = timezone.now()
        campaign.save()


def start(campaign, sleep=None):
    """Begin a send in the background. Returns (started, reason).

    Refuses if one is already going: pressing Send twice must not put two
    threads through the same list. The log's unique constraint would stop
    most of the damage, but two threads racing on the same address is not
    something to leave to a database error.

    `BROADCAST_SEND_INLINE` runs it on this thread instead, and exists for
    the tests. A Django `TestCase` holds everything in one uncommitted
    transaction on one connection, so a send on a second thread sees an
    empty database and writes rows the test can never read -- the send
    looks like it silently did nothing. Rather than reach for
    `TransactionTestCase` and pay the per-test truncate, the tests run the
    real code inline; only `threading.Thread` itself goes unexercised.
    """
    from django.conf import settings

    from .models import BroadcastCampaign
    if campaign.status == BroadcastCampaign.Status.SENDING:
        return False, 'This mail is already going out.'
    inline = getattr(settings, 'BROADCAST_SEND_INLINE', False)
    if sleep is None:
        sleep = 0 if inline else broadcast.DEFAULT_SLEEP
    campaign.status = BroadcastCampaign.Status.SENDING
    campaign.started_at = timezone.now()
    campaign.finished_at = None
    campaign.note = ''
    campaign.save(update_fields=['status', 'started_at', 'finished_at', 'note',
                                 'updated_at'])
    if inline:
        _run(campaign.pk, sleep)
        campaign.refresh_from_db()
        return True, ''
    t = threading.Thread(target=_run, args=(campaign.pk, sleep), daemon=True)
    t.start()
    return True, ''


def due(now=None):
    """Scheduled campaigns whose moment has come. What the runner asks."""
    from .models import BroadcastCampaign
    return BroadcastCampaign.objects.filter(
        status=BroadcastCampaign.Status.SCHEDULED,
        scheduled_for__isnull=False,
        scheduled_for__lte=now or timezone.now())


def progress(campaign):
    """How far a run has got, read from the mail log rather than counted in
    memory -- so it is still right after a restart, and right for a run
    started from the command line."""
    from .models import BroadcastMailLog
    rows = BroadcastMailLog.objects.filter(campaign=campaign.key)
    return {'sent': rows.filter(ok=True).count(),
            'failed': rows.filter(ok=False).count()}
