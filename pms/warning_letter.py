"""Warning / disciplinary letter PDF generation and email automation.

Second component of the Letters Generator (see offer_letter.py for the
appraisal / CTC-revision letters). Shares the same letterhead assets, signatory
and auto-fit machinery so both letter types look like they came from the same
office, but keeps its own body content, DB table and history.

Supported letter types (WarningLetter.WARNING_TYPE_CHOICES):
  • Verbal Warning          • Second Written Warning   • Show Cause Notice
  • First Written Warning   • Final Warning
A free-text `warning_type_label` overrides the heading when HR needs wording
the fixed list doesn't cover.

Target length is ONE page. Content is never dropped to make it fit — the
font auto-shrinks instead (same rule as the appraisal letters).
"""
import io
from datetime import datetime

from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import inch
from reportlab.lib.colors import HexColor
from reportlab.lib.enums import TA_CENTER, TA_JUSTIFY, TA_LEFT
from reportlab.platypus import (SimpleDocTemplate, Paragraph, Spacer, Table,
                                TableStyle, Image, HRFlowable, KeepTogether)
from reportlab.lib import colors

# Reuse the appraisal letter's letterhead assets/signatory so both letters
# share one visual identity and one place to update the signature image.
from .offer_letter import (_logo_image, _signature_image, _esc,
                           SIGNATORY_NAME, SIGNATORY_TITLE,
                           NAVY, GOLD, GREY)

# Heading + the "nature of this letter" sentence for each type. Keeping these
# side by side makes it obvious that escalation wording changes with severity.
WARNING_TYPE_TEXT = {
    'verbal': (
        'Verbal Warning',
        'This letter serves as a formal record of the verbal warning issued to you.',
    ),
    'first': (
        'First Written Warning',
        'This letter serves as a <b>First Written Warning</b> and is being placed on your '
        'personnel record.',
    ),
    'second': (
        'Second Written Warning',
        'This letter serves as a <b>Second Written Warning</b>. Please note that this follows '
        'earlier counselling/warning on the same or a related matter.',
    ),
    'final': (
        'Final Warning',
        'This letter serves as a <b>Final Warning</b>. Any further recurrence will leave the '
        'Management with no option but to initiate disciplinary action, which may include '
        'termination of your employment.',
    ),
    'show_cause': (
        'Show Cause Notice',
        'This letter is a <b>Show Cause Notice</b> requiring your written explanation before the '
        'Management decides on any further course of action.',
    ),
    # NOT a disciplinary warning, and deliberately not worded like one. It is a
    # performance conversation with the frontline sales team: it names the
    # operating standards rather than an incident, and it ends by offering
    # support. It shares this table and this pipeline because the flow around
    # it is identical -- it shares none of the wording. See ADVISORY_* below.
    'sales_advisory': (
        'Sales Performance Advisory &amp; Expectations Letter',
        'This letter sets out the Company&rsquo;s performance expectations and the support '
        'available to you in meeting them.',
    ),
}

# ── The Sales Performance Advisory letter ───────────────────────────────────
# People & Culture's own wording, reproduced verbatim. It is one fixed piece of
# writing, not an assembly of fragments, so it lives here whole and readable.
# Only the period under review, the quarter ahead and the three operating
# standards are filled in, and every one of them comes from
# `WarningLetter.extra_fields` -- the column that exists precisely so a number
# can change without a migration.
#
# THE DEFAULTS ARE THE FIRST LETTER'S FIGURES, NOT COMPANY POLICY. 45 TC calls,
# 60% PC and 8 hours are what the Q1 2026 letter said. A later quarter that has
# moved any of them passes the new figure; nothing here should be read as a
# standing rule, and nothing here should be the reason a standard goes out of
# date in writing.
ADVISORY_DEFAULTS = {
    'review_period': 'Q1',
    'improvement_period': 'Q2 (July&ndash;September 2026)',
    'min_hours': '8',
    'tc_calls': '45',
    'pc_percent': '60%',
}

# What this person actually did, against each of the four standards above.
# Unlike the standards these have NO default and no fallback: an absent figure
# prints nothing at all. A letter about somebody's performance must never
# carry a number nobody supplied, and "0" is a real and damning reading.
ADVISORY_ACTUALS = ('actual_hours', 'actual_tc', 'actual_pc', 'actual_aop',
                    'actual_compliance')


def advisory_values(extra=None):
    """The advisory's standards and this person's actuals against them.

    The standards fall back to the first letter's figures. The actuals fall
    back to nothing, which is the whole difference between the two: a standard
    left blank means "the usual one", an actual left blank means "we are not
    stating one".
    """
    extra = extra or {}
    out = {}
    for key, fallback in ADVISORY_DEFAULTS.items():
        value = str(extra.get(key) or '').strip()
        out[key] = _esc(value) if value else fallback
    for key in ADVISORY_ACTUALS:
        value = str(extra.get(key) or '').strip()
        out[key] = _esc(value) if value else ''
    return out


def _concern(standard, actual):
    """A concern bullet, with the person's own figure after it if there is one.

    The sentence naming the standard is always printed; the sentence naming
    what they did is printed only when somebody supplied it. Keeping them as
    two sentences rather than one rewritten sentence is what lets the same
    bullet serve a letter that states a figure and a letter that does not.
    """
    return f'{standard} {actual}'.strip() if actual else standard


def advisory_concern_actuals(v):
    """The four 'what you actually did' sentences, '' where nothing was given.

    Spelled out here rather than inline in the block list so the wording of a
    figure about somebody's performance is in one readable place. The TC and PC
    figures are one bullet but two independent numbers, so either can be stated
    on its own -- a letter that has TC and not PC should say so, not invent PC.
    """
    hours = (f"Your average market working hours are {v['actual_hours']} per day."
             if v['actual_hours'] else '')

    tc_pc = ''
    tc = (f"your TC is {v['actual_tc']} against {v['tc_calls']}"
          if v['actual_tc'] else '')
    pc = (f"your PC is {v['actual_pc']} against {v['pc_percent']}"
          if v['actual_pc'] else '')
    if tc and pc:
        tc_pc = f'Against the approved plan, {tc} and {pc}.'
    elif tc or pc:
        tc_pc = f'Against the approved plan, {tc or pc}.'

    aop = (f"Your secondary sales achievement is {v['actual_aop']} against the "
           "assigned target." if v['actual_aop'] else '')

    return hours, tc_pc, aop, v['actual_compliance']


def advisory_blocks(values):
    """The advisory letter as (kind, text) pairs, kind being 'p' or 'bullet'.

    ONE list, read top to bottom, used by BOTH the PDF and the email. That is
    the whole reason it is a function and not two templates: the letter filed
    on somebody's record and the letter in their inbox cannot be allowed to
    drift apart, and two copies of a paragraph always eventually do.
    """
    v = values
    hours_actual, tcpc_actual, aop_actual, compliance_actual = advisory_concern_actuals(v)
    return [
        ('p', f"It has been observed that your {v['review_period']} performance and adherence to "
              "the Company&rsquo;s sales operating standards have not met the expected "
              "requirements. As a member of the frontline sales team, you are expected to "
              "consistently follow the Company&rsquo;s systems, processes &amp; performance "
              "standards."),
        ('p', 'The key areas of concern are:'),
        ('bullet', _concern(f"Average market working hours below the minimum requirement of "
                            f"{v['min_hours']} hours per day.", hours_actual)),
        ('bullet', _concern('Non-adherence to the approved Tour Coverage (TC) and Productive '
                            'Calls (PC) plan.', tcpc_actual)),
        ('bullet', _concern('Under-achievement of assigned Secondary Sales (AOP) targets.',
                            aop_actual)),
        ('bullet', _concern('Inconsistent compliance with sales reporting, market discipline '
                            'and operating guidelines.', compliance_actual)),
        ('p', 'You are hereby advised to take immediate corrective action and ensure the '
              'following:'),
        ('bullet', f"Maintain a minimum of {v['min_hours']} productive market working hours every "
                   "working day."),
        ('bullet', f"Achieve 100% adherence to the approved TC ({v['tc_calls']} calls) &amp; PC "
                   f"({v['pc_percent']}) plan."),
        ('bullet', 'Improve secondary sales performance and strive to achieve your assigned '
                   'monthly targets.'),
        ('bullet', 'Follow all Company policies, reporting requirements &amp; sales processes '
                   'without exception.'),
        ('p', 'Your success is in your hands. Every market visit is an opportunity to build '
              'relationships, create business &amp; strengthen your professional career. Stay '
              'focused, work with discipline, follow the system &amp; continuously sharpen your '
              'saw by improving your knowledge, planning &amp; execution.'),
        ('p', f"{v['improvement_period']} is an opportunity for you to demonstrate your "
              "commitment, discipline &amp; capability by delivering consistent improvement in "
              "your performance. Your progress will be closely reviewed throughout the quarter, "
              "and we are confident that with greater focus, effective market execution, and "
              "adherence to the Company&rsquo;s systems, processes &amp; performance "
              "expectations, you can achieve the desired results."),
        ('p', 'We encourage you to make the most of this opportunity and demonstrate measurable '
              'improvement. However, failure to achieve satisfactory and sustained progress may '
              'result in further corrective action, including placement under a formal '
              '<b>Performance Improvement Plan (PIP)</b>, in accordance with Company policy.'),
        ('p', 'Discipline drives consistency. Consistency delivers results. Results create '
              'growth &amp; SUCCESS. The Company is committed to supporting your success and we '
              'are confident that with renewed focus and dedication, you can achieve your '
              'targets and build a rewarding career with APIS India Limited.'),
        ('p', 'We look forward to seeing a significant improvement in your performance.'),
    ]

RED = HexColor('#b03030')


def _type_text(warning_type, custom_label=''):
    """(heading, nature-sentence) for a warning type; custom label wins on the heading."""
    heading, nature = WARNING_TYPE_TEXT.get(warning_type, WARNING_TYPE_TEXT['first'])
    label = (custom_label or '').strip()
    return (_esc(label) if label else heading), nature


def _fmt_date(v):
    """Human 'dd Month yyyy' from a date/datetime/whatever-was-typed. Non-dates
    pass through unchanged so free text like 'week of 12 May' still prints."""
    if v is None or str(v).strip() == '':
        return ''
    if isinstance(v, datetime):
        return v.strftime('%d %B %Y')
    if hasattr(v, 'strftime'):
        return v.strftime('%d %B %Y')
    s = str(v).strip()
    try:
        from dateutil import parser as _dateparser
        return _dateparser.parse(s, dayfirst=True).strftime('%d %B %Y')
    except Exception:
        return s


def _paras(text):
    """Split a free-text block into paragraphs on blank lines / newlines, escaped
    for reportlab. HR types these into a textarea, so newlines are meaningful."""
    if not text:
        return []
    chunks = [c.strip() for c in str(text).replace('\r\n', '\n').split('\n')]
    return [_esc(c) for c in chunks if c]


def generate_warning_letter_pdf(employee_name, employee_code, designation='', department='',
                                salutation='Mr./Ms.', warning_type='first', warning_type_label='',
                                subject='', incident_date=None, incident_description='',
                                previous_warning_ref='', corrective_action='',
                                response_due_days=0, letter_date=None,
                                issued_by='', issued_by_designation='',
                                emp_details=None, remarks='', extra_fields=None):
    """Render a one-page warning letter and return a BytesIO of the PDF.

    `extra_fields` carries the Sales Performance Advisory's five figures; it is
    ignored by every other type.
    """
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer, pagesize=A4,
        leftMargin=0.72 * inch, rightMargin=0.72 * inch,
        topMargin=0.5 * inch, bottomMargin=0.5 * inch,
        # The advisory is titled for what it is: this string is what a PDF
        # reader shows in its tab and what a file manager indexes, so calling
        # it a warning contradicts the letter on the page.
        title=("Sales Performance Advisory - " if warning_type == 'sales_advisory'
               else "Warning Letter - ") + str(employee_name or ''),
        author='APIS India Limited',
    )

    ed = emp_details or {}
    letter_date = letter_date or datetime.now().date()
    date_str = _fmt_date(letter_date)
    inc_str = _fmt_date(incident_date)

    heading, nature_sentence = _type_text(warning_type, warning_type_label)
    emp_name = _esc(employee_name or 'Employee')
    emp_code = _esc(employee_code or '—')
    emp_desig = _esc(designation or '')
    emp_dept = _esc(department or '')
    title = _esc((salutation or 'Mr./Ms.').strip())
    signatory = _esc(issued_by.strip()) if (issued_by or '').strip() else SIGNATORY_NAME
    signatory_title = (_esc(issued_by_designation.strip())
                       if (issued_by_designation or '').strip() else SIGNATORY_TITLE)

    subj = _esc(subject.strip()) if (subject or '').strip() else heading

    # ── Body ────────────────────────────────────────────────────────────────
    opening = (
        "This letter is with reference to your conduct/performance in the course of your "
        "employment with <b>APIS India Limited</b>"
        + (f", specifically in connection with the incident dated <b>{inc_str}</b>." if inc_str
           else ".")
    )

    is_advisory = warning_type == 'sales_advisory'

    body_paras = [opening]
    incident_bits = _paras(incident_description)
    if incident_bits:
        body_paras.append("The details of the matter are as follows:")
        body_paras.extend(incident_bits)

    if (previous_warning_ref or '').strip():
        body_paras.append(
            "You have previously been advised on this matter "
            f"({_esc(previous_warning_ref.strip())}). Despite this, the Management observes that "
            "the required improvement has not been demonstrated."
        )

    body_paras.append(
        "Such conduct is not in line with the standards of discipline, professionalism and "
        "accountability expected of every employee of APIS India Limited, and is viewed seriously "
        "by the Management. " + nature_sentence
    )

    corrective_bits = _paras(corrective_action)
    if corrective_bits:
        body_paras.append("You are advised to take the following corrective action with immediate effect:")
        body_paras.extend(corrective_bits)
    else:
        body_paras.append(
            "You are advised to ensure immediate and sustained improvement, and to strictly adhere "
            "to the Company's policies, code of conduct and the standards expected of your role."
        )

    try:
        due_days = int(response_due_days or 0)
    except (TypeError, ValueError):
        due_days = 0
    if due_days > 0:
        body_paras.append(
            f"You are required to submit your written explanation to the People &amp; Culture "
            f"department within <b>{due_days} day(s)</b> of receipt of this letter. Failure to "
            "respond within the stipulated time will be construed as your acceptance of the above, "
            "and the Management shall be free to proceed as it deems appropriate."
        )

    if warning_type != 'final':
        body_paras.append(
            "Please treat this as a serious communication. Any recurrence of such conduct will "
            "invite further disciplinary action as per the Company's policies."
        )

    body_paras.append(
        "We trust you will take this communication in the right spirit and demonstrate the "
        "improvement expected of you."
    )

    # The advisory is a different letter, not a variation on this one: it opens
    # on the period under review rather than on "your conduct/performance", and
    # it carries bullet lists. So it replaces the assembled body wholesale,
    # leaving the standard path above exactly as it was.
    if is_advisory:
        body_blocks = advisory_blocks(advisory_values(extra_fields))
    else:
        body_blocks = [('p', p) for p in body_paras]

    remark_bits = _paras(remarks)

    ack_line = (
        "<b>Acknowledgement:</b> I have received and read the contents of this letter and "
        "understand the same."
    )
    sign_line = ("Employee Signature: ______________________ &nbsp;&nbsp; "
                 "Name: ______________________ &nbsp;&nbsp; Date: ________________")
    copy_line = "<b>cc:</b> Personnel File &nbsp;|&nbsp; Reporting Manager &nbsp;|&nbsp; People &amp; Culture"

    # ── Page builder parameterised by shrink scale (auto-fit to one page) ────
    def build(s):
        t_title = ParagraphStyle('WTitle', fontSize=15 * s, textColor=NAVY, alignment=TA_CENTER,
                                 spaceAfter=2 * s, fontName='Helvetica-Bold', leading=18 * s)
        t_conf = ParagraphStyle('WConf', fontSize=9.5 * s, textColor=RED, alignment=TA_CENTER,
                                spaceAfter=8 * s, fontName='Helvetica-BoldOblique')
        t_meta = ParagraphStyle('WMeta', fontSize=10 * s, leading=13.5 * s, spaceAfter=1)
        t_subj = ParagraphStyle('WSubj', fontSize=10.5 * s, leading=14 * s, spaceBefore=6 * s,
                                spaceAfter=6 * s, fontName='Helvetica-Bold')
        t_body = ParagraphStyle('WBody', fontSize=10 * s, leading=13.5 * s, spaceAfter=6.5 * s,
                                alignment=TA_JUSTIFY)
        t_sign = ParagraphStyle('WSign', fontSize=10 * s, leading=13.5 * s)
        t_small = ParagraphStyle('WSmall', fontSize=8.5 * s, leading=10.5 * s, spaceAfter=4 * s,
                                 alignment=TA_JUSTIFY, textColor=GREY)
        t_ack = ParagraphStyle('WAck', fontSize=9 * s, leading=12 * s, spaceBefore=3 * s,
                               spaceAfter=5 * s)

        f = []
        img = _logo_image(1.5 * s)
        if img is not None:
            img.hAlign = 'CENTER'
            f.append(img)
            f.append(Spacer(1, 0.06 * inch * s))
        f.append(HRFlowable(width='100%', thickness=1.4, color=GOLD, spaceBefore=2, spaceAfter=8 * s))
        f.append(Paragraph(heading, t_title))
        f.append(Paragraph('Private &amp; Confidential', t_conf))
        f.append(Paragraph(f"<b>Date:</b> {date_str}", t_meta))
        f.append(Spacer(1, 0.04 * inch * s))
        f.append(Paragraph(f"<b>Employee Name:</b> {emp_name}", t_meta))
        f.append(Paragraph(f"<b>Employee Code:</b> {emp_code}", t_meta))
        f.append(Paragraph(f"<b>Designation:</b> {emp_desig or '—'}", t_meta))
        f.append(Paragraph(f"<b>Department:</b> {emp_dept or '—'}", t_meta))
        if ed.get('work_location'):
            f.append(Paragraph(f"<b>Work Location:</b> {_esc(ed['work_location'])}", t_meta))
        if ed.get('reporting_manager'):
            f.append(Paragraph(f"<b>Reporting Manager:</b> {_esc(ed['reporting_manager'])}", t_meta))
        f.append(Paragraph(f"<b>Subject:</b> {subj}", t_subj))
        t_bullet = ParagraphStyle('WBullet', fontSize=10 * s, leading=13.5 * s,
                                  spaceAfter=3 * s, alignment=TA_LEFT,
                                  leftIndent=14 * s, bulletIndent=3 * s)

        f.append(Paragraph(f"Dear {title} {emp_name},", t_body))
        for kind, text in body_blocks:
            if kind == 'bullet':
                f.append(Paragraph(text, t_bullet, bulletText='\u2022'))
            else:
                f.append(Paragraph(text, t_body))
        for p in remark_bits:
            f.append(Paragraph(p, t_body))
        f.append(Spacer(1, 0.06 * inch * s))
        f.append(KeepTogether([
            Paragraph("For <b>APIS India Limited</b>", t_sign),
            (_signature_image(1.3 * s) or Spacer(1, 0.32 * inch * s)),
            Paragraph(f"<b>{signatory}</b>", t_sign),
            Paragraph(f"<b>{signatory_title}</b>", t_sign),
        ]))
        f.append(Spacer(1, 0.08 * inch * s))
        f.append(HRFlowable(width='100%', thickness=0.7, color=colors.grey, spaceAfter=7 * s))
        f.append(Paragraph(ack_line, t_ack))
        f.append(Paragraph(sign_line, t_ack))
        f.append(Paragraph(copy_line, t_small))
        return f

    # ── Auto-fit: shrink until it fits one page (never drop content) ─────────
    avail_w, avail_h = doc.width, doc.height

    def _measure(flows):
        total = 0.0
        for fl in flows:
            content = getattr(fl, '_content', None)  # KeepTogether reports 0 alone
            if content:
                total += _measure(content)
                continue
            try:
                _, h = fl.wrap(avail_w, avail_h)
            except Exception:
                h = 0
            total += h
            st = getattr(fl, 'style', None)
            if st is not None:
                total += getattr(st, 'spaceBefore', 0) + getattr(st, 'spaceAfter', 0)
        return total

    # 0.90 (not a razor-thin 0.96) leaves real margin because _measure()
    # approximates the final layout — same reasoning as the appraisal letters.
    limit = avail_h * 0.90
    scales = (1.0, 0.97, 0.94, 0.91, 0.88, 0.85, 0.82, 0.79, 0.76, 0.73, 0.70,
              0.67, 0.64, 0.61, 0.58, 0.55)
    scale = scales[-1]
    for sc in scales:
        if _measure(build(sc)) <= limit:
            scale = sc
            break

    doc.build(build(scale))
    buffer.seek(0)
    return buffer


def _advisory_email_html(greeting, extra_fields):
    """The Sales Performance Advisory as an email.

    It sends People & Culture's letter itself rather than a covering note,
    because that is how the department sends it -- the PDF is the copy for the
    file, not the only place the words appear. Built from `advisory_blocks`,
    the same list the PDF is built from.
    """
    blocks = advisory_blocks(advisory_values(extra_fields))
    parts = []
    bullets = []

    def flush():
        if bullets:
            items = ''.join(f'<li style="margin:0 0 6px;">{b}</li>' for b in bullets)
            parts.append(f'<ul style="margin:0 0 14px; padding-left:22px;">{items}</ul>')
            bullets.clear()

    for kind, text in blocks:
        if kind == 'bullet':
            bullets.append(text)
        else:
            flush()
            parts.append(f'<p>{text}</p>')
    flush()

    FONT = "font-family: Aptos, Calibri, Arial, sans-serif;"
    return f"""
<html>
<body style="{FONT} font-size: 11pt; line-height: 1.6; color: #222;">
<div style="max-width: 640px; padding: 0 12px;">
    <p>Dear {greeting},</p>

    {''.join(parts)}

    <p>Warm Regards,<br>
    <b>People &amp; Culture Department</b><br>
    APIS India Limited</p>
</div>
</body>
</html>
"""


ADVISORY_SUBJECT = 'Sales Performance Advisory & Expectations Letter'


def advisory_subject(employee_code='', zone=''):
    """'Sales Performance Advisory & Expectations Letter -SL00123 (North)'.

    People & Culture's own format, including the dash with no space after it.
    Either identifier can be missing and the subject still reads properly --
    an empty bracket or a trailing dash in a subject line looks like the mail
    was generated badly, which is the wrong first impression for this letter.
    """
    code = str(employee_code or '').strip()
    z = str(zone or '').strip()
    tail = ' '.join(part for part in (f'-{code}' if code else '',
                                      f'({z})' if z else '') if part)
    return f'{ADVISORY_SUBJECT} {tail}'.strip()


def send_warning_letter_email(employee_email, employee_name, pdf_buffer, heading,
                              warning_letter_id=None, connection=None, filename=None,
                              cc=None, warning_type='', salutation='', extra_fields=None,
                              employee_code=''):
    """Email the warning letter PDF.

    From = the HR account (WARNING_LETTER_/OFFER_LETTER_ email settings), To =
    the employee, Cc = `cc` (list of addresses — typically the reporting
    manager, HOD and People & Culture, who need a record of the warning).

    Deliberately terse and neutral compared with the celebratory appraisal
    email — this is a disciplinary communication. Pass a shared `connection`
    when sending in bulk so one SMTP session serves the whole batch."""
    from django.core.mail import EmailMessage
    from django.conf import settings
    from html import escape as _hesc

    safe_name = _hesc(employee_name or 'Employee')
    safe_heading = _hesc(heading or 'Warning Letter')
    # The advisory carries People & Culture's own subject, naming the person's
    # code and zone. It is not a disciplinary notice and must not arrive
    # wearing the "Private & Confidential" subject the warnings use.
    if warning_type == 'sales_advisory':
        subject = advisory_subject(employee_code, (extra_fields or {}).get('zone'))
    else:
        subject = f"APIS India — {safe_heading} (Private & Confidential)"

    # "Dear Mr Saurabh Awasthi," — the title is dropped rather than guessed
    # when nobody supplied one. A guessed title is wrong in writing, from the
    # company, in a letter about somebody's performance.
    title = (salutation or '').strip()
    if title.lower() in ('mr./ms.', 'mr/ms', ''):
        title = ''
    greeting = _hesc(f"{title} {employee_name}".strip()) if title else safe_name

    FONT = "font-family: Aptos, Calibri, Arial, sans-serif;"
    body = _advisory_email_html(greeting, extra_fields) if warning_type == 'sales_advisory' else f"""
<html>
<body style="{FONT} font-size: 11pt; line-height: 1.6; color: #222;">
<div style="max-width: 640px; padding: 0 12px;">
    <p>Dear {greeting},</p>

    <p>Please find attached a communication from the People &amp; Culture department of
    <b>APIS INDIA LIMITED</b> regarding <b>{safe_heading}</b>.</p>

    <p>You are requested to go through the attached letter carefully and acknowledge receipt of the
    same. Should you wish to submit any explanation or clarification, please respond within the
    timeline mentioned in the letter.</p>

    <p>This communication is <b>strictly private and confidential</b> and is intended solely for the
    addressee.</p>

    <p>Regards,<br>
    <b>People &amp; Culture</b><br>
    APIS India Limited</p>

    <p style="font-size: 9pt; color: #777;">This is a system-generated email. For any clarification,
    please contact the People &amp; Culture department.</p>
</div>
</body>
</html>
"""
    from_email = (getattr(settings, 'WARNING_LETTER_EMAIL_HOST_USER', None)
                  or getattr(settings, 'OFFER_LETTER_EMAIL_HOST_USER', None)
                  or settings.EMAIL_HOST_USER)
    # Drop blanks and anything identical to the To address — a duplicate Cc
    # delivers the employee two copies of their own warning letter.
    cc_clean = [e.strip() for e in (cc or []) if e and e.strip()
                and e.strip().lower() != str(employee_email or '').strip().lower()]
    msg = EmailMessage(subject=subject, body=body, from_email=from_email,
                       to=[employee_email], cc=cc_clean or None, connection=connection)
    msg.content_subtype = 'html'
    pdf_buffer.seek(0)
    msg.attach(filename or f"Warning_Letter_{(employee_name or 'employee').replace(' ', '_')}.pdf",
               pdf_buffer.read(), 'application/pdf')
    msg.send(fail_silently=False)
    return True
