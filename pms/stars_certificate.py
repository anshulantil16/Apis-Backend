"""S.T.A.R.S Award certificate generation and email automation.

Fourth component of the Letters Generator, alongside offer_letter.py
(appraisal / CTC revision), warning_letter.py (disciplinary) and
arrears_letter.py. It issues the monthly "Strive to Achieve Record Sales"
certificate to sales people who beat their assigned KPIs, for General Trade
and for Alternate Channels.

WHY THIS ONE IS BUILT DIFFERENTLY FROM THE OTHER THREE
------------------------------------------------------
The other letters are prose on a letterhead, so reportlab lays them out from
nothing. This is a designed certificate — gold corner scrollwork, the three
brand logos, the STARS AWARD plate, the six UPLIFT value discs, the foil seal
and two signatures. Redrawing that in reportlab would be a reimplementation of
somebody's artwork that slowly stops matching it.

So the approved artwork IS the page (`assets/stars_template.jpg`, with the
three variable slots and the National Sales Head's signature erased), and
only what changes is drawn on top:

    the name     the achievement %     the month     which NSH signed

Everything else is a photograph of the signed-off design and cannot drift
from it.

THE FONT IS COMMITTED, AND IT IS NOT CAMBRIA
--------------------------------------------
The artwork is set in Cambria, which is a Microsoft font: it is on every
designer's Windows machine, on neither server, and is not ours to ship.
`assets/fonts/Caladea-*.ttf` is the SIL OFL licensed metric-compatible
substitute (the one LibreOffice uses for exactly this purpose), so the four
overlaid strings match the artwork's own type rather than merely sitting near
it. Measured against the approved sample: Cambria renders the citation line
1972px wide at this size and Caladea renders it 1975px — 0.15% apart. A test
pins that, because the day the font is swapped for "something close enough"
the overlay silently stops lining up with the rule it sits on.

GEOMETRY IS IN TEMPLATE PIXELS
------------------------------
Every constant below is a coordinate in the 3274x2313 artwork, measured off
the approved sample, and is converted to PDF points at the end. Editing a
position means reading a pixel off the image, not guessing at points.
"""
import io
import os
from datetime import date, datetime

from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas as rl_canvas

ASSETS = os.path.join(os.path.dirname(__file__), 'assets')
TEMPLATE_PATH = os.path.join(ASSETS, 'stars_template.jpg')
FONT_DIR = os.path.join(ASSETS, 'fonts')

# ── Channels ────────────────────────────────────────────────────────────────
# General Trade and Alternate Channels are signed by different National Sales
# Heads, which is the only thing that differs between the two certificates.
# The Head - People & Culture signature is part of the artwork.
GT = 'gt'
ALT = 'alt'
CHANNEL_CHOICES = [
    (GT,  'General Trade'),
    (ALT, 'Alternate Channels'),
]
CHANNEL_LABELS = dict(CHANNEL_CHOICES)

# Each signature keeps the exact position and size it occupied in the sample it
# was lifted from, so it lands back on the rule at the size it was signed.
#                   file,                    x,    y,    w,   h   (template px)
SIGNATURES = {
    GT:  ('stars_sign_gt.png',  2229, 2040, 259, 138),
    ALT: ('stars_sign_alt.png', 2241, 1947, 322, 205),
}

# The title printed under the rule. It was part of the artwork and read
# "National Sales Head" on both samples; it is erased from the template and
# drawn per channel, because the two heads hold differently-named posts.
# Wording is People & Culture's, including the spacing around the dash.
SIGNATURE_TITLES = {
    GT:  'National Sales Head - GT',
    ALT: 'Sales Head - OT',
}

# ── Artwork geometry, measured off the approved sample ──────────────────────
TPL_W, TPL_H = 3274, 2313
CENTRE_X = 1635                 # the artwork's own optical centre

NAME_BASELINE = 1113            # sits just above the gold rule at y=1137
NAME_SIZE = 101
NAME_MAX_W = 1560               # the rule runs 792..2479; stay inside it
NAME_COLOUR = HexColor('#B87A00')

CITATION_BASELINE = 1372
CITATION_SIZE = 60
CITATION_MAX_W = 2420
CITATION_COLOUR = HexColor('#13223C')

MONTH_BASELINE = 1463
MONTH_SIZE = 72
MONTH_CENTRE_X = 1732           # centred on the ruled blank, 1413..2051
MONTH_MAX_W = 600
MONTH_COLOUR = HexColor('#3C3C3C')

# The signatory's title, under the signature rule. Measured off the printed
# "National Sales Head" before it was erased: ink 2184..2211, x 2214..2571
# (centre 2392.5, i.e. the rule's own centre 2394), Caladea-Bold 40 setting it
# 356px against the artwork's 358. MAX_W keeps the longest title inside the
# erased patch, whose right edge stops short of the navy corner swoosh.
TITLE_BASELINE = 2211
TITLE_SIZE = 40
TITLE_CENTRE_X = 2394
TITLE_MAX_W = 460
TITLE_COLOUR = HexColor('#13223C')

# The citation with the percentage left out. Kept as one format string rather
# than assembled from fragments so the whole printed sentence is readable here.
CITATION = ('for outstanding Sales Record ({percent}%) achievement of '
            'assigned KPIs in the month.')

FONT_REGULAR = 'Caladea'
FONT_BOLD = 'Caladea-Bold'
_fonts_registered = False


def _register_fonts():
    """Register the bundled Caladea faces with reportlab, once per process."""
    global _fonts_registered
    if _fonts_registered:
        return
    pdfmetrics.registerFont(TTFont(FONT_REGULAR, os.path.join(FONT_DIR, 'Caladea-Regular.ttf')))
    pdfmetrics.registerFont(TTFont(FONT_BOLD, os.path.join(FONT_DIR, 'Caladea-Bold.ttf')))
    _fonts_registered = True


def _fit(text, font, size, max_width):
    """Largest size at or below `size` that keeps `text` inside `max_width`.

    A certificate is one fixed page with no reflow, so a long name either
    shrinks or runs over the artwork. It shrinks — the same rule the appraisal
    and warning letters use, and for the same reason: nothing is ever dropped
    to make it fit.
    """
    if not text:
        return size
    width = pdfmetrics.stringWidth(text, font, size)
    if width <= max_width:
        return size
    return max(size * max_width / width, 1.0)


def format_month(value):
    """'July 2026' from a date, a datetime, or whatever was typed.

    Anything that is not a date is passed through untouched, so a hand-typed
    'Q2 2026-27' or 'July 2026' still prints as written.
    """
    if value is None or str(value).strip() == '':
        return ''
    if isinstance(value, (datetime, date)):
        return value.strftime('%B %Y')
    text = str(value).strip()
    # 'YYYY-MM' is what a month picker sends.
    try:
        return datetime.strptime(text, '%Y-%m').strftime('%B %Y')
    except ValueError:
        pass
    try:
        from dateutil import parser as _dateparser
        return _dateparser.parse(text, dayfirst=True).strftime('%B %Y')
    except Exception:
        return text


def format_percent(value):
    """'105' from 105, 105.0, '105%', ' 105 ' — the % sign is in the artwork.

    A blank is returned as '' and the caller decides what that means; this
    function never invents a figure, because the number is the award.
    """
    if value is None or str(value).strip() == '':
        return ''
    text = str(value).strip().rstrip('%').strip()
    try:
        number = float(text)
    except ValueError:
        return text
    return str(int(round(number))) if abs(number - round(number)) < 0.05 else f'{number:g}'


def build_citation(percent, custom=''):
    """The sentence under the name. A custom line wins outright.

    `custom` exists because the wording is People & Culture's to change and a
    reworded certificate should not need a release.
    """
    if (custom or '').strip():
        return custom.strip()
    pct = format_percent(percent)
    if not pct:
        # No figure to print, so the sentence must not read '( %)'.
        return 'for outstanding Sales Record achievement of assigned KPIs in the month.'
    return CITATION.format(percent=pct)


def generate_stars_certificate_pdf(employee_name, month='', achievement_percent='',
                                   channel=GT, citation='', signature_path=None):
    """Render one S.T.A.R.S certificate and return a BytesIO of the PDF.

    Landscape A4, one page, the approved artwork as the page itself.
    """
    _register_fonts()

    page_w, page_h = landscape(A4)
    scale = page_w / TPL_W          # template pixels -> PDF points

    def px(v):
        return v * scale

    def at(y_px):
        """PDF y for a template-pixel y measured from the top."""
        return page_h - y_px * scale

    def centred(text, font, size_px, baseline_px, colour, centre_px, max_w_px):
        if not text:
            return
        size = _fit(text, font, size_px, max_w_px)
        c.setFont(font, px(size))
        c.setFillColor(colour)
        c.drawCentredString(px(centre_px), at(baseline_px), text)

    buffer = io.BytesIO()
    c = rl_canvas.Canvas(buffer, pagesize=(page_w, page_h))
    c.setTitle(f'STARS Award Certificate - {employee_name}')
    c.setAuthor('APIS India Limited')

    # The artwork is the page. Drawn first so everything else sits on it.
    c.drawImage(ImageReader(TEMPLATE_PATH), 0, 0, width=page_w, height=page_h)

    centred((employee_name or '').strip(), FONT_BOLD, NAME_SIZE, NAME_BASELINE,
            NAME_COLOUR, CENTRE_X, NAME_MAX_W)
    centred(build_citation(achievement_percent, citation), FONT_REGULAR, CITATION_SIZE,
            CITATION_BASELINE, CITATION_COLOUR, CENTRE_X, CITATION_MAX_W)
    centred(format_month(month), FONT_REGULAR, MONTH_SIZE, MONTH_BASELINE,
            MONTH_COLOUR, MONTH_CENTRE_X, MONTH_MAX_W)

    # National Sales Head. A missing signature file leaves the rule blank for a
    # wet signature rather than failing the whole run.
    name, x, y, w, h = SIGNATURES.get(channel, SIGNATURES[GT])
    path = signature_path or os.path.join(ASSETS, name)
    if os.path.exists(path):
        c.drawImage(ImageReader(path), px(x), at(y + h), width=px(w), height=px(h),
                    mask='auto')

    # ...and the post that head holds, which differs between the two channels.
    # Drawn even where the signature file is missing: the rule is then blank
    # for a wet signature and the title still says who is to sign it.
    centred(SIGNATURE_TITLES.get(channel, SIGNATURE_TITLES[GT]), FONT_BOLD,
            TITLE_SIZE, TITLE_BASELINE, TITLE_COLOUR, TITLE_CENTRE_X, TITLE_MAX_W)

    c.showPage()
    c.save()
    buffer.seek(0)
    return buffer


def certificate_filename(employee_name, month=''):
    """`STARS_Certificate_Inder_Kumar_Kandu_July_2026.pdf`."""
    who = (employee_name or 'employee').strip().replace(' ', '_')
    when = format_month(month).replace(' ', '_')
    return f"STARS_Certificate_{who}{('_' + when) if when else ''}.pdf"


def send_stars_certificate_email(employee_email, employee_name, pdf_buffer,
                                 month='', achievement_percent='', channel=GT,
                                 salutation='', connection=None, filename=None,
                                 cc=None):
    """Email one certificate.

    From = the HR letters account, To = the winner, Cc = `cc` (typically the
    reporting manager and the National Sales Head who put the name forward).

    **The wording is People & Culture's own and is reproduced verbatim.** It is
    not a paraphrase to be tidied: it is the letter the department signs off
    and the one that went out before this tool existed. Only four things are
    filled in — the salutation, the name, the percentage and the month — and
    every one of them appears in a sentence P&C wrote.

    Congratulatory on purpose, the opposite register to the warning letter
    that shares this plumbing. Pass a shared `connection` in bulk so one SMTP
    session serves the whole batch.
    """
    from html import escape as _hesc

    from django.conf import settings
    from django.core.mail import EmailMessage

    month_text = format_month(month)
    pct = format_percent(achievement_percent)

    # "Dear Mr. Gouri Shankar," — the title is dropped rather than guessed
    # when nobody supplied one. Guessing it from a name gets somebody's title
    # wrong in writing, from the company, in a letter congratulating them.
    title = (salutation or '').strip()
    greeting = _hesc(f"{title} {employee_name}".strip() if title
                     else (employee_name or 'Colleague').strip())
    safe_month = _hesc(month_text)

    subject = ('Congratulations! Certificate of Achievement - Sales Star Award'
               + (f' ({month_text})' if month_text else ''))

    # The achievement sentence, with the two figures in it. Where a figure is
    # missing the sentence is reworded rather than printed with a gap — "91%
    # of your Primary Sales Target for " reads as a mail that went out broken.
    if pct and safe_month:
        achievement = (f'achieving <b>{_hesc(pct)}%</b> of your Primary Sales Target '
                       f'for <b>{safe_month}</b>')
    elif pct:
        achievement = f'achieving <b>{_hesc(pct)}%</b> of your Primary Sales Target'
    elif safe_month:
        achievement = f'your performance against your Primary Sales Target for <b>{safe_month}</b>'
    else:
        achievement = 'your performance against your Primary Sales Target'

    attached = ('Certificate of Achievement \u2013 Sales Star Award'
                + (f' ({safe_month})' if safe_month else ''))

    FONT = "font-family: Aptos, Calibri, Arial, sans-serif;"
    body = f"""
<html>
<body style="{FONT} font-size: 11pt; line-height: 1.6; color: #222;">
<div style="max-width: 640px; padding: 0 12px;">
    <p>Dear {greeting},</p>

    <p><b>Congratulations!</b></p>

    <p>The People &amp; Culture Department is delighted to recognize and appreciate
    your performance in {achievement}.</p>

    <p>Your dedication, perseverance and commitment to excellence have played an
    important role in strengthening APIS India Limited&rsquo;s growth journey.
    Achievements like yours reflect the spirit of ownership, accountability, and
    customer focus that define our organization.</p>

    <p>As a token of our appreciation, please find attached your
    <b>{attached}</b>.</p>

    <p>This recognition is not just for reaching a milestone&mdash;it is a celebration
    of your consistent efforts and an encouragement to continue setting new
    benchmarks in the months ahead.</p>

    <p>We are confident that you will continue to inspire your colleagues and
    contribute toward achieving even greater success for yourself and the
    organization.</p>

    <p>Once again, congratulations on this well-deserved recognition.</p>

    <p><b>Keep Inspiring. Keep Growing. Together We Grow More.</b></p>

    <p>Warm Regards,<br>
    <b>People &amp; Culture Department</b><br>
    APIS India Limited</p>
</div>
</body>
</html>
"""
    # The HR letters account, the same one the offer, warning and arrears
    # letters go out from. Deliberately NOT overridable: this is a letter from
    # People & Culture and it should arrive from the address the company's
    # other letters arrive from, with one app password to keep current.
    from_email = (getattr(settings, 'OFFER_LETTER_EMAIL_HOST_USER', None)
                  or settings.EMAIL_HOST_USER)
    # Drop blanks and anything equal to the To address \u2014 a duplicate Cc sends
    # the winner two copies of their own certificate.
    cc_clean = [e.strip() for e in (cc or []) if e and e.strip()
                and e.strip().lower() != str(employee_email or '').strip().lower()]
    msg = EmailMessage(subject=subject, body=body, from_email=from_email,
                       to=[employee_email], cc=cc_clean or None, connection=connection)
    msg.content_subtype = 'html'
    pdf_buffer.seek(0)
    msg.attach(filename or certificate_filename(employee_name, month),
               pdf_buffer.read(), 'application/pdf')
    msg.send(fail_silently=False)
    return True
