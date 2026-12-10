"""Welcome Aboard announcement — the new-joiner poster People & Culture
circulate to the whole company.

Fourth component of the Letters Generator. Unlike the other three it is not a
letter to one person: it is a one-page announcement ABOUT one person, sent to
everybody else. That difference drives every decision here --

  * it is drawn, not typeset. The other letters are a stack of flowables with
    an auto-shrink pass; this is a fixed poster whose coloured bands must land
    in the same place on every announcement, so it is painted straight onto a
    canvas at fractions of the page and only the body column reflows.
  * it carries a photograph, which the sender uploads.
  * it goes out as an HTML email that REPRODUCES the poster inline, with the
    PDF attached as well. Nobody opens an attachment to find out who joined;
    the announcement has to be readable in the preview pane.

The layout, the band colours and the wording all come from the People &
Culture template as it stands -- see the note above PAGE_W for the one
deliberate difference (page proportions).
"""
import io
from datetime import date, datetime
from xml.sax.saxutils import escape as _xml_escape

from reportlab.lib.colors import HexColor, white, black
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.enums import TA_CENTER, TA_LEFT
from reportlab.pdfgen import canvas as _canvas
from reportlab.platypus import Paragraph
from reportlab.lib.utils import ImageReader

from .offer_letter import _LOGO_BYTES, _esc

# ── The template's palette, sampled from the approved artwork ──────────────
GOLD_BAND   = HexColor('#C9A227')   # "WELCOME ABOARD" header, footer middle
PALE_YELLOW = HexColor('#FFE699')   # date strip
PALE_BLUE   = HexColor('#C6D9F1')   # department strip, footer right
MID_BLUE    = HexColor('#95B3D7')   # "Appointment of ..." strip
GREEN       = HexColor('#92D050')   # the values column
NAVY_TEXT   = HexColor('#1F3864')   # the name, and dark text on pale bands
FOOT_NAVY   = HexColor('#1F4E79')   # footer left
RED         = HexColor('#C00000')   # "The Values We Believe In" highlight
HAIRLINE    = HexColor('#7F7F7F')

# The footer is the company's identity, not the joiner's: the same three cells
# on every announcement, whether the person sits in Delhi or at the plant.
# Fixed here rather than offered as a form field, because a field invites
# somebody to put the joiner's own location in it and quietly make one poster
# disagree with the rest.
FOOTER_LEFT  = 'APIS INDIA LIMITED'
FOOTER_SITE  = 'www.apisindia.com'
FOOTER_RIGHT = 'Delhi, India'

# The company's departments, as People & Culture maintain them. A fixed list
# rather than a free-text box because this one goes on an announcement every
# employee reads: "Export", "Exports" and "EXPORT" are one department, and the
# three spellings are how a tool stops being able to answer "who joined
# Manufacturing this year". Held here, served to the form from
# /api/pms/welcome/options/, so there is one copy of it and not two.
DEPARTMENTS = [
    'Admin & Facilities',
    'Business Development',
    'Business Excellence',
    'Company Secretarial',
    "Director's Office",
    'Engineering',
    'Export',
    'Finance & Accounts',
    'Information Technology',
    'Manufacturing',
    'Marketing',
    'New Product Development',
    'People & Culture',
    'Procurement',
    'Production',
    'Quality Assurance & Control',
    'Sales',
    'Stores & Despatch',
    'Supply Chain Management (SCM)',
]

_DEPT_BY_KEY = {' '.join(d.lower().split()): d for d in DEPARTMENTS}


def canonical_department(value):
    """The list's spelling of `value`, or `value` unchanged.

    Tolerant on the way in and strict on the way out. The form offers the list
    so nothing else should arrive, but the CTC Calculator prefill carries
    whatever was typed into a spreadsheet months ago, and an announcement is
    not the place to discover that. A department that is genuinely not on the
    list is kept as typed rather than blanked -- losing it would be worse than
    an odd spelling, and it is visible on the poster either way.
    """
    v = str(value or '').strip()
    return _DEPT_BY_KEY.get(' '.join(v.lower().split()), v)


# The values are the company's, not the joiner's — fixed, never a form field.
# The capital that opens each line spells UPLIFT; that is why the first letter
# is set bold and the rest is not.
VALUES = [
    ('U', 'nwavering Integrity'),
    ('P', 'eople First'),
    ('L', 'ifelong Learning'),
    ('I', 'nnovative Thinking'),
    ('F', 'uturistic Focus'),
    ('T', 'rusted Excellence'),
]

# The approved artwork is slightly squarer than A4 (it came out of Word with
# its own page setup). The poster is drawn on A4 so that it prints and attaches
# like every other document the portal produces; every band keeps its position
# as a FRACTION of the page, so the proportions BETWEEN the bands are the
# template's and only the overall page shape differs.
PAGE_W, PAGE_H = A4

# The hairline frame around the whole poster. Every fraction below is measured
# INSIDE it, never across the full page: measured across the page, a band that
# runs 0.0 -> 1.0 ends up a few points wider than the frame it is supposed to
# sit in, and prints as a colour bar hanging off both edges.
FRAME   = 4.0
INNER_W = PAGE_W - 2 * FRAME

# Every band is a fraction of that inner width, so the poster looks the same
# whatever the page size becomes later. Values read off the approved artwork.
X_SPLIT    = 0.482        # white/gold split in the header, and in the strips
GREEN_X0   = 0.006
GREEN_X1   = 0.270
BODY_X0    = 0.300
BODY_X1    = 0.968


def _f(v):
    """Fraction of the width INSIDE the frame -> points from the page's left."""
    return FRAME + v * INNER_W


def _ordinal(n):
    """1 -> 1st, 2 -> 2nd, 11 -> 11th. The template dates read '02nd Dec, 2026'."""
    n = int(n)
    if 10 <= n % 100 <= 20:
        return 'th'
    return {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')


def fmt_banner_date(v):
    """'02nd December, 2026' — the date strip, spelled out in full.

    Anything that is not a date passes through untouched, so People & Culture
    can type a phrase there if they ever need to.
    """
    if v is None or str(v).strip() == '':
        return ''
    d = v
    if isinstance(d, datetime):
        d = d.date()
    if not isinstance(d, date):
        try:
            from dateutil import parser as _p
            d = _p.parse(str(v).strip(), dayfirst=True).date()
        except Exception:
            return str(v).strip()
    return f"{d.day:02d}{_ordinal(d.day)} {d.strftime('%B')}, {d.year}"


def fmt_long_date(v):
    """'1st December, 2026' — the form used inside the body sentence."""
    if v is None or str(v).strip() == '':
        return ''
    d = v
    if isinstance(d, datetime):
        d = d.date()
    if not isinstance(d, date):
        try:
            from dateutil import parser as _p
            d = _p.parse(str(v).strip(), dayfirst=True).date()
        except Exception:
            return str(v).strip()
    return f"{d.day}{_ordinal(d.day)} {d.strftime('%B')}, {d.year}"


def pronouns(salutation):
    """(subject, object, possessive) from the salutation.

    Derived rather than asked for: the form already collects Mr./Ms., and a
    second gender field on an announcement form is both redundant and a thing
    somebody would eventually fill in inconsistently. An unrecognised
    salutation falls back to 'They', which reads correctly in every sentence
    this module builds.
    """
    s = str(salutation or '').strip().lower().rstrip('.')
    if s in ('mr', 'shri', 'sh'):
        return 'He', 'him', 'his'
    if s in ('ms', 'mrs', 'miss', 'smt'):
        return 'She', 'her', 'her'
    return 'They', 'them', 'their'


def _first_name(name):
    return str(name or '').strip().split(' ')[0] if str(name or '').strip() else ''


def _paras(text):
    """A textarea into paragraphs, escaped. Blank lines are separators."""
    if not text:
        return []
    return [_esc(c.strip()) for c in str(text).replace('\r\n', '\n').split('\n') if c.strip()]


def build_body_paragraphs(d):
    """The announcement's prose, as a list of reportlab markup strings.

    `d` is the saved row's field dict. Every clause is conditional: an
    announcement with no previous employers, no qualification and no last
    assignment still reads as a whole sentence rather than leaving "He brings
    over + years of experience in ." on the page.

    `custom_body`, when filled, replaces the middle (the welcome sentence
    through the last assignment) and keeps the greeting, the contact block and
    the closing — the parts nobody wants to retype.
    """
    sal = str(d.get('salutation') or 'Mr.').strip()
    name = str(d.get('employee_name') or '').strip()
    first = _first_name(name)
    subj, obj, _poss = pronouns(sal)
    out = []

    custom = str(d.get('custom_body') or '').strip()
    if custom:
        out.extend(_paras(custom))
    else:
        designation = _esc(d.get('designation') or '')
        eff = fmt_long_date(d.get('effective_date'))
        loc = _esc(d.get('location') or '')
        welcome = (f"We are pleased to welcome <b>{_esc(sal)} {_esc(name)}</b> to APIS India "
                   f"Limited as <b>{designation}</b>")
        if eff:
            welcome += f"<b>, effective {_esc(eff)},</b>"
        if loc:
            welcome += f" based in <b>{loc}</b>"
        welcome += '.'
        if str(d.get('reports_to') or '').strip():
            welcome += f" {subj} reports to <b>{_esc(d['reports_to'])}</b>."
        out.append(welcome)

        qual = str(d.get('qualification') or '').strip()
        if qual:
            line = f"{_esc(sal)} {_esc(first)} holds {_esc(qual)}"
            inst = str(d.get('institute') or '').strip()
            line += f" – <b>{_esc(inst)}</b>." if inst else '.'
            out.append(line)

        years = str(d.get('experience_years') or '').strip()
        areas = str(d.get('experience_areas') or '').strip()
        prev = str(d.get('previous_companies') or '').strip()
        if years or areas:
            exp = f"{subj} brings"
            if years:
                exp += f" over <b>{_esc(years)}+ years</b>"
            exp += " of diverse experience"
            if areas:
                exp += f" in {_esc(areas)}"
            exp += '.'
            if prev:
                exp += f" {subj} has worked previously with <b>{_esc(prev)}</b>."
            out.append(exp)
        elif prev:
            out.append(f"{subj} has worked previously with <b>{_esc(prev)}</b>.")

        last_co = str(d.get('last_company') or '').strip()
        if last_co:
            # Spelled out rather than built with a conditional expression:
            # the domain clause is optional and the sentence has to stay
            # grammatical with it and without it.
            domain = str(d.get('last_domain') or '').strip()
            if domain:
                line = (f"In <b>{_esc(domain)}</b>, {_poss} last assignment was with "
                        f"<b>{_esc(last_co)}</b>")
            else:
                line = f"{_poss.capitalize()} last assignment was with <b>{_esc(last_co)}</b>"
            role = str(d.get('last_role') or '').strip()
            line += f" as <b>{_esc(role)}</b>." if role else '.'
            out.append(line)

    contact = []
    if str(d.get('email') or '').strip():
        contact.append(f"Email: {_esc(d['email'])}")
    if str(d.get('mobile') or '').strip():
        contact.append(f"Mobile: {_esc(d['mobile'])}")
    if str(d.get('hr_buddy') or '').strip():
        contact.append(f"HR Buddy: {_esc(d['hr_buddy'])}")
    if contact:
        out.append('Contact Details:<br/>' + '<br/>'.join(contact))

    if name:
        out.append(f"Please join us in welcoming {_esc(sal)} {_esc(first)} to the APIS India "
                   f"family and wishing {obj} a successful tenure with us.")
    out.append('Warm regards,<br/>Team – People &amp; Culture')
    return out


# ══════════════════════════════════════════════════════════════════════════
#  PDF
# ══════════════════════════════════════════════════════════════════════════

def photo_box(img_bytes, avail_w, max_h):
    """The (width, height) the photograph should occupy.

    Taken from the IMAGE's own proportions rather than a fixed frame. A fixed
    portrait frame letterboxes every photograph that is not exactly that
    shape, and the white bars above and below it are the first thing anyone
    notices on the poster. Here the frame is the picture: it fills the column
    unless that would make it too tall, and then it is the height that
    governs and the width that gives way.

    Falls back to passport proportions when there is no photograph or the
    upload cannot be read, so the empty placeholder still looks deliberate.
    """
    fallback = (avail_w, min(max_h, avail_w * 1.22))
    if not img_bytes:
        return fallback
    try:
        iw, ih = ImageReader(io.BytesIO(img_bytes)).getSize()
        if not iw or not ih:
            return fallback
    except Exception:
        return fallback
    h = avail_w * ih / iw
    if h <= max_h:
        return (avail_w, h)
    return (max_h * iw / ih, max_h)


def _draw_photo(c, img_bytes, x, y, w, h):
    """Draw the photograph filling exactly (x, y, w, h).

    The box was sized from this same image by `photo_box`, so the picture
    fills it edge to edge and there is nothing to letterbox. Draws the empty
    frame when there is no photo or the upload cannot be read — an
    announcement without a picture is still an announcement, and a broken
    image must not lose the whole poster.
    """
    drawn = False
    if img_bytes:
        try:
            c.drawImage(ImageReader(io.BytesIO(img_bytes)), x, y, w, h,
                        preserveAspectRatio=False, mask='auto')
            drawn = True
        except Exception:
            drawn = False
    if not drawn:
        c.setFillColor(HexColor('#EFEFEF'))
        c.rect(x, y, w, h, stroke=0, fill=1)
        c.setFillColor(HexColor('#9A9A9A'))
        c.setFont('Helvetica-Oblique', 8)
        c.drawCentredString(x + w / 2, y + h / 2 - 3, 'Photograph')
    c.setStrokeColor(HAIRLINE)
    c.setLineWidth(0.8)
    c.rect(x, y, w, h, stroke=1, fill=0)


def _wrap_words(c, text, font, size, width):
    """`text` split into the fewest lines that each fit `width`."""
    words, lines, line = text.split(), [], ''
    for w in words:
        trial = f'{line} {w}'.strip()
        if line and c.stringWidth(trial, font, size) > width:
            lines.append(line)
            line = w
        else:
            line = trial
    if line:
        lines.append(line)
    return lines


def _fit_paragraphs(paras, width, height, sizes=(11.5, 11, 10.5, 10, 9.5, 9, 8.5, 8, 7.5, 7)):
    """Largest font size at which the body column still fits the space it has.

    The poster's bands are fixed, so the body cannot push them down the page
    the way a letter's flowables can — it has to fit. Content is never cut:
    the type shrinks instead, which is the same rule the appraisal and warning
    letters follow.
    """
    for size in sizes:
        style = ParagraphStyle('WABody', fontName='Helvetica', fontSize=size,
                               leading=size * 1.42, spaceAfter=size * 0.95,
                               alignment=TA_LEFT, textColor=black)
        built, total = [], 0.0
        for p in paras:
            para = Paragraph(p, style)
            _w, h = para.wrap(width, height)
            built.append(para)
            total += h + style.spaceAfter
        if total <= height:
            return built, size
    return built, sizes[-1]


def generate_welcome_aboard_pdf(d, photo_bytes=None):
    """Render the Welcome Aboard poster and return a BytesIO of the PDF.

    `d` is a plain dict of the row's fields, so the same function serves the
    saved record, the live preview and the test suite.
    """
    buf = io.BytesIO()
    name = str(d.get('employee_name') or 'New Joiner').strip()
    c = _canvas.Canvas(buf, pagesize=A4)
    c.setTitle(f"Welcome Aboard - {name}")
    c.setAuthor('APIS India Limited')

    H = PAGE_H

    def band(y_top, h, x0, x1, colour):
        """A filled band, measured from the TOP of the page because that is how
        the artwork is laid out; reportlab's origin is bottom-left."""
        c.setFillColor(colour)
        c.rect(_f(x0), H - y_top - h, _f(x1) - _f(x0), h, stroke=0, fill=1)

    # ── outer frame ────────────────────────────────────────────────────────
    c.setStrokeColor(black)
    c.setLineWidth(1.0)
    c.rect(FRAME, FRAME, INNER_W, PAGE_H - 2 * FRAME, stroke=1, fill=0)

    # ── 1. header: logo | WELCOME ABOARD ───────────────────────────────────
    hdr_h = 0.128 * H
    band(0, hdr_h, 0.0, 1.0, white)
    band(0, hdr_h, X_SPLIT, 1.0, GOLD_BAND)
    c.setFillColor(white)
    c.setFont('Helvetica-Bold', 25)
    c.drawRightString(_f(0.962), H - hdr_h / 2 - 9, 'WELCOME ABOARD')
    if _LOGO_BYTES:
        try:
            lw = 0.205 * INNER_W
            lh = lw * 109 / 198
            c.drawImage(ImageReader(io.BytesIO(_LOGO_BYTES)),
                        _f(0.115), H - (hdr_h + lh) / 2 - 2, lw, lh,
                        preserveAspectRatio=True, mask='auto')
        except Exception:
            pass
    c.setStrokeColor(black)
    c.setLineWidth(0.8)
    c.line(FRAME, H - hdr_h, PAGE_W - FRAME, H - hdr_h)

    # ── 2. date | department ───────────────────────────────────────────────
    strip_h = 26
    y = hdr_h
    band(y, strip_h, 0.0, X_SPLIT, PALE_YELLOW)
    band(y, strip_h, X_SPLIT, 1.0, PALE_BLUE)
    c.setFillColor(HexColor('#3F3000'))
    c.setFont('Helvetica-Bold', 11)
    c.drawCentredString(_f(X_SPLIT / 2), H - y - strip_h / 2 - 4,
                        f"Date : {fmt_banner_date(d.get('letter_date'))}")
    c.setFillColor(black)
    dept = str(d.get('department') or '').strip()
    c.drawCentredString(_f((X_SPLIT + 1) / 2), H - y - strip_h / 2 - 4,
                        f"Department -  {dept}" if dept else 'Department')
    c.setStrokeColor(black)
    c.line(FRAME, H - y - strip_h, PAGE_W - FRAME, H - y - strip_h)

    # ── 3. "Appointment of <designation>" ──────────────────────────────────
    y += strip_h + 12
    appt_h = 34
    band(y, appt_h, 0.0, 1.0, MID_BLUE)
    desig = str(d.get('designation') or '').strip()
    label, value = 'Appointment of  ', desig
    # A long designation shrinks to fit the band instead of running past the
    # frame. 14pt is the template's size and almost every title keeps it.
    appt_size = 14
    for appt_size in (14, 13, 12, 11, 10, 9):
        if (c.stringWidth(label, 'Helvetica', appt_size)
                + c.stringWidth(value, 'Helvetica-Bold', appt_size)) <= INNER_W * 0.95:
            break
    c.setFont('Helvetica', appt_size)
    lw = c.stringWidth(label, 'Helvetica', appt_size)
    vw = c.stringWidth(value, 'Helvetica-Bold', appt_size)
    # Centred on the BAND, and never allowed to start before it: a long
    # designation centred on the page runs out past the frame on both sides.
    start = max(_f(0.02), (_f(0.0) + _f(1.0) - lw - vw) / 2)
    base = H - y - appt_h / 2 - appt_size / 2.8
    c.setFillColor(HexColor('#404040'))
    c.drawString(start, base, label)
    c.setFillColor(NAVY_TEXT)
    c.setFont('Helvetica-Bold', appt_size)
    c.drawString(start + lw, base, value)

    # ── 6. footer, measured up from the bottom ─────────────────────────────
    foot_h = 30
    c.setFillColor(FOOT_NAVY)
    c.rect(_f(0.0), FRAME, _f(0.31) - _f(0.0), foot_h, stroke=0, fill=1)
    c.setFillColor(GOLD_BAND)
    c.rect(_f(0.31), FRAME, _f(0.645) - _f(0.31), foot_h, stroke=0, fill=1)
    c.setFillColor(PALE_BLUE)
    c.rect(_f(0.645), FRAME, _f(1.0) - _f(0.645), foot_h, stroke=0, fill=1)
    c.setFillColor(white)
    c.setFont('Helvetica-Bold', 11)
    c.drawString(_f(0.025), FRAME + foot_h / 2 - 4, FOOTER_LEFT)
    c.drawCentredString(_f((0.31 + 0.645) / 2), FRAME + foot_h / 2 - 4, FOOTER_SITE)
    c.setFillColor(NAVY_TEXT)
    c.setFont('Helvetica', 11)
    c.drawCentredString(_f((0.645 + 1.0) / 2), FRAME + foot_h / 2 - 4, FOOTER_RIGHT)

    # ── 4/5. the two body columns ──────────────────────────────────────────
    col_top = y + appt_h + 20              # from the top
    col_bottom = FRAME + foot_h + 16       # from the bottom
    col_h = H - col_top - col_bottom

    # Left: the green values column.
    gx0, gx1 = _f(GREEN_X0), _f(GREEN_X1)
    gw = gx1 - gx0
    c.setFillColor(GREEN)
    c.rect(gx0, col_bottom, gw, col_h, stroke=0, fill=1)

    pad = 10
    text_x = gx0 + pad                     # one left edge for everything below
    text_w = gw - 2 * pad

    # The photograph decides its own height, so it is never letterboxed.
    photo_w, photo_h = photo_box(photo_bytes, text_w, col_h * 0.42)
    photo_y = H - col_top - 16 - photo_h
    _draw_photo(c, photo_bytes, gx0 + (gw - photo_w) / 2, photo_y, photo_w, photo_h)

    # Name, wrapped: a long name must not run off the green column.
    name_style = ParagraphStyle('WAName', fontName='Helvetica-Bold', fontSize=15,
                                leading=17, alignment=TA_CENTER, textColor=NAVY_TEXT)
    for size in (15, 13.5, 12, 11, 10):
        name_style.fontSize, name_style.leading = size, size * 1.15
        np = Paragraph(_esc(name.upper()), name_style)
        _w, nh = np.wrap(text_w, 200)
        if nh <= 60:
            break
    name_y = photo_y - 16 - nh
    np.drawOn(c, text_x, name_y)

    # "The Values We Believe In" — the red highlight is part of the artwork.
    # Wrapped to whatever the column can take rather than split at a fixed
    # word, so the heading does not strand "In" on a line of its own.
    vh_y = name_y - 34
    heading_lines = _wrap_words(c, 'The Values We Believe In', 'Helvetica-Bold', 10, text_w - 6)
    c.setFont('Helvetica-Bold', 10)
    for i, line in enumerate(heading_lines):
        ly = vh_y - i * 14
        c.setFillColor(RED)
        c.rect(text_x, ly - 3, c.stringWidth(line, 'Helvetica-Bold', 10) + 6, 13,
               stroke=0, fill=1)
        c.setFillColor(white)
        c.drawString(text_x + 3, ly, line)

    # The six values, each on its own white plate.
    #
    # All six start at the same left edge, not centred on the column: centred,
    # every line begins somewhere different and the capitals that spell UPLIFT
    # stop lining up, which is the whole point of them.
    v_y = vh_y - (len(heading_lines) - 1) * 14 - 28
    gap = min(26, max(16, (v_y - col_bottom - 12) / len(VALUES)))
    for cap, rest in VALUES:
        cw = c.stringWidth(cap, 'Helvetica-Bold', 10)
        rw = c.stringWidth(rest, 'Helvetica', 10)
        c.setFillColor(white)
        c.rect(text_x, v_y - 3, cw + rw + 6, 13, stroke=0, fill=1)
        c.setFillColor(black)
        c.setFont('Helvetica-Bold', 10)
        c.drawString(text_x + 3, v_y, cap)
        c.setFont('Helvetica', 10)
        c.drawString(text_x + 3 + cw, v_y, rest)
        v_y -= gap

    # Right: the announcement itself.
    bx0, bx1 = _f(BODY_X0), _f(BODY_X1)
    paras = ['Dear APISIANs,'] + build_body_paragraphs(d)
    built, _size = _fit_paragraphs(paras, bx1 - bx0, col_h)
    ty = H - col_top
    for para in built:
        _w, ph = para.wrap(bx1 - bx0, col_h)
        ty -= ph
        para.drawOn(c, bx0, ty)
        ty -= para.style.spaceAfter

    c.showPage()
    c.save()
    buf.seek(0)
    return buf


# ══════════════════════════════════════════════════════════════════════════
#  Email — the poster reproduced inline, PDF attached
# ══════════════════════════════════════════════════════════════════════════

def _h(v):
    """HTML-escape a value for the email body."""
    return _xml_escape(str(v if v is not None else ''))


def _markup_to_html(s):
    """reportlab markup -> email HTML. Both use <b> and <br/>, and every
    dynamic value was already escaped by `_esc` on the way in, so this is the
    identity function today. It exists so that the two renderers stay honest
    about the fact that they consume the SAME strings -- if the poster ever
    grows a tag the email cannot show, it gets translated here rather than
    leaking raw markup into somebody's inbox."""
    return s


def welcome_email_html(d, photo_cid=None, logo_cid=None):
    """The announcement as an HTML table that survives Outlook.

    Nested tables with bgcolor, not CSS grid or flexbox: this is read in
    Outlook on Windows, which renders mail through Word and ignores most
    modern layout. The poster is reproduced rather than merely attached
    because an announcement nobody opens has announced nothing.
    """
    paras = build_body_paragraphs(d)
    body_html = ''.join(
        f'<p style="margin:0 0 11px 0;">{_markup_to_html(p)}</p>' for p in paras)
    # Left-aligned, like the poster: centred, every line starts somewhere
    # different and the capitals that spell UPLIFT stop lining up.
    values_html = ''.join(
        f'<tr><td align="left" style="padding:3px 10px;">'
        f'<span style="background:#ffffff;padding:2px 6px;font-size:13px;">'
        f'<b>{cap}</b>{_h(rest)}</span></td></tr>'
        for cap, rest in VALUES)
    # width only, never height: the picture keeps its own proportions here
    # exactly as it does on the poster, so neither is letterboxed.
    photo_html = (f'<img src="cid:{photo_cid}" width="150" '
                  f'style="display:block;height:auto;border:1px solid #7f7f7f;" alt="">'
                  if photo_cid else
                  '<div style="width:150px;height:180px;background:#efefef;'
                  'border:1px solid #7f7f7f;"></div>')
    logo_html = (f'<img src="cid:{logo_cid}" width="150" style="display:block;" alt="APIS India">'
                 if logo_cid else
                 '<span style="font-size:20px;font-weight:bold;color:#C00000;">APIS</span>')
    dept = _h(d.get('department') or '')
    desig = _h(d.get('designation') or '')
    name = _h(str(d.get('employee_name') or '').upper())

    return f"""<html><body style="margin:0;padding:0;background:#f2f2f2;">
<table width="100%" cellpadding="0" cellspacing="0" style="background:#f2f2f2;"><tr><td align="center">
<table width="700" cellpadding="0" cellspacing="0" border="0"
       style="background:#ffffff;border:1px solid #000000;
              font-family:Calibri,Aptos,Arial,sans-serif;color:#222;">

  <tr>
    <td width="48%" align="center" style="padding:14px 0;">{logo_html}</td>
    <td width="52%" align="right" bgcolor="#C9A227"
        style="padding:14px 20px;color:#ffffff;font-size:26px;font-weight:bold;">
      WELCOME ABOARD</td>
  </tr>

  <tr>
    <td bgcolor="#FFE699" align="center"
        style="padding:7px 0;font-size:14px;font-weight:bold;color:#3F3000;">
      Date : {_h(fmt_banner_date(d.get('letter_date')))}</td>
    <td bgcolor="#C6D9F1" align="center"
        style="padding:7px 0;font-size:14px;font-weight:bold;">
      Department -  {dept}</td>
  </tr>

  <tr><td colspan="2" height="10"></td></tr>

  <tr>
    <td colspan="2" bgcolor="#95B3D7" align="center" style="padding:10px 0;font-size:17px;">
      <span style="color:#404040;">Appointment of&nbsp;&nbsp;</span>
      <b style="color:#1F3864;">{desig}</b></td>
  </tr>

  <tr><td colspan="2" height="16"></td></tr>

  <tr>
    <td width="30%" valign="top" style="padding:0 0 0 6px;">
      <table width="100%" cellpadding="0" cellspacing="0" bgcolor="#92D050">
        <tr><td align="center" style="padding:14px 10px 8px 10px;">{photo_html}</td></tr>
        <tr><td align="center" style="padding:4px 8px 12px 8px;
                 font-size:16px;font-weight:bold;color:#1F3864;">{name}</td></tr>
        <tr><td align="left" style="padding:0 10px 10px 10px;">
          <span style="background:#C00000;color:#ffffff;font-size:12px;font-weight:bold;
                       padding:2px 5px;">The Values We Believe In</span></td></tr>
        {values_html}
        <tr><td height="16"></td></tr>
      </table>
    </td>
    <td width="70%" valign="top" style="padding:0 22px 0 18px;font-size:14px;line-height:1.5;">
      <p style="margin:0 0 11px 0;">Dear APISIANs,</p>
      {body_html}
    </td>
  </tr>

  <tr><td colspan="2" height="18"></td></tr>

  <tr>
    <td colspan="2">
      <table width="100%" cellpadding="0" cellspacing="0"><tr>
        <td width="31%" bgcolor="#1F4E79"
            style="padding:9px 16px;color:#ffffff;font-size:13px;font-weight:bold;">
          {_h(FOOTER_LEFT)}</td>
        <td width="33%" bgcolor="#C9A227" align="center"
            style="padding:9px 0;color:#ffffff;font-size:13px;font-weight:bold;">
          {_h(FOOTER_SITE)}</td>
        <td width="36%" bgcolor="#C6D9F1" align="center"
            style="padding:9px 0;color:#1F3864;font-size:13px;">
          {_h(FOOTER_RIGHT)}</td>
      </tr></table>
    </td>
  </tr>
</table>
<p style="font-family:Calibri,Arial,sans-serif;font-size:11px;color:#888;margin:10px 0 24px 0;">
  Sent by People &amp; Culture, APIS India Limited. The announcement is also attached as a PDF.</p>
</td></tr></table>
</body></html>"""


def send_welcome_aboard_email(recipients, d, pdf_buffer, photo_bytes=None,
                              connection=None, reply_to=None):
    """Send the announcement to `recipients`.

    Everyone goes in Bcc, never To or Cc. A company-wide announcement exposing
    several hundred addresses in a visible header is how an internal mail
    becomes a mailing list for anyone who later forwards it, and a reply-all
    storm on a welcome note is a well-known way to take a mail server down.
    The To header is the sending account itself so the message is not
    headerless.
    """
    from django.conf import settings
    from django.core.mail import EmailMessage

    clean = []
    seen = set()
    for e in recipients or []:
        a = str(e or '').strip()
        if a and a.lower() not in seen:
            seen.add(a.lower())
            clean.append(a)
    if not clean:
        raise ValueError('No recipients.')

    name = str(d.get('employee_name') or 'our new colleague').strip()
    desig = str(d.get('designation') or '').strip()
    subject = f"Welcome Aboard — {name}" + (f" | {desig}" if desig else '')

    from_email = (getattr(settings, 'OFFER_LETTER_EMAIL_HOST_USER', None)
                  or settings.EMAIL_HOST_USER)

    photo_cid = 'wa_photo' if photo_bytes else None
    logo_cid = 'wa_logo' if _LOGO_BYTES else None
    html = welcome_email_html(d, photo_cid=photo_cid, logo_cid=logo_cid)

    msg = EmailMessage(subject=subject, body=html, from_email=from_email,
                       to=[from_email], bcc=clean, connection=connection,
                       reply_to=[reply_to] if reply_to else None)
    msg.content_subtype = 'html'
    msg.mixed_subtype = 'related'      # so cid: images resolve in the body

    def _inline(cid, raw, subtype):
        from email.mime.image import MIMEImage
        img = MIMEImage(raw, _subtype=subtype)
        img.add_header('Content-ID', f'<{cid}>')
        img.add_header('Content-Disposition', 'inline')
        msg.attach(img)

    if logo_cid:
        try:
            _inline(logo_cid, _LOGO_BYTES, 'png')
        except Exception:
            pass
    if photo_cid:
        try:
            _inline(photo_cid, photo_bytes, 'jpeg')
        except Exception:
            pass

    pdf_buffer.seek(0)
    safe = (name or 'new_joiner').replace(' ', '_')
    msg.attach(f"Welcome_Aboard_{safe}.pdf", pdf_buffer.read(), 'application/pdf')
    msg.send(fail_silently=False)
    return len(clean)
