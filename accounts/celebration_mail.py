"""The birthday and work-anniversary mail that goes out on its own.

The dashboard already knows whose day it is, and colleagues can already wish
each other from it (`accounts/wishes.py`). This is the other half: a mail from
People & Culture that arrives on the day without anybody pressing anything, so
that nobody is missed on a Sunday, on a plant floor, or in a week when HR is
busy.

Four rules carry the design.

**Whose day it is, is computed in exactly one place.** `wishes.next_occurrence`
and `wishes.occasion_date_for` decide it here too, and they are the same
functions the dashboard card and the colleague wishes use. If this module
worked the date out for itself, the card could say 15 March while the mail went
on the 16th, and nothing would reveal it until somebody's birthday. Leave them
shared.

**The day is the campaign key, so running twice is harmless.** A row in
`BroadcastMailLog` is unique on `(campaign, address)` and the send skips
anybody who already has an `ok` row, so `birthday-2027-03-15` can only ever
reach one person once. That is what makes the cron safe to run every hour, safe
to re-run after a failure, and safe when somebody runs the command by hand to
check -- and next year is a different key rather than a second reading of the
same one. The table is reused rather than copied for the same reason there is
one send engine: which address bounced and why is the question somebody asks
the morning after, and two tables answer it twice.

**A birthday mail never mentions age.** The celebrations payload deliberately
carries no birth year -- it is the one piece of directory data every employee
sees about everybody -- and a mail that prints somebody's age is worse, because
it is in writing and it is from the company. Only the anniversary counts years,
because years of service is the whole point of an anniversary and is not a
private fact.

**A missing date is not a person to skip, it is a gap in HRMS.** Somebody whose
record has no date of birth gets nothing and there is nothing this module can
do about it; the command prints the count so the shortfall is visible rather
than silent. Same for the active employees HRMS holds no address for -- they
are on the card, colleagues can still wish them on screen, and no mail can
reach them.

One person can have both occasions on one day, and then they get two mails.
Across the directory that is expected to be about two people a year. It is
honest and it needs no special case; folding them into one mail would mean a
third design nobody ever sees.
"""
from dataclasses import dataclass
from datetime import date

from django.utils import timezone

from . import wishes
from .broadcast import _connection, salutation, sender
from .models import PortalUser, Wish


BIRTHDAY = Wish.Occasion.BIRTHDAY
ANNIVERSARY = Wish.Occasion.ANNIVERSARY
OCCASIONS = (BIRTHDAY, ANNIVERSARY)

# ── 1 January is not a birthday, it is a blank somebody had to fill in ───────
#
# Measured on a 622-row copy of the live directory: **35 people** carry a date
# of birth of 1 January -- 5.6% of the company on one day, against a 2.1 daily
# average and a second-placed real date (15 July) of 9. That is **16.3x the
# average day**, which no real population does. Their birth *years* are spread
# normally across 1974-2004, which is the signature: the year came off an ID
# document or a stated age, and the day and month were entered as 01-01 because
# nobody knew them. It is the standard stand-in in Indian HR records, where a
# birth certificate is not always available.
#
# So an automatic mail run on 1 January would wish 35 people a happy birthday
# on a day that is, for almost all of them, not their birthday -- and it would
# do it every year, from the company's own address, to people who never told
# anybody their date of birth. That is the one failure this feature could have
# that is worse than not existing.
#
# **They are held back and reported, never guessed at and never quietly
# dropped** -- the same rule the unresolved HODs, the unmatched manpower
# departments and the roster conflicts follow. The fix is a real date in HRMS,
# and that needs the records naming.
#
# This applies to birthdays ONLY. A joining date of the 1st is not suspect at
# all -- the same directory joins 25 people on 1 April, 24 on 1 October and 22
# on 1 July, because companies genuinely onboard in batches at the start of a
# month. Those anniversaries are real and are mailed.
PLACEHOLDER_BIRTHDAYS = frozenset({(1, 1)})


def is_placeholder_birthday(d):
    """Whether a date of birth is one HRMS uses as a stand-in for "unknown"."""
    return bool(d) and (d.day, d.month) in PLACEHOLDER_BIRTHDAYS

# Reopen SMTP this often. Far below the broadcast's need -- a day's celebrants
# is a couple of people, not seven hundred -- but a connection is still reopened
# rather than assumed good, because the run is unattended.
RECONNECT_EVERY = 25


@dataclass
class Celebrant:
    """One mail to send: a person, which occasion, and how many years.

    `years` is None for a birthday and is never anything else -- see the
    module docstring on age.
    """
    person: PortalUser
    occasion: str
    years: int = None

    @property
    def is_birthday(self):
        return self.occasion == BIRTHDAY


def campaign_key(occasion, day):
    """The `BroadcastMailLog.campaign` for one occasion on one day.

    The day is in the key on purpose: it is what makes the send idempotent per
    day and what makes next year a new campaign rather than a re-run of this
    one.
    """
    return f'{occasion}-{day:%Y-%m-%d}'


# ── Who is celebrating ───────────────────────────────────────────────────────

def _active_today(today):
    """Every active directory row whose day it is, address or not.

    Ordered by employee code so an interrupted run walks the directory the
    same way twice.
    """
    out = []
    for person in PortalUser.objects.filter(is_active=True).order_by('employee_code'):
        for occasion in OCCASIONS:
            if wishes.occasion_date_for(person, occasion, today) is None:
                continue
            years = None
            if occasion == ANNIVERSARY:
                years = today.year - person.date_of_joining.year
            out.append(Celebrant(person, occasion, years))
    return out


def _held_back(celebrant):
    """Whether this one is a placeholder date rather than a real occasion."""
    return (celebrant.is_birthday
            and is_placeholder_birthday(celebrant.person.date_of_birth))


def celebrants(today=None, include_placeholder=False):
    """The mails to send today -- people whose day it is and who have an address.

    `occasion_date_for` is what decides whose day it is, which means this
    inherits every rule the dashboard card applies: a leap-day birthday falls
    back to the 28th, and a first work anniversary has not happened yet.

    Placeholder birthdays are left out unless asked for -- see
    `PLACEHOLDER_BIRTHDAYS`. `include_placeholder=True` is the escape hatch for
    the day somebody confirms a particular date is real; it is a flag typed on
    purpose and never the default.
    """
    today = today or wishes.today_ist()
    return [c for c in _active_today(today)
            if (c.person.email or '').strip()
            and (include_placeholder or not _held_back(c))]


def placeholder_held_back(today=None):
    """Celebrants held back today because their date of birth is a stand-in.

    Returned rather than counted: the fix is a real date in HRMS and somebody
    has to know which records to fix.
    """
    today = today or wishes.today_ist()
    return [c for c in _active_today(today) if _held_back(c)]


def without_address(today=None):
    """Celebrants who cannot be mailed at all, because HRMS has no address.

    Returned rather than counted so the command can name them: the fix is an
    address in HRMS and somebody has to know which records to fix.

    A placeholder birthday is not listed here even where the person also has no
    address -- they are in `placeholder_held_back()` instead. Reporting one
    record under two headings asks somebody to fix an address so that a mail
    can go out on a day that is not their birthday.
    """
    today = today or wishes.today_ist()
    return [c for c in _active_today(today)
            if not (c.person.email or '').strip() and not _held_back(c)]


def already_sent(occasion, day):
    """Addresses this occasion has already reached today, lower-cased."""
    from .models import BroadcastMailLog
    return {a.lower() for a in BroadcastMailLog.objects
            .filter(campaign=campaign_key(occasion, day), ok=True)
            .values_list('address', flat=True)}


def still_to_send(today=None, include_placeholder=False):
    """`celebrants()` minus anybody already mailed for that occasion today."""
    today = today or wishes.today_ist()
    done = {occasion: already_sent(occasion, today) for occasion in OCCASIONS}
    return [c for c in celebrants(today, include_placeholder)
            if c.person.email.lower() not in done[c.occasion]]


# ── The poster ───────────────────────────────────────────────────────────────
#
# The mail body IS the poster. That is a deliberate choice over attaching a
# rendered image: an image needs a font on the server, is blocked by default in
# several clients, cannot be read by anybody using a screen reader, and looks
# wrong on a phone at whatever width it was drawn at. A table of inline styles
# renders everywhere, scales to the screen, and has no dependency that can go
# missing on a server nobody is watching at 09:00.
#
# Every style is inline and the layout is tables, because that is what Gmail,
# Outlook and the mobile clients agree on. Gradients are written as a
# `background-color` followed by a `background-image`, so a client that does
# not do gradients -- Outlook on Windows, chiefly -- renders the solid colour
# underneath instead of nothing at all.
#
# **It is a light design.** The first cut was dark -- near-black with a cyan
# glow -- and read as a product launch rather than as a letter from People &
# Culture. Going light is not a matter of swapping two constants: a bright
# accent that carried the dark version becomes unreadable as text on a pale
# tint, and the hairline grey that separated things on black disappears
# entirely. Both are handled below, and every text pair is checked against the
# 4.5:1 contrast floor rather than eyeballed.

GROUND = '#EDF3F5'     # the page behind the card
CARD = '#FFFFFF'       # the card itself
LINE = '#DCE7EB'       # hairlines
TEXT = '#12323A'       # body copy
# Captions and the sign-off. Darker than it looks like it needs to be: the
# eyebrow and the footer are 11px, and at the first light-theme value (#5F7C85)
# they sat at 3.85:1 on the wash -- under the 4.5:1 normal-text floor, on the
# smallest type in the mail. This clears 4.5:1 on all four backgrounds
# (wash, card and ground) with the worst pair at 5.29:1.
MUTED = '#4C666D'

# The two occasions are told apart by colour, not only by wording: APIS teal for
# a birthday, bronze for an anniversary. Somebody who gets both should be able
# to tell them apart at a glance.
#
# **`accent` has to be readable as text on `wash`, which is what rules the
# choice of colour on a light ground.** The dark version of this used a bright
# cyan and a bright amber, and neither survives the switch: #F5C451 on a pale
# tint is about 1.8:1 and is effectively invisible. So the anniversary accent is
# a bronze dark enough to read, and the amber it came from survives only as the
# badge border and the rule along the top, where it is decoration and not words.
THEME = {
    BIRTHDAY: {
        'accent': '#0B6670',                 # the APIS brand teal
        'deep':   '#073F46',
        'light':  '#3FA3AD',                 # the bright end of the top rule
        'wash':   '#E3F1F2',                 # the tint behind the headline
        'soft':   'rgba(11,102,112,',
    },
    ANNIVERSARY: {
        'accent': '#8A5D0B',                 # bronze: amber cannot be text here
        'deep':   '#5E3F05',
        'light':  '#E3B048',
        'wash':   '#FAF0DA',
        'soft':   'rgba(138,93,11,',
    },
}

HEADLINE = {BIRTHDAY: 'HAPPY BIRTHDAY', ANNIVERSARY: 'HAPPY WORK ANNIVERSARY'}


def years_line(years):
    """"5 years with APIS India" -- singular where it has to be."""
    return f'{years} year{"" if years == 1 else "s"} with APIS India'


def milestone(years):
    """An extra sentence on a round anniversary, and nothing on the others.

    A line that appears every year is a line nobody reads. These are the ones
    somebody would actually mention out loud.
    """
    if years and years % 25 == 0:
        return 'Twenty-five years is a remarkable milestone, and we are proud to mark it with you.'
    if years and years % 10 == 0:
        return f'{years} years is a long and meaningful journey, and we are glad you have spent it here.'
    if years == 5:
        return 'Five years is a milestone worth pausing on. Thank you for the part you have played.'
    if years == 1:
        return 'Your first year with us is complete, and we are glad you chose to build it here.'
    return ''


BIRTHDAY_BODY = [
    'Wishing you a very happy birthday!',
    'May the year ahead bring you good health, happiness and success in everything '
    'you set out to do. Thank you for everything you bring to APIS India — the work, '
    'and the way you do it.',
    'Enjoy your day.',
]

ANNIVERSARY_BODY = [
    'Congratulations on completing another year with APIS India!',
    'Your commitment, effort and the part you have played in our journey have not '
    'gone unnoticed. Milestones like this one are built out of everyday work, and '
    'yours has helped take the company forward.',
    'We look forward to many more years together.',
]


def subject(name, occasion, years=None):
    who = salutation(name)
    if occasion == BIRTHDAY:
        return f'Happy Birthday, {who}!'
    return f'Happy Work Anniversary, {who} — {years_line(years)}'


def _plain(name, occasion, years):
    """The text copy. It is a real letter, not a note saying to turn on HTML.

    Built in order as a list of paragraphs joined by blank lines, rather than
    inserted into at index -- the first cut did the latter and shuffled the
    anniversary into congratulating the reader after explaining why.
    """
    blocks = [f'Dear {salutation(name)},']
    if occasion == ANNIVERSARY:
        blocks.append(years_line(years).upper())
        blocks += ANNIVERSARY_BODY
        extra = milestone(years)
        if extra:
            # Before the closing sentence: it is the reason for the closing
            # sentence, and reads as an afterthought placed behind it.
            blocks.insert(len(blocks) - 1, extra)
    else:
        blocks += BIRTHDAY_BODY
    blocks += ['Warm regards,\nPeople & Culture\nAPIS India Limited']
    return '\n\n'.join(blocks)


def _html(name, occasion, years):
    t = THEME[occasion]
    accent, deep, soft = t['accent'], t['deep'], t['soft']
    light, wash = t['light'], t['wash']
    who = salutation(name)
    head = HEADLINE[occasion]
    paras = list(BIRTHDAY_BODY if occasion == BIRTHDAY else ANNIVERSARY_BODY)
    # The milestone sentence goes before the closing one, for the reason given
    # in `_plain` -- and in the same place, so the two copies of this letter
    # say the same thing in the same order.
    extra = milestone(years) if occasion == ANNIVERSARY else ''

    # The wash behind the headline. A flat tint as the fallback, then a radial
    # gradient fading it out towards the bottom so the poster area lifts off the
    # letter below rather than reading as a coloured block with a hard edge.
    # Outlook takes the flat tint and still looks deliberate.
    glow = (f'background-color:{wash};'
            f'background-image:radial-gradient(ellipse 90% 70% at 50% 0%,'
            f'{soft}0.14) 0%,{soft}0.00) 72%);')

    def para(p, colour=TEXT):
        return (f'<p style="margin:0 0 16px;font-size:15px;line-height:26px;'
                f'color:{colour};">{p}</p>')

    body_html = ''.join(para(p) for p in paras[:-1])
    if extra:
        body_html += para(extra, accent)
    body_html += ''.join(para(p) for p in paras[-1:])

    # The years badge. An anniversary has a number at the centre of it; a
    # birthday deliberately has none.
    badge = ''
    if occasion == ANNIVERSARY:
        badge = f'''
          <table role="presentation" cellpadding="0" cellspacing="0" border="0" align="center"
                 style="margin:0 auto 10px;">
            <tr><td style="padding:9px 22px;background-color:{CARD};
                           border:1px solid {light};border-radius:999px;
                           font-family:'Segoe UI',Roboto,'Helvetica Neue',Arial,sans-serif;
                           font-size:13px;letter-spacing:2px;color:{accent};
                           text-transform:uppercase;white-space:nowrap;">
              {years_line(years)}
            </td></tr>
          </table>'''

    preheader = (f'Happy birthday, {who}.' if occasion == BIRTHDAY
                 else f'{years_line(years)}. Congratulations, {who}.')

    return f'''<!DOCTYPE html>
<html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{head}</title></head>
<body style="margin:0;padding:0;background-color:{GROUND};">
<div style="display:none;max-height:0;overflow:hidden;opacity:0;color:transparent;">
{preheader}</div>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"
       style="background-color:{GROUND};">
<tr><td align="center" style="padding:28px 12px 40px;">

  <table role="presentation" width="600" cellpadding="0" cellspacing="0" border="0"
         style="width:600px;max-width:100%;border-collapse:collapse;
                background-color:{CARD};">

    <!-- the band along the top edge -->
    <tr><td style="height:4px;line-height:4px;font-size:0;background-color:{accent};
                   background-image:linear-gradient(90deg,{deep} 0%,{light} 50%,{deep} 100%);">&nbsp;</td></tr>

    <!-- the poster -->
    <tr><td align="center" style="{glow}padding:54px 28px 46px;border-left:1px solid {LINE};
                                  border-right:1px solid {LINE};">

      <p style="margin:0 0 26px;font-family:'Segoe UI',Roboto,'Helvetica Neue',Arial,sans-serif;
                font-size:11px;letter-spacing:5px;color:{MUTED};text-transform:uppercase;">
        APIS India Limited</p>

      <p style="margin:0 0 4px;font-family:'Segoe UI',Roboto,'Helvetica Neue',Arial,sans-serif;
                font-size:15px;font-weight:700;letter-spacing:6px;color:{accent};
                text-transform:uppercase;line-height:24px;">
        {head}</p>

      <table role="presentation" cellpadding="0" cellspacing="0" border="0" align="center"
             style="margin:18px auto 20px;">
        <tr>
          <!-- `light`, not `LINE`: the hairline grey is all but invisible
               against the wash, which is the thing a light theme gets wrong. -->
          <td style="width:30px;height:1px;line-height:1px;font-size:0;
                     background-color:{light};">&nbsp;</td>
          <td style="padding:0 9px;font-size:13px;color:{accent};line-height:13px;">&bull;</td>
          <td style="width:30px;height:1px;line-height:1px;font-size:0;
                     background-color:{light};">&nbsp;</td>
        </tr>
      </table>

      <p style="margin:0 0 22px;font-family:'Segoe UI',Roboto,'Helvetica Neue',Arial,sans-serif;
                font-size:34px;font-weight:300;letter-spacing:1px;color:{TEXT};
                line-height:44px;">
        {who}</p>
      {badge}
    </td></tr>

    <!-- the letter -->
    <tr><td style="background-color:{CARD};padding:34px 36px 30px;
                   border-left:1px solid {LINE};border-right:1px solid {LINE};
                   font-family:'Segoe UI',Roboto,'Helvetica Neue',Arial,sans-serif;">
      <p style="margin:0 0 16px;font-size:15px;line-height:26px;color:{TEXT};">
        Dear {who},</p>
      {body_html}
      <p style="margin:24px 0 0;font-size:15px;line-height:26px;color:{MUTED};">
        Warm regards,<br>
        <span style="color:{TEXT};">People &amp; Culture</span><br>
        APIS India Limited</p>
    </td></tr>

    <tr><td style="background-color:{GROUND};border:1px solid {LINE};border-top:0;
                   padding:18px 36px 22px;
                   font-family:'Segoe UI',Roboto,'Helvetica Neue',Arial,sans-serif;">
      <p style="margin:0;font-size:11px;line-height:18px;color:{MUTED};">
        Sent automatically by the APIS India intranet on the day itself.</p>
    </td></tr>

  </table>
</td></tr></table>
</body></html>'''


def build_mail(name, occasion, years=None):
    """(subject, text, html) for one person's greeting."""
    return (subject(name, occasion, years),
            _plain(name, occasion, years),
            _html(name, occasion, years))


# ── Sending ──────────────────────────────────────────────────────────────────

def send_one(celebrant, conn, today, log=True):
    """Mail one celebrant and write their log row. Never raises.

    `log=False` is the proof-read path -- a mail sent to check the wording must
    not mark the real recipient done, exactly as `broadcast --only` does not.
    """
    from django.core.mail import EmailMultiAlternatives
    from .models import BroadcastMailLog

    person = celebrant.person
    subj, text, html = build_mail(person.name, celebrant.occasion, celebrant.years)
    error = ''
    try:
        msg = EmailMultiAlternatives(subj, text, sender(), [person.email],
                                     connection=conn)
        msg.attach_alternative(html, 'text/html')
        msg.send(fail_silently=False)
    except Exception as e:                                      # noqa: BLE001
        error = f'{type(e).__name__}: {e}'[:300]

    if log:
        BroadcastMailLog.objects.update_or_create(
            campaign=campaign_key(celebrant.occasion, today),
            address=person.email,
            defaults={'employee_code': person.employee_code,
                      'name': person.name or '', 'ok': not error,
                      'error': error, 'sent_at': timezone.now()},
        )
    return not error, error


def send_all(people, today, log=True, on_each=None):
    """Mail everybody in `people`. Returns (sent, failed).

    One connection for a handful of mails, reopened every `RECONNECT_EVERY` so
    a long list cannot die on a dropped socket half way through.
    """
    sent = failed = 0
    conn = None
    try:
        for i, celebrant in enumerate(people):
            if conn is None or i % RECONNECT_EVERY == 0:
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:                           # noqa: BLE001
                        pass
                conn = _connection()
            ok, error = send_one(celebrant, conn, today, log=log)
            sent, failed = sent + bool(ok), failed + (not ok)
            if on_each:
                on_each(celebrant, ok, error)
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:                                   # noqa: BLE001
                pass
    return sent, failed
