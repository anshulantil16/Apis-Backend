"""Nominations - every employee nominates colleagues for the company values.

  GET  /api/nominations/me/                 step 1's form: values, rules, my picks, step 2's state
  PUT  /api/nominations/me/                 {nominations: [{id, values: [key, ...], reason}]}
  GET  /api/nominations/resolution/         step 2: may I, have I answered, what did I write
  PUT  /api/nominations/resolution/         {join: false} | {join: true, text}
  POST /api/nominations/cycles/award/       name the second step's winner (superadmin)
  GET  /api/nominations/people/?all=1       every colleague, for the picker (never yourself)
  GET  /api/nominations/people/?q=           the same, searched
  GET  /api/nominations/results/?month=     everybody's picks, counted (granted)
  GET  /api/nominations/participation/?month=   who has nominated and who has not (granted)
  GET  /api/nominations/results/download/?month=   the results as .xlsx
  GET  /api/nominations/cycles/             every month's window (superadmin)
  POST /api/nominations/cycles/             create or change one (superadmin)
  POST /api/nominations/cycles/announce/    publish or unpublish a month (superadmin)
  POST /api/nominations/cycles/clear/       undo one person's send (superadmin)
  POST /api/nominations/cycles/reset/       delete a whole month (superadmin, typed word)

Open to every signed-in employee, like Wishes - nominating a colleague is not
a tool somebody is granted.

**Who sees the results, and when.** Three answers, not two:

- the `NOMINATIONS_RESULTS` grant, or a superadmin: always, with the `by`
  list naming who nominated whom;
- every signed-in employee: only once a superadmin has **announced** that
  month (`Cycle.announced_at`), and **without** the `by` list - the counts
  are the announcement, who voted for whom is not;
- anybody else: not at all.

The announcement is the point of the cycle. A month's standings while it is
still running are a half-finished count that changes under people, and
publishing them turns the activity into a running scoreboard; a result is
published once, deliberately, by somebody who decided it was time.

The rules are the server's, the page only mirrors them: 2 to 10 colleagues a
round, each with 1 to 4 of the 8 values, nobody twice, never yourself, and
only people currently on the directory. A reason per colleague is optional.
The round's key is 'YYYY-MM' but the live round is `current_round()`, not the
calendar month -- an open cycle wins over the clock.

**There are TWO steps and they are two activities, not one form.** Step 1 is
the nominations above. Step 2 asks whether somebody wants to take a
resolution for the year and, if they say yes, what it is -- offered only once
their nominations are in, sent once of its own, and won by a different person
decided a different way. Step 1's winners are **counted** (most nominations
for a value, most in an office); step 2's winner is **recorded** by a super
admin after the March town hall, because nothing in this database can rank
one colleague's personal promise above another's. See `ResolutionView` and
`ResolutionAwardView`.

**Sending is once per employee per month.** The first PUT saves the set and
every later one is refused: a nomination is a thing somebody says about a
colleague, not a draft they keep adjusting as the month goes on, and a set
that can be rewritten until the last day is really only decided on the last
day. The page confirms before sending for the same reason -- a lock with no
confirmation in front of it is a trap rather than a rule.

**The people come from `accounts.PortalUser`, which IS the HRMS master.** It
is synced from HRMS with `EmpStatus: Active`, so there is no second roster to
keep in step here and nobody is typed in by hand - a colleague appears in the
picker because HRMS says they work here. Two consequences worth knowing:
somebody HRMS has not added yet cannot be nominated, and the ~50 people HRMS
holds no email address for can be nominated but cannot sign in to nominate
anyone themselves (see the participation endpoint, which counts them apart).
"""
import io
from datetime import date

from django.db import transaction
from django.core.cache import cache
from django.db.models import Count, Q
from django.http import HttpResponse
from django.utils import timezone
from rest_framework.response import Response

from accounts.auth import SessionRequiredAPIView, require_app, require_user
from accounts.models import AppKey, PortalUser

from accounts.moderation import log_activity
from config.tz import ist_day_start

from .models import (MAX_NOMINEES, MAX_REASON, MAX_RESOLUTION, MAX_VALUES,
                     MIN_NOMINEES, VALUE_KEYS, VALUES,
                     Cycle, Nomination, Resolution, ResolutionAward,
                     resolution_snapshot, snapshot)

PEOPLE_LIMIT = 20
# The whole directory in one answer, for a picker that filters in the
# browser. A ceiling rather than a page: ~690 people today, and a number this
# far above it exists only so an unbounded query can never be issued.
ALL_LIMIT = 5000


def this_month():
    return timezone.localdate().strftime('%Y-%m')


def current_round():
    """The round the form writes to, and the one the page opens on.

    **An open cycle wins over the calendar.** A round is a company-wide
    exercise somebody opens and closes -- running one in December and the
    next in January is normal, and so is a December round that closes on
    5 January. Keying the live round to `this_month()` meant the form
    silently moved to a new, empty round at midnight on the 31st while the
    one people were taking part in was still open.

    A cycle only takes over if it says when it runs, is inside that window,
    and has not been announced. Three deliberate narrowings:

    - **Dates required.** A row with a title and no dates is "open" by the
      no-row rule, so without this every named round ever created would be
      a candidate forever.
    - **Not announced.** A published round is finished; the next send
      belongs to the next round.
    - **Newest key wins** where two still overlap, so the answer is never
      arbitrary.

    With no dated cycle this returns `this_month()`, which is exactly what
    the tool did before cycles existed -- so an install that has not set a
    window sees no change at all.
    """
    today = timezone.localdate()
    for c in Cycle.objects.filter(announced_at__isnull=True).order_by('-month'):
        if (c.opens_on or c.closes_on) and c.is_open(today):
            return c.month
    return this_month()


def period_label(month):
    """What to call this round of nominations, or '' if nobody has named it.

    **Never the calendar month.** The activity is a company-wide exercise a
    super admin opens and closes, not something that happens every December,
    and printing "December 2026" across the page told every employee the
    opposite. A `Cycle.title` is the only name there is; where none is set
    the screens leave the period out of the sentence entirely rather than
    inventing one from the key.

    The 'YYYY-MM' key is still the identifier underneath -- it is what rows
    are stored against and what the admin picker tells rows apart by. It is
    simply not a label to show an employee.
    """
    c = Cycle.for_month(month)
    return (c.title or '').strip() if c else ''


def _for(label):
    """' for <name>' or '' -- so one sentence reads correctly either way."""
    return f' for {label}' if label else ''


def _in(label):
    return f' in {label}' if label else ''


def _person(u):
    return {'id': u.pk, 'name': u.name, 'employeeCode': u.employee_code,
            'department': u.department, 'designation': u.designation, 'location': u.location}


def _snapshot_person(n):
    """The nominee as the nomination recorded them, not as HRMS has them now.

    Falls back to the live row only where a column is blank, which after
    migration 0002 means a directory row that had no value for it either.
    """
    return {'id': n.nominee_id,
            'name': n.nominee_name or n.nominee.name,
            'employeeCode': n.nominee_code or n.nominee.employee_code,
            'department': n.nominee_department or n.nominee.department,
            'designation': n.nominee_designation or n.nominee.designation}


def _text(v):
    """A text field's value, or '' if what arrived was not text.

    **Never `str(v)`.** Both of these are read by people -- a reason is read
    out at the review, a resolution at the March town hall, and both go into
    the .xlsx -- and `str()` turns a JSON list, object or boolean into its
    Python repr and stores that: a resolution of `["x"]` was saved, happily
    and with a 200, as the eight characters `['x']`. Anything that is not a
    string is not a sentence somebody wrote, so it is dropped. The resolution
    is then refused by the empty check above it, which is the right answer.
    """
    return v.strip() if isinstance(v, str) else ''


def _err(msg, status=400):
    return Response({'error': msg}, status=status)


def _cycle_block(month):
    """What the page needs to know about this month's window.

    A month with no Cycle row is open with no closing date -- the behaviour
    before cycles existed. See Cycle's docstring for why absence is not a
    closed door.
    """
    c = Cycle.for_month(month)
    if c is None:
        return {'exists': False, 'title': '', 'opensOn': None, 'closesOn': None,
                'isOpen': True, 'whyShut': '', 'announced': False,
                'announcedAt': None, 'announcedBy': ''}
    return {
        'exists': True, 'title': c.title,
        'opensOn': c.opens_on.isoformat() if c.opens_on else None,
        'closesOn': c.closes_on.isoformat() if c.closes_on else None,
        'isOpen': c.is_open(), 'whyShut': c.why_shut(),
        'announced': c.announced,
        'announcedAt': c.announced_at.isoformat() if c.announced_at else None,
        'announcedBy': c.announced_by_name,
    }


def _resolution_block(user, month, nominated):
    """Where this person stands in the SECOND step.

    The two steps are separate activities with separate winners, so the page
    needs five facts, not one string:

    - `eligible` -- step 1 is done. **The resolution is only ever offered
      after the nominations are sent.** That is the order asked for and the
      server enforces it, so an employee cannot reach step 2 by guessing a
      URL and a half-finished participant cannot exist.
    - `answered` -- they have said yes or no, so stop asking.
    - `joined` -- what they said.
    - `text` / `locked` -- the promise, and whether it is sent.

    `locked` is `joined and text`, **never the bare existence of a row**: a
    decline is an answer somebody may change their mind about, a submitted
    promise is sent once like the nominations.
    """
    r = Resolution.objects.filter(month=month, user=user).first()
    return {
        'eligible': nominated,
        'answered': r is not None,
        'joined': bool(r and r.joined),
        'text': (r.text if r else '') or '',
        'locked': bool(r and r.took_one),
        'max': MAX_RESOLUTION,
        'answeredAt': r.updated_at.isoformat() if r else None,
    }


def _may_read_results(user, month):
    """(allowed, with_the_by_list).

    The grant reads any month in full. Everybody else reads an announced
    month without the `by` list, because the counts are what was announced
    and who nominated whom was never part of it.
    """
    if user.can_open(AppKey.NOMINATIONS_RESULTS):
        return True, True
    c = Cycle.for_month(month)
    return (bool(c and c.announced)), False


# ── The pulse: how the round is going, for EVERYBODY ────────────────────────
#
# Asked for on 30-12-2026 -- show the department standings the admin console
# already has on the page every employee opens, "so that it inspire EMP to
# fill ... everyone fill it early".
#
# **This is the one thing in this app that publishes participation to people
# without the grant, so what it may carry is a short list and the floor below
# is the whole of its safety.** Aggregates only: how many sent, by department.
# Never a name, never a pick, never a reason or a resolution, and never a
# list of who has NOT sent -- that last one is the one somebody would reach
# for next and it is a public list of colleagues to chase.
#
# `PULSE_MIN_DEPT` is not a tidiness rule, it is the privacy rule. A
# department of one that reads "1 of 1" says that named person nominated; a
# department of two at 50% narrows it to a pair. Below the floor a department
# is counted into the company total and ranked nowhere, and that includes the
# reader's OWN department -- the temptation is to make an exception there
# because "they know their own team", but a three-person team reading "1 of 3"
# where they are the 1 has learnt something about the other two.
#
# There is deliberately **no bottom five**. Ranking the leaders is an
# invitation; naming the stragglers is a different thing being done to people,
# it was not asked for, and a department at the foot of it is usually one
# whose people are on a plant floor rather than at a desk.
PULSE_MIN_DEPT = 5
PULSE_TOP = 5
PULSE_CACHE_SECONDS = 60
# How many people must have sent before the value shares are published at all.
# A round with one sender showing "Integrity 100%" is that person's own ticks
# read back out; the dilution is what makes the figure about the company
# rather than about somebody. Counted in PEOPLE, not rows -- one enthusiast
# sending eight nominations is still one opinion.
PULSE_MIN_VOICES = 5


def pulse_changed(month):
    """Drop the cached standings for a round whose nominations just moved.

    Called wherever a `Nomination` row is written or deleted. Without it the
    band is stale for up to a minute at the two moments it matters most: the
    instant somebody sends -- when it should show their own send having moved
    the figure, which is most of why it is on the page -- and just after a
    reset, when it would otherwise go on counting rows that no longer exist.
    """
    cache.delete(f'nom_pulse_{month}')


def _dept_name(v):
    """One spelling of a department, matching `participation()`."""
    return (v or '').strip() or 'Not stated'


def pulse(month, user):
    """Aggregate standings for the round, safe for every signed-in employee.

    Three cheap `GROUP BY`s and no per-person loop: this rides on `_form`,
    which every employee hits on every page load, so it must not be
    `participation()` (which walks all ~700 directory rows and every
    nomination to build what one admin screen needs). The company figures are
    cached for a minute; the caller's own department is resolved from that
    cached table rather than queried, so the cache cannot make one person's
    row disagree with the standings beside it.
    """
    cached = cache.get(f'nom_pulse_{month}')
    if cached is None:
        # Eligible = active, with an address they could sign in with. Same
        # rule as participation(): somebody HRMS holds no email for cannot
        # nominate anybody, so counting them would put a floor under every
        # share that no amount of nominating could lift.
        people = {}
        for r in (PortalUser.objects.filter(is_active=True)
                  .exclude(email='').exclude(email__isnull=True)
                  .values('department').annotate(n=Count('id'))):
            people[_dept_name(r['department'])] = people.get(_dept_name(r['department']), 0) + r['n']

        # Who has sent, by the department snapshotted on their own rows. The
        # snapshot, not the live directory, for the same reason the results
        # read it: a transfer must not move somebody's nomination between
        # departments after the fact.
        sent = {}
        for r in (Nomination.objects.filter(month=month)
                  .values('nominator_department')
                  .annotate(n=Count('nominator_id', distinct=True))):
            k = _dept_name(r['nominator_department'])
            sent[k] = sent.get(k, 0) + r['n']

        rows = []
        for name, n_people in people.items():
            n_sent = sent.get(name, 0)
            rows.append({'department': name, 'people': n_people, 'sent': n_sent,
                         'share': round(n_sent * 100 / n_people) if n_people else 0})
        # Ranked by share, then by how many people that share is of -- a
        # hundred-person department at 60% is a bigger thing than an
        # eight-person one at 63% and ordering on the percentage alone keeps
        # putting the small teams on top.
        ranked = sorted([r for r in rows if r['people'] >= PULSE_MIN_DEPT],
                        key=lambda r: (-r['share'], -r['people'], r['department']))
        for i, r in enumerate(ranked, 1):
            r['rank'] = i

        eligible = sum(people.values())
        total_sent = (Nomination.objects.filter(month=month)
                      .values('nominator_id').distinct().count())

        # Which values the company is actually mentioning. Tallied in Python
        # over one `values_list`, never in SQL: `Nomination.values` is a JSON
        # array and every way of asking a database what is inside one is
        # vendor-specific, which is the portable-ORM rule in CLAUDE.md -- it
        # would pass on SQLite here and behave differently on the MySQL both
        # servers run. A round is at most ~5,600 short lists and this is
        # cached, so the loop is cheaper than the portability risk.
        #
        # **The denominator is nominations, not people, and these shares do
        # NOT add up to 100.** Up to MAX_VALUES values are ticked on every
        # card, so a value's share is "this share of nominations mentioned
        # it". That is why the page draws bars and never a pie -- the parts
        # are not parts of one whole and a pie would state a falsehood about
        # them. Say "of nominations" wherever the figure is labelled.
        ticks = {k: 0 for k in VALUE_KEYS}
        n_rows = 0
        for picked in Nomination.objects.filter(month=month).values_list('values', flat=True):
            n_rows += 1
            for k in set(picked or ()):
                if k in ticks:
                    ticks[k] += 1
        enough = total_sent >= PULSE_MIN_VOICES
        value_rows = []
        if enough and n_rows:
            for v in VALUES:
                value_rows.append({'key': v['key'], 'name': v['name'], 'letter': v['letter'],
                                   'picks': ticks[v['key']],
                                   'share': round(ticks[v['key']] * 100 / n_rows)})
            value_rows.sort(key=lambda r: (-r['picks'], r['name']))
            for i, r in enumerate(value_rows, 1):
                r['rank'] = i
        today = (Nomination.objects.filter(
            month=month, created_at__gte=ist_day_start(timezone.localdate()))
            .values('nominator_id').distinct().count())
        cached = {
            'eligible': eligible, 'sent': total_sent,
            'share': round(total_sent * 100 / eligible) if eligible else 0,
            'today': today,
            'top': [{k: r[k] for k in ('department', 'people', 'sent', 'share', 'rank')}
                    for r in ranked[:PULSE_TOP]],
            'departments': len(ranked),
            'minDept': PULSE_MIN_DEPT,
            # All eight or none: a partial board would read as the missing
            # values having no mentions, when the truth is nobody has sent
            # enough yet. `nominations` is the denominator the shares are of.
            'values': value_rows,
            'nominations': n_rows,
            'minVoices': PULSE_MIN_VOICES,
            '_ranked': {r['department']: r for r in ranked},
        }
        cache.set(f'nom_pulse_{month}', cached, PULSE_CACHE_SECONDS)

    out = {k: v for k, v in cached.items() if not k.startswith('_')}
    # The reader's own department, which is the part that makes any of this
    # personal -- and it is sent whether or not it reached the top five,
    # because "you are 7th, two behind Quality" is the sentence that gets
    # somebody to nudge their team.
    mine = _dept_name(user.department)
    row = cached['_ranked'].get(mine)
    out['mine'] = ({**row, 'ranked': True} if row else
                   {'department': mine, 'ranked': False})
    return out


def _form(user):
    month = current_round()
    mine = (Nomination.objects.filter(month=month, nominator=user)
            .select_related('nominee').order_by('id'))
    saved = max((n.updated_at for n in mine), default=None)
    return {
        'month': month, 'monthLabel': period_label(month),
        'values': VALUES, 'min': MIN_NOMINEES, 'max': MAX_NOMINEES, 'maxValues': MAX_VALUES,
        'maxReason': MAX_REASON, 'maxResolution': MAX_RESOLUTION,
        'nominations': [{'person': _person(n.nominee), 'values': n.values, 'reason': n.reason}
                        for n in mine],
        # The second step, as its own block. `locked` below is step ONE's
        # lock and the two are deliberately different facts: somebody can be
        # finished with the nominations and not have answered this yet, which
        # is in fact the normal state the moment they press send.
        'resolution': _resolution_block(user, month, bool(mine)),
        'savedAt': saved.isoformat() if saved else None,
        # Sent once, and that is the whole of it -- the page renders
        # read-only on this and the PUT below refuses on the same fact.
        'locked': bool(mine),
        'canSeeResults': user.can_open(AppKey.NOMINATIONS_RESULTS),
        # Every employee gets the Results tab once the month is announced,
        # and nothing else: the page asks the server again and the server
        # decides again. This only says whether to draw the tab.
        'resultsPublic': _may_read_results(user, month)[0],
        'canManage': bool(user.is_superadmin),
        'cycle': _cycle_block(month),
        'me': _person(user),
        # How the round is going, for everybody. Aggregates only -- see
        # pulse() for what may and may not be in here.
        'pulse': pulse(month, user),
    }


class MyNominationsView(SessionRequiredAPIView):
    def get(self, request):
        user, err = require_user(request)
        if err:
            return err
        return Response(_form(user))

    def put(self, request):
        user, err = require_user(request)
        if err:
            return err
        month = current_round()

        # Already sent beats every other refusal: it is the one about THEM,
        # and telling somebody the month has closed when the real answer is
        # that they took part three weeks ago helps nobody.
        if Nomination.objects.filter(month=month, nominator=user).exists():
            return _err(f'You have already sent your nominations{_for(period_label(month))}. '
                        f'They cannot be changed.')

        cycle = Cycle.for_month(month)
        if cycle is not None and not cycle.is_open():
            # The server is the authority on the window, not the page: a tab
            # left open since yesterday would otherwise still save.
            return _err(cycle.why_shut() or 'Nominations are closed for this month.')

        rows = (request.data or {}).get('nominations')
        if not isinstance(rows, list):
            return _err('Send the colleagues you are nominating.')
        if not MIN_NOMINEES <= len(rows) <= MAX_NOMINEES:
            return _err(f'Nominate at least {MIN_NOMINEES} and at most {MAX_NOMINEES} colleagues.')

        picks = []
        for row in rows:
            # A row has to BE an object. `(row or {})` only guards null, so a
            # bare string or number in the list reached `.get` and came back
            # as an unhandled AttributeError -- a 500 where the answer is a
            # 400. No page sends that, but the server is the authority and a
            # malformed body is a refusal, not a crash.
            if not isinstance(row, dict):
                return _err('Pick each colleague from the list.')
            try:
                pid = int(row.get('id'))
            except (TypeError, ValueError):
                return _err('Pick each colleague from the list.')
            if pid == user.pk:
                return _err('You cannot nominate yourself.')
            if pid in [p for p, _, _ in picks]:
                return _err('Each colleague can be nominated only once.')
            values = row.get('values')
            if not isinstance(values, list) or not values:
                return _err('Tick at least one value for every colleague.')
            if len(set(values)) != len(values) or any(v not in VALUE_KEYS for v in values):
                return _err('Pick the values from the list.')
            if len(values) > MAX_VALUES:
                return _err(f'Tick at most {MAX_VALUES} values for each colleague.')
            reason = _text(row.get('reason'))[:MAX_REASON]
            # keep the page's order for the values
            picks.append((pid, [k for k in VALUE_KEYS if k in values], reason))

        people = {u.pk: u for u in PortalUser.objects.filter(pk__in=[p for p, _, _ in picks], is_active=True)}
        if len(people) != len(picks):
            return _err('One of those colleagues is not on the directory any more. Pick again.')

        # **No resolution is read here.** It is the second step now, with its
        # own endpoint, its own send and its own winner -- see ResolutionView.
        # A `resolution` key in this body is ignored rather than refused, so
        # an older bundle still nominates successfully instead of being told
        # off for sending a field that used to be required.

        # Still atomic, and the delete stays: nothing should be able to leave
        # half a set behind, and the guard above is the only thing making the
        # delete a no-op. Belt and braces on a table nobody can correct.
        with transaction.atomic():
            Nomination.objects.filter(month=month, nominator=user).delete()
            Nomination.objects.bulk_create([
                Nomination(month=month, nominator=user, nominee=people[pid], values=values,
                           reason=reason, **snapshot(people[pid], user))
                for pid, values, reason in picks])
        # Before _form, so the band this answer carries already counts them.
        pulse_changed(month)
        return Response(_form(user))


class ResolutionView(SessionRequiredAPIView):
    """The SECOND step: do you want to take a resolution, and what is it.

    A different activity from the nominations, deliberately: its own send,
    its own lock, and its own winner, which is `ResolutionAward` and is
    decided by people rather than counted. Step 1 asks somebody to say
    something about colleagues; step 2 asks them to promise something about
    themselves. Running them as one form made the second half look like a
    field on the first, and the field most people scrolled past.

    GET  -> the same block `me/` carries, so one shape, one reader.
    PUT  {join: false}              -> recorded, and the page stops asking.
    PUT  {join: true, text: "..."}  -> the promise, sent once.

    **The nominations must be in first.** That is the order asked for, and
    checking it here is what makes it true rather than a sequence the page
    happens to render -- otherwise anybody could reach step 2 with a crafted
    request and the participation figures would carry people who took a
    resolution and nominated nobody.
    """

    def get(self, request):
        user, err = require_user(request)
        if err:
            return err
        month = current_round()
        nominated = Nomination.objects.filter(month=month, nominator=user).exists()
        return Response({'month': month, 'monthLabel': period_label(month),
                         'cycle': _cycle_block(month),
                         'resolution': _resolution_block(user, month, nominated)})

    def put(self, request):
        user, err = require_user(request)
        if err:
            return err
        month = current_round()
        data = request.data or {}

        existing = Resolution.objects.filter(month=month, user=user).first()
        # Sent once, like the nominations, and for the same reason -- but
        # ONLY a real promise locks. A decline is an answer somebody is
        # allowed to think better of.
        if existing is not None and existing.took_one:
            return _err(f'You have already sent your resolution{_for(period_label(month))}. '
                        f'It cannot be changed.')

        if not Nomination.objects.filter(month=month, nominator=user).exists():
            return _err('Send your nominations first — the resolution is the second step.')

        cycle = Cycle.for_month(month)
        if cycle is not None and not cycle.is_open():
            return _err(cycle.why_shut() or 'This round is closed.')

        join = data.get('join')
        if not isinstance(join, bool):
            return _err('Say whether you want to take a resolution this year.')

        if not join:
            Resolution.objects.update_or_create(
                month=month, user=user,
                defaults={'joined': False, 'text': '', **resolution_snapshot(user)})
            log_activity(user, 'updated', object_type='resolution', request=request,
                         summary=f'Chose not to take a resolution for {period_label(month) or month}')
            return Response(_resolution_block(user, month, True))

        text = _text(data.get('text'))
        if not text:
            # They said yes, so there has to be something written. Refused
            # before anything is stored, so a blank box costs them nothing
            # and the question is still open when the page comes back.
            return _err('Write your resolution for the year ahead.')
        if len(text) > MAX_RESOLUTION:
            return _err(f'Keep the resolution under {MAX_RESOLUTION} characters.')

        Resolution.objects.update_or_create(
            month=month, user=user,
            defaults={'joined': True, 'text': text, **resolution_snapshot(user)})
        log_activity(user, 'created', object_type='resolution', request=request,
                     summary=f'Took a resolution for {period_label(month) or month}')
        return Response(_resolution_block(user, month, True))


class PeopleView(SessionRequiredAPIView):
    """Colleagues to nominate. Always the live HRMS directory, always active
    people, and never the caller themselves.

    **`?all=1` returns the whole directory in one answer**, which is what the
    picker uses. Seven hundred rows of name, code and designation is a small
    payload fetched once, and filtering it in the browser makes picking a
    colleague instant -- a debounced request per keystroke made choosing a
    name feel like querying a database, which is not what somebody naming a
    colleague is doing. `?q=` is kept for anything that wants the server to
    do the matching.

    This used to be browsable one department at a time. It is **by name
    now**: people think of a colleague by their name, not by which department
    HRMS files them under, and the department column is inconsistent enough
    (29 head-office records are blank) that browsing it hid people.
    """

    def get(self, request):
        user, err = require_user(request)
        if err:
            return err
        qs = PortalUser.objects.filter(is_active=True).exclude(pk=user.pk)
        if (request.query_params.get('all') or '') in ('1', 'true', 'yes'):
            rows = qs.order_by('name')[:ALL_LIMIT]
            return Response([_person(u) for u in rows])
        q = (request.query_params.get('q') or '').strip()
        if len(q) < 2:
            return Response([])
        qs = qs.filter(Q(name__icontains=q) | Q(employee_code__icontains=q)
                       | Q(designation__icontains=q))
        return Response([_person(u) for u in qs.order_by('name')[:PEOPLE_LIMIT]])


def _months():
    have = set(Nomination.objects.values_list('month', flat=True).distinct())
    have.add(current_round())
    # `label` is the cycle's name and is blank until somebody sets one; the
    # picker falls back to `key` so two unnamed rounds are still tellable
    # apart. An employee never sees this list -- it is the results and admin
    # screens choosing which round to read.
    return [{'key': m, 'label': period_label(m)} for m in sorted(have, reverse=True)]


def value_winners(ranked):
    """The top-voted person for each of the eight values.

    A tie returns **everybody tied**, never one of them picked by sort
    order. Two people on four votes each for Integrity is a real outcome and
    the screen has to be able to say so -- quietly returning the first would
    hand somebody an award the data does not give them, and nothing
    afterwards could tell that it had happened.

    A value nobody was nominated for returns an empty list rather than being
    left out, so all eight always render and 'nobody yet' is visible.
    """
    out = []
    for v in VALUES:
        top = max((r['values'].get(v['key'], 0) for r in ranked), default=0)
        people = ([{'person': r['person'], 'count': top} for r in ranked
                   if r['values'].get(v['key'], 0) == top] if top > 0 else [])
        out.append({'value': v, 'top': top, 'tied': len(people) > 1, 'people': people})
    return out


# The three Stars the launch plan announces beside the value winners:
# "Winners: Sales, Head Office and Plant Stars". Which one somebody is in
# comes from their EMPLOYEE CODE, not their location column -- the same
# decision the attendance tool had to make, and for the same measured
# reason: of 83 HO-coded people only 40 carry location DELHI-HO, 29 are
# blank, and location DELHI is mostly field sales. The code is the only
# thing right for all of them. `NA` is head office too (see
# ATTENDANCE_HO_CODE_PREFIX, which is the list `HO,NA`).
#
# Plant is deliberately the REMAINDER rather than a prefix list: the signed
# roster carries RK and C codes and four hundred people the portal has
# never seen, so a list would quietly drop whoever HR codes differently
# next. Everybody lands in exactly one Star.
STAR_GROUPS = [
    {'key': 'sales', 'name': 'Sales Star', 'prefixes': ('SL',)},
    {'key': 'ho', 'name': 'Head Office Star', 'prefixes': ('HO', 'NA')},
    {'key': 'plant', 'name': 'Plant Star', 'prefixes': ()},      # everything else
]


def star_group(code):
    """Which Star a person competes for, from their employee code."""
    c = (code or '').strip().upper()
    for g in STAR_GROUPS:
        if g['prefixes'] and c.startswith(g['prefixes']):
            return g['key']
    return 'plant'


def group_winners(ranked):
    """The most-nominated person in each of Sales, Head Office and Plant.

    Same two rules as `value_winners`: a tie returns **everybody tied**, and
    a group nobody was nominated in returns an empty list rather than being
    left out, so all three always render.

    This counts total nominations, not any one value -- it is the "who did
    this office thank most" question, which is a different one from "who
    best lives Integrity", and both get announced.
    """
    out = []
    for g in STAR_GROUPS:
        mine = [r for r in ranked if star_group(r['person'].get('employeeCode')) == g['key']]
        top = max((r['count'] for r in mine), default=0)
        people = ([{'person': r['person'], 'count': r['count']} for r in mine
                   if r['count'] == top] if top > 0 else [])
        out.append({'group': {'key': g['key'], 'name': g['name']},
                    'top': top, 'tied': len(people) > 1, 'people': people,
                    'nominated': len(mine)})
    return out


def resolution_step(month, with_text=True):
    """The second step's standings: who took part, and who won.

    **The winner is read, never derived.** There is no figure anywhere in
    this database that could rank one colleague's personal promise above
    another's -- that judgement happens at the town hall -- so this returns
    whatever a super admin recorded afterwards and nothing else. Step 1's
    winners are the opposite: counted from the nominations and stored
    nowhere.

    `with_text` follows the same switch as `by`: the **award** is published
    to everybody on an announced round, because somebody who won is being
    named out loud and their promise is the reason -- while everybody
    else's promise stays with the grant. A winner's words are an
    announcement; forty other people's are not.
    """
    rows = list(Resolution.objects.filter(month=month).select_related('user').order_by('user_name'))
    took = [r for r in rows if r.took_one]
    awards = [{'name': a.user_name or a.user.name,
               'employeeCode': a.user_code or a.user.employee_code,
               'department': a.user_department or a.user.department,
               'text': a.resolution_text, 'note': a.note,
               'decidedAt': a.decided_at.isoformat() if a.decided_at else None,
               'decidedBy': a.decided_by_name}
              for a in (ResolutionAward.objects.filter(month=month)
                        .select_related('user').order_by('id'))]
    return {
        'counts': {'answered': len(rows), 'took': len(took),
                   'declined': sum(1 for r in rows if not r.joined)},
        # Everybody's promise, grant-only -- see the docstring.
        'people': ([{'name': r.user_name or r.user.name,
                     'employeeCode': r.user_code or r.user.employee_code,
                     'department': r.user_department or r.user.department,
                     'text': r.text}
                    for r in took] if with_text else []),
        'awards': awards,
        # So a screen can say "not decided yet" rather than drawing an empty
        # board that reads like nobody took part.
        'decided': bool(awards),
    }


def results(month, with_by=True):
    rows = {}
    totals = {k: 0 for k in VALUE_KEYS}
    nominators = set()
    qs = (Nomination.objects.filter(month=month)
          .select_related('nominee', 'nominator').order_by('nominee_name', 'nominator_name'))
    for n in qs:
        nominators.add(n.nominator_id)
        r = rows.setdefault(n.nominee_id, {'person': _snapshot_person(n), 'count': 0,
                                           'values': {k: 0 for k in VALUE_KEYS}, 'by': []})
        r['count'] += 1
        for v in n.values:
            if v in r['values']:
                r['values'][v] += 1
                totals[v] += 1
        r['by'].append({'name': n.nominator_name or n.nominator.name,
                        'employeeCode': n.nominator_code or n.nominator.employee_code,
                        'department': n.nominator_department or n.nominator.department,
                        'values': n.values, 'reason': n.reason})
    ranked = sorted(rows.values(), key=lambda r: (-r['count'], -sum(r['values'].values()), r['person']['name']))
    winners = value_winners(ranked)
    stars = group_winners(ranked)
    # Resolutions are personal promises, not part of the announcement, so
    # they ride with `by` -- the grant sees them, an employee reading an
    # announced round does not. Same reason and the same switch.
    rez = []
    if with_by:
        rez = [{'name': r.user_name or r.user.name,
                'employeeCode': r.user_code or r.user.employee_code,
                'department': r.user_department or r.user.department,
                'text': r.text}
               for r in (Resolution.objects.filter(month=month)
                         .select_related('user').order_by('user_name'))]
    if not with_by:
        # The counts are what gets announced; who nominated whom is not part
        # of it. Dropped here rather than hidden on the page, so a reader of
        # the network tab learns no more than a reader of the screen.
        # `reason` goes with it: it names a colleague and says what they did,
        # which is the nominator's words about them, not a published count.
        ranked = [{k: val for k, val in r.items() if k != 'by'} for r in ranked]
    return {
        'resolutions': rez,
        # The second step, answered beside the first but never mixed into it:
        # different activity, different winner, decided a different way.
        'resolutionStep': resolution_step(month, with_text=with_by),
        'month': month, 'monthLabel': period_label(month), 'months': _months(), 'values': VALUES,
        'counts': {'nominators': len(nominators), 'nominees': len(rows),
                   'nominations': sum(r['count'] for r in ranked)},
        'valueTotals': totals,
        'winners': winners,
        'stars': stars,
        'withBy': with_by,
        'cycle': _cycle_block(month),
        'rows': ranked,
    }


def participation(month):
    """Who has taken part, and who has not, by department.

    The point of a company-wide activity is how many people joined in, and
    that is not answerable from the results: somebody who nominated nobody
    leaves no row at all. The people with **no email address** are counted
    separately and never listed as not having taken part, because they cannot
    sign in to the intranet to nominate anybody -- calling them non-starters
    would be a reminder list naming colleagues nobody can chase.
    """
    # What each person sent, grouped by who sent it. One query, read from the
    # snapshot so a closed month still reads correctly.
    sent = {}
    for n in (Nomination.objects.filter(month=month)
              .select_related('nominee').order_by('nominee_name')):
        row = sent.setdefault(n.nominator_id, {'at': n.updated_at, 'picks': []})
        row['picks'].append({'person': _snapshot_person(n), 'values': n.values,
                             'reason': n.reason})
        row['at'] = max(row['at'], n.updated_at)

    # Step 2's answers, in one query beside the picks. Three states, not
    # two: took one, said no, and never asked -- which is why the row
    # carries `resolutionAnswered` as well as the text.
    answers = {r.user_id: r for r in Resolution.objects.filter(month=month)}

    depts, no_email, people = {}, 0, []
    for u in PortalUser.objects.filter(is_active=True).order_by('name'):
        if not (u.email or '').strip():
            no_email += 1
            continue
        key = (u.department or '').strip() or 'Not stated'
        d = depts.setdefault(key, {'department': key, 'people': 0, 'nominated': 0})
        d['people'] += 1
        mine = sent.get(u.pk)
        if mine:
            d['nominated'] += 1
        people.append({**_person(u), 'department': key,
                       'submitted': bool(mine),
                       'sentAt': mine['at'].isoformat() if mine else None,
                       'picks': mine['picks'] if mine else [],
                       'resolution': (answers[u.pk].text if u.pk in answers else ''),
                       'resolutionAnswered': u.pk in answers,
                       'resolutionJoined': bool(u.pk in answers and answers[u.pk].joined)})
    for d in depts.values():
        d['share'] = round(d['nominated'] * 100 / d['people']) if d['people'] else 0
    eligible = len(people)
    done = sum(1 for p in people if p['submitted'])
    return {
        'month': month, 'monthLabel': period_label(month), 'months': _months(),
        'counts': {'eligible': eligible, 'nominated': done,
                   'yetToNominate': eligible - done, 'noEmail': no_email,
                   # Step 2, counted apart from step 1 on purpose: somebody
                   # can be finished with the nominations and have answered
                   # nothing here, which is the normal state right after
                   # sending. `resolutions` stays the "took one" figure so
                   # the existing tile keeps meaning what it meant.
                   'resolutions': sum(1 for p in people if p['resolution']),
                   'resolutionAnswered': sum(1 for p in people if p['resolutionAnswered']),
                   'resolutionDeclined': sum(1 for p in people
                                             if p['resolutionAnswered'] and not p['resolutionJoined']),
                   'share': round(done * 100 / eligible) if eligible else 0},
        'departments': sorted(depts.values(), key=lambda d: (-d['share'], d['department'])),
        # Everybody who can take part, submitted or not, each carrying what
        # they sent. The screen filters this; it is not re-asked per filter,
        # so a search cannot disagree with the counts above it.
        'people': people,
    }


def _month_param(request):
    m = (request.query_params.get('month') or '').strip()
    # Defaults to the live round, not the calendar month, so Results and
    # Taking part open on the one people are actually in.
    return m if len(m) == 7 and m[4] == '-' and m[:4].isdigit() and m[5:].isdigit() else current_round()


class ResultsView(SessionRequiredAPIView):
    """The grant reads any month in full; everybody else reads an announced
    month without the `by` list. See _may_read_results."""

    def get(self, request):
        user, err = require_user(request)
        if err:
            return err
        month = _month_param(request)
        allowed, with_by = _may_read_results(user, month)
        if not allowed:
            return _err('The results for this month have not been announced yet.', status=403)
        return Response(results(month, with_by=with_by))


class ParticipationView(SessionRequiredAPIView):
    def get(self, request):
        _user, err = require_app(request, AppKey.NOMINATIONS_RESULTS)
        if err:
            return err
        return Response(participation(_month_param(request)))


def _superadmin(request):
    """Cycle control is superadmin only.

    Deliberately not a new AppKey: opening and closing the company's
    nomination window and deciding when a result becomes public is an
    administrator's act, not a tool somebody is granted. The
    NOMINATIONS_RESULTS grant lets P&C *read* the standings early, which is
    a different question and already has its own answer.
    """
    user, err = require_user(request)
    if err:
        return None, err
    if not user.is_superadmin:
        return None, _err('Only a super admin can change the nomination cycles.', status=403)
    return user, None


def _cycle_row(c):
    return {
        'month': c.month, 'monthLabel': period_label(c.month), 'title': c.title,
        'opensOn': c.opens_on.isoformat() if c.opens_on else None,
        'closesOn': c.closes_on.isoformat() if c.closes_on else None,
        'isOpen': c.is_open(), 'whyShut': c.why_shut(),
        'announced': c.announced,
        'announcedAt': c.announced_at.isoformat() if c.announced_at else None,
        'announcedBy': c.announced_by_name,
        'nominations': Nomination.objects.filter(month=c.month).count(),
        # Step 2's rows, counted separately so the Setup screen can enable
        # Reset on a round whose nominations are already gone. Without these
        # a round left holding only resolutions could not be cleaned up from
        # the UI at all -- the button read "nothing to delete" over a table
        # with forty rows in it.
        'resolutions': Resolution.objects.filter(month=c.month).count(),
        'awards': ResolutionAward.objects.filter(month=c.month).count(),
    }


def _a_date(value, field):
    """A 'YYYY-MM-DD' from the page, or None. Raises ValueError on junk --
    a date nobody can read must not be stored as 'no bound', which would
    silently leave the window open."""
    v = (value or '').strip()
    if not v:
        return None
    try:
        return date(int(v[:4]), int(v[5:7]), int(v[8:10]))
    except (TypeError, ValueError, IndexError):
        raise ValueError(f'{field} is not a date the server can read.')


class CyclesView(SessionRequiredAPIView):
    """List every month's window, and create or change one."""

    def get(self, request):
        _user, err = _superadmin(request)
        if err:
            return err
        have = {c.month: c for c in Cycle.objects.all()}
        # Every month that has nominations in it, plus this one, so a month
        # somebody nominated in before any cycle existed is still listed and
        # can be given a window and announced.
        months = (set(have) | set(Nomination.objects.values_list('month', flat=True))
                  | {this_month(), current_round()})
        rows = []
        for m in sorted(months, reverse=True):
            c = have.get(m) or Cycle(month=m)
            rows.append(_cycle_row(c))
        return Response({'cycles': rows, 'thisMonth': this_month(),
                         'currentRound': current_round()})

    def post(self, request):
        user, err = _superadmin(request)
        if err:
            return err
        data = request.data or {}
        month = (data.get('month') or '').strip()
        if not (len(month) == 7 and month[4] == '-' and month[:4].isdigit() and month[5:].isdigit()):
            return _err('Pick the month as YYYY-MM.')
        try:
            opens = _a_date(data.get('opensOn'), 'The opening date')
            closes = _a_date(data.get('closesOn'), 'The closing date')
        except ValueError as e:
            return _err(str(e))
        if opens and closes and closes < opens:
            return _err('The closing date cannot be before the opening date.')

        c, made = Cycle.objects.update_or_create(
            month=month,
            defaults={'title': (data.get('title') or '').strip()[:200],
                      'opens_on': opens, 'closes_on': closes})
        log_activity(user, 'created' if made else 'updated', obj=c, request=request,
                     summary=f'Nominations cycle {month}: '
                             f'{opens or "no start"} to {closes or "no end"}')
        return Response(_cycle_row(c))


class AnnounceView(SessionRequiredAPIView):
    """Publish a month's results to every employee, or take them back."""

    def post(self, request):
        user, err = _superadmin(request)
        if err:
            return err
        data = request.data or {}
        month = (data.get('month') or '').strip()
        if not (len(month) == 7 and month[4] == '-'):
            return _err('Pick the month as YYYY-MM.')
        on = bool(data.get('announce', True))
        c, _made = Cycle.objects.get_or_create(month=month)
        if on and not Nomination.objects.filter(month=month).exists():
            return _err('There are no nominations in that month to announce.')
        c.announced_at = timezone.now() if on else None
        c.announced_by_name = (user.name or '') if on else ''
        c.save(update_fields=['announced_at', 'announced_by_name', 'updated_at'])
        log_activity(user, 'approved' if on else 'rejected', obj=c, request=request,
                     summary=f'Nominations {month} results '
                             f'{"announced to everybody" if on else "taken back from everybody"}')
        return Response(_cycle_row(c))


def _not_while_announced(c, what):
    """Refuse to change a month whose results are already published.

    Deleting nominations out from under an announcement leaves a published
    result describing a count that no longer exists, and nothing afterwards
    could say that had happened. Taking the announcement back first is one
    press and makes the sequence deliberate.
    """
    if c is not None and c.announced:
        return _err(f'{what} after the results were announced would change what people have '
                    f'already been shown. Take the announcement back first.')
    return None


class ClearPersonView(SessionRequiredAPIView):
    """Undo one employee's round, so they can take part again.

    Sending is once a round and there is no unlock anywhere else, so this is
    the answer to the mis-click -- which, across ~690 people, happens.

    **It clears BOTH steps, and it has to.** It cleared the nominations alone
    at first, which was right when the resolution was a field on the same
    form and wrong the moment it became a step with its own send-once lock:
    a cleared person came back to a step 2 they could neither change nor
    re-answer, and with no nominations in the round their own promise was not
    even shown to them (`eligible` is false without them). "They can send
    again" has to mean both sends or it is not true.

    Their award goes with it for the same reason -- it is a statement about a
    resolution that is being deleted.
    """

    def post(self, request):
        actor, err = _superadmin(request)
        if err:
            return err
        data = request.data or {}
        month = (data.get('month') or '').strip()
        try:
            pid = int(data.get('personId'))
        except (TypeError, ValueError):
            return _err('Pick the colleague whose nominations should be cleared.')
        if not (len(month) == 7 and month[4] == '-'):
            return _err('Pick the month as YYYY-MM.')

        shut = _not_while_announced(Cycle.for_month(month), 'Clearing a submission')
        if shut:
            return shut

        person = PortalUser.objects.filter(pk=pid).first()
        if person is None:
            return _err('That colleague is not on the directory.')
        rows = Nomination.objects.filter(month=month, nominator=person)
        rez = Resolution.objects.filter(month=month, user=person)
        awards = ResolutionAward.objects.filter(month=month, user=person)
        n, n_rez, n_awards = rows.count(), rez.count(), awards.count()
        if not (n or n_rez or n_awards):
            return _err(f'{person.name} has not sent anything{_for(period_label(month))}.')
        with transaction.atomic():
            awards.delete()
            rez.delete()
            rows.delete()
        pulse_changed(month)
        log_activity(actor, 'deleted', obj=person, request=request,
                     summary=f'Cleared {person.name}\'s round for {period_label(month) or month}: '
                             f'{n} nominations and {n_rez} resolutions, so they can take part again')
        return Response({'cleared': n, 'resolutions': n_rez, 'awards': n_awards,
                         'person': _person(person), 'month': month})


class ResolutionAwardView(SessionRequiredAPIView):
    """Record who won the second step, as decided at the town hall.

    **This writes down a decision; it does not make one.** Nothing here
    ranks anybody -- a super admin names the colleague the town hall chose
    and may write why, and the row keeps who recorded it. That is the only
    honest mechanism available, because no figure in this database can rank
    one personal promise above another, and the alternative shape -- a
    "kept it" tick on everybody's resolution -- is a judgement the tool
    would be forming about a colleague rather than a minute of a meeting.

    POST {month, personId, note}          -> award it
    POST {month, personId, remove: true}  -> take it back

    Several people can be awarded in one round; the same person cannot be
    awarded twice. **The award may be recorded on an announced round**,
    unlike `clear/` and `reset/`: the town hall happens in March, months
    after the counts were published, so refusing it there would make the
    whole thing unrecordable.
    """

    def post(self, request):
        actor, err = _superadmin(request)
        if err:
            return err
        data = request.data or {}
        month = (data.get('month') or '').strip()
        if not (len(month) == 7 and month[4] == '-'):
            return _err('Pick the round as YYYY-MM.')
        try:
            pid = int(data.get('personId'))
        except (TypeError, ValueError):
            return _err('Pick the colleague who won.')

        person = PortalUser.objects.filter(pk=pid).first()
        if person is None:
            return _err('That colleague is not on the directory.')

        if data.get('remove') is True:
            gone, _ = ResolutionAward.objects.filter(month=month, user=person).delete()
            if not gone:
                return _err(f'{person.name} has no resolution award{_in(period_label(month))}.')
            log_activity(actor, 'deleted', obj=person, request=request,
                         summary=f'Took back the resolution award for {person.name}, '
                                 f'{period_label(month) or month}')
            return Response(resolution_step(month))

        r = Resolution.objects.filter(month=month, user=person).first()
        if r is None or not r.took_one:
            # The award is for a promise somebody made. Awarding it to
            # somebody who never took one would publish a winner with no
            # resolution under their name, which is the one thing the board
            # exists to show.
            return _err(f'{person.name} did not take a resolution{_in(period_label(month))}.')

        ResolutionAward.objects.update_or_create(
            month=month, user=person,
            defaults={'note': _text(data.get('note'))[:MAX_RESOLUTION],
                      # Snapshotted: the award is published and read out, so
                      # it must still say what they promised whatever happens
                      # to the row it came from.
                      'resolution_text': r.text,
                      'decided_by_name': actor.name or '',
                      **resolution_snapshot(person)})
        log_activity(actor, 'created', obj=person, request=request,
                     summary=f'Resolution award for {period_label(month) or month}: {person.name}')
        return Response(resolution_step(month))


class ResetCycleView(SessionRequiredAPIView):
    """Delete a round: every nomination, every resolution, every award.

    **The typed word is the guard**, the same shape as the NPD tracker's
    reset: this is not recoverable and a button somebody can reach by
    mis-aiming is not enough in front of it. The Cycle row itself is kept --
    its dates and its title are not the thing being thrown away.

    **It used to delete the nominations only, and that was wrong.** Reported
    from use on 29-12-2026: resetting a round left every resolution behind,
    so the round read as nobody having nominated and forty people having
    made promises, the .xlsx still listed all of them, and the award board
    still named a winner for a round that had been emptied. Worse, the count
    this view refuses on was the nomination count, so once the nominations
    were gone the round could not be reset a second time to clear the rest --
    it answered "nothing to delete" over two full tables.

    So reset means the round, not one of its steps. The three deletes are in
    one transaction and in dependency order (awards point at resolutions,
    which are the thing the award is about), and the activity log records all
    three figures rather than the one it used to.
    """

    def post(self, request):
        actor, err = _superadmin(request)
        if err:
            return err
        data = request.data or {}
        month = (data.get('month') or '').strip()
        if not (len(month) == 7 and month[4] == '-'):
            return _err('Pick the month as YYYY-MM.')
        if (data.get('confirm') or '') != 'RESET':
            return _err('Type RESET to confirm. This cannot be undone.')

        shut = _not_while_announced(Cycle.for_month(month), 'Deleting a month')
        if shut:
            return shut

        rows = Nomination.objects.filter(month=month)
        rez = Resolution.objects.filter(month=month)
        awards = ResolutionAward.objects.filter(month=month)
        n, n_rez, n_awards = rows.count(), rez.count(), awards.count()
        # Refuses only when ALL of it is empty. Counting nominations alone is
        # what made a half-reset round impossible to finish clearing.
        if not (n or n_rez or n_awards):
            return _err(f'There is nothing to delete{_in(period_label(month))}.')
        people = rows.values('nominator_id').distinct().count()
        with transaction.atomic():
            awards.delete()     # they are about the resolutions below
            rez.delete()
            rows.delete()
        pulse_changed(month)
        log_activity(actor, 'deleted', object_type='cycle', request=request,
                     summary=f'RESET {period_label(month) or month}: deleted {n} nominations sent by '
                             f'{people} colleagues, {n_rez} resolutions and {n_awards} awards')
        return Response({'deleted': n, 'people': people, 'month': month,
                         'resolutions': n_rez, 'awards': n_awards})


def workbook(data):
    import openpyxl
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = openpyxl.Workbook()
    head_fill = PatternFill('solid', fgColor='FDE68A')
    names = [f"{v['letter']} - {v['name']}" for v in VALUES]

    def sheet(ws, title, header, widths):
        ws['A1'] = ('UPLIFT Stars'
                    + (f" - {data['monthLabel']}" if data.get('monthLabel') else ''))
        ws['A1'].font = Font(bold=True, size=14, color='92400E')
        ws['A2'] = title
        ws['A2'].font = Font(italic=True, color='64748B')
        for i, (h, w) in enumerate(zip(header, widths), start=1):
            c = ws.cell(row=4, column=i, value=h)
            c.font = Font(bold=True, color='78350F')
            c.fill = head_fill
            c.alignment = Alignment(wrap_text=True, vertical='center')
            ws.column_dimensions[get_column_letter(i)].width = w
        ws.freeze_panes = 'A5'

    ws0 = wb.active
    ws0.title = 'Value winners'
    sheet(ws0, 'The most-nominated person for each value. A tie lists everybody tied — '
               'it is not broken here.',
          ['Value', 'Winner', 'Employee code', 'Department', 'Votes for this value'],
          [26, 26, 15, 24, 20])
    for w in data.get('winners', []):
        if not w['people']:
            ws0.append([w['value']['name'], 'Nobody nominated for this value yet', '', '', 0])
            continue
        for person in w['people']:
            p = person['person']
            ws0.append([w['value']['name'] + (' (tie)' if w['tied'] else ''),
                        p['name'], p['employeeCode'], p['department'], person['count']])

    wsS = wb.create_sheet('Sales, HO and Plant Stars')
    sheet(wsS, 'The most-nominated person in each, by employee code (SL / HO+NA / the rest). '
               'A tie lists everybody tied.',
          ['Star', 'Winner', 'Employee code', 'Department', 'Nominations', 'People nominated in this group'],
          [22, 26, 15, 24, 14, 28])
    for g in data.get('stars', []):
        if not g['people']:
            wsS.append([g['group']['name'], 'Nobody nominated yet', '', '', 0, g['nominated']])
            continue
        for person in g['people']:
            p = person['person']
            wsS.append([g['group']['name'] + (' (tie)' if g['tied'] else ''),
                        p['name'], p['employeeCode'], p['department'], person['count'], g['nominated']])

    ws = wb.create_sheet('By nominee')
    c = data['counts']
    sheet(ws, f"{c['nominees']} people nominated {c['nominations']} times by {c['nominators']} colleagues, "
              f"most nominated first", ['Rank', 'Name', 'Employee code', 'Department', 'Designation',
                                        'Nominations'] + names,
          [7, 26, 15, 24, 26, 12] + [14] * len(VALUES))
    for i, r in enumerate(data['rows'], start=1):
        p = r['person']
        ws.append([i, p['name'], p['employeeCode'], p['department'], p['designation'], r['count']]
                  + [r['values'][k] for k in VALUE_KEYS])

    ws2 = wb.create_sheet('Every nomination')
    sheet(ws2, 'One row per nomination: who nominated whom, for which values, and why',
          ['Nominee', 'Nominee code', 'Nominee department', 'Nominated by', 'Nominator code',
           'Nominator department', 'Values', 'What they did'], [26, 15, 24, 26, 15, 24, 44, 70])
    label = {v['key']: v['name'] for v in VALUES}
    for r in data['rows']:
        p = r['person']
        for b in r['by']:
            ws2.append([p['name'], p['employeeCode'], p['department'], b['name'], b['employeeCode'],
                        b['department'], ', '.join(label.get(k, k) for k in b['values']),
                        b.get('reason', '')])
    # --- step 2, on its own sheets, because it is its own activity
    step = data.get('resolutionStep') or {}
    sc = step.get('counts') or {}
    rez = step.get('people') or []
    ws3 = wb.create_sheet('Step 2 - resolutions')
    sheet(ws3, f"{sc.get('took', 0)} colleagues took a resolution; "
               f"{sc.get('declined', 0)} were asked and chose not to. The second step is a separate "
               'activity from the nominations, with its own winner — named by people at the March '
               'town hall, not counted from anything here.',
          ['Name', 'Employee code', 'Department', 'Their resolution'], [26, 15, 24, 80])
    for r in rez:
        ws3.append([r['name'], r['employeeCode'], r['department'], r['text']])
    if not rez:
        ws3.cell(row=5, column=1, value='Nobody has taken a resolution yet.')

    awards = step.get('awards') or []
    ws4 = wb.create_sheet('Step 2 - the award')
    sheet(ws4, 'Who the town hall chose, and who recorded it. Nothing in this workbook ranked '
               'these — a resolution is a personal promise and no figure here can rate one.',
          ['Winner', 'Employee code', 'Department', 'Their resolution', 'Why', 'Recorded by', 'Recorded on'],
          [26, 15, 24, 60, 50, 22, 20])
    for a in awards:
        ws4.append([a['name'], a['employeeCode'], a['department'], a['text'], a['note'],
                    a['decidedBy'], (a['decidedAt'] or '')[:10]])
    if not awards:
        ws4.cell(row=5, column=1, value='The resolution award has not been decided yet.')

    if not data['rows']:
        ws.cell(row=5, column=2, value='Nobody has nominated anyone yet.')
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


class ResultsDownloadView(SessionRequiredAPIView):
    def get(self, request):
        _user, err = require_app(request, AppKey.NOMINATIONS_RESULTS)
        if err:
            return err
        data = results(_month_param(request), with_by=True)
        resp = HttpResponse(workbook(data),
                            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        # The round key, not a label: a file is filed by something that sorts
        # and is unique, and a round's title can be blank or repeated.
        resp['Content-Disposition'] = f'attachment; filename="UPLIFT-Stars_{data["month"]}.xlsx"'
        resp['Access-Control-Expose-Headers'] = 'Content-Disposition'
        return resp
