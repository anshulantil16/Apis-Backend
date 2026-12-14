"""Welcome Aboard announcements — fourth Letters Generator component.

Shaped differently from the other three on purpose. There is no Excel upload
and no background batch, because new joiners arrive one or two at a time and
the form carries a photograph, which does not travel in a spreadsheet. What
there is instead:

    POST   welcome/preview/      render the poster WITHOUT saving anything
    POST   welcome/             create + render, optionally circulate
    POST   welcome/<id>/send/   circulate (or re-circulate) a saved one
    GET    welcome/<id>/pdf/    download
    GET    welcome/history/     everything announced so far
    GET    welcome/recipients/  who the announcement can go to
    GET    welcome/options/      the fixed department list the form offers

The preview endpoint is the one that matters for usability: the poster is a
piece of artwork with somebody's photograph on it, and nobody should have to
commit a row to the database to find out that the picture is sideways.
"""
import re

from django.utils import timezone
from rest_framework.parsers import MultiPartParser, FormParser, JSONParser
from rest_framework.response import Response

from accounts.auth import SessionRequiredAPIView, current_session

from ..models import WelcomeAboard
from ..welcome_aboard import DEPARTMENTS, canonical_department
from .common import _clip_to_field

MAX_PHOTO_BYTES = 6 * 1024 * 1024


def _parse_date(v, default=None):
    from datetime import date as _d, datetime as _dt
    if v is None or str(v).strip() == '':
        return default
    if isinstance(v, _dt):
        return v.date()
    if isinstance(v, _d):
        return v
    try:
        from dateutil import parser as _p
        return _p.parse(str(v).strip(), dayfirst=True).date()
    except Exception:
        return default


def _split_emails(raw):
    """Free-text recipients box -> clean, de-duplicated address list."""
    raw = str(raw or '').replace(';', ',').replace('\n', ',').replace(' ', ',')
    out, seen = [], set()
    for e in raw.split(','):
        e = e.strip()
        if e and '@' in e and e.lower() not in seen:
            seen.add(e.lower())
            out.append(e)
    return out


def _fields_from_request(d):
    """The poster's fields out of request.data, clipped to the column widths.

    Clipped rather than rejected for the same reason the other letters clip:
    an over-long paste from a CV should trim, not lose the announcement.
    """
    g = lambda k: str(d.get(k) or '').strip()          # noqa: E731
    return dict(
        employee_code=_clip_to_field(WelcomeAboard, 'employee_code', g('employee_code')),
        employee_name=_clip_to_field(WelcomeAboard, 'employee_name', g('employee_name')),
        salutation=_clip_to_field(WelcomeAboard, 'salutation', g('salutation') or 'Mr.'),
        designation=_clip_to_field(WelcomeAboard, 'designation', g('designation')),
        department=_clip_to_field(WelcomeAboard, 'department',
                                  canonical_department(g('department'))),
        location=_clip_to_field(WelcomeAboard, 'location', g('location')),
        reports_to=_clip_to_field(WelcomeAboard, 'reports_to', g('reports_to')),
        effective_date=_parse_date(d.get('effective_date')),
        letter_date=_parse_date(d.get('letter_date'), timezone.localdate()),
        qualification=_clip_to_field(WelcomeAboard, 'qualification', g('qualification')),
        institute=_clip_to_field(WelcomeAboard, 'institute', g('institute')),
        experience_years=_clip_to_field(WelcomeAboard, 'experience_years', g('experience_years')),
        experience_areas=g('experience_areas'),
        previous_companies=g('previous_companies'),
        last_domain=_clip_to_field(WelcomeAboard, 'last_domain', g('last_domain')),
        last_company=_clip_to_field(WelcomeAboard, 'last_company', g('last_company')),
        last_role=_clip_to_field(WelcomeAboard, 'last_role', g('last_role')),
        email=_clip_to_field(WelcomeAboard, 'email', g('email')),
        mobile=_clip_to_field(WelcomeAboard, 'mobile', g('mobile')),
        hr_buddy=_clip_to_field(WelcomeAboard, 'hr_buddy', g('hr_buddy')),
        custom_body=g('custom_body'),
    )


def _photo_bytes(request, row=None):
    """The uploaded photograph, or the one already saved on `row`.

    Returns None rather than raising when there is no usable image — the
    poster draws an empty frame and the announcement still goes out.
    """
    f = request.FILES.get('photo') if hasattr(request, 'FILES') else None
    if f is not None:
        if f.size > MAX_PHOTO_BYTES:
            raise ValueError(f'Photo is too large ({f.size // 1024} KB). '
                             f'Keep it under {MAX_PHOTO_BYTES // (1024 * 1024)} MB.')
        f.seek(0)
        data = f.read()
        f.seek(0)
        return data
    if row is not None and row.photo:
        try:
            with row.photo.open('rb') as fh:
                return fh.read()
        except Exception:
            return None
    return None


def _caller_email(request):
    """Who is making the announcement, for the history row. Blank when the
    session cannot be read — attribution is worth recording, never worth
    losing the announcement over."""
    s = current_session(request)
    return (s.user.email or '') if s and s.user else ''


def _welcome_filename(w):
    safe = re.sub(r'[^A-Za-z0-9_-]', '_', str(w.employee_name or w.id))[:50] or str(w.id)
    d = w.letter_date.strftime('%Y-%m-%d') if w.letter_date else 'undated'
    return f"Welcome Aboard - {safe} {d}.pdf"


def _mail_connection():
    """The People & Culture SMTP account — the same one the letters use, never
    the PMS OTP account."""
    from django.conf import settings
    from django.core.mail import get_connection
    return get_connection(
        host=settings.EMAIL_HOST, port=settings.EMAIL_PORT,
        username=getattr(settings, 'OFFER_LETTER_EMAIL_HOST_USER', None) or settings.EMAIL_HOST_USER,
        password=getattr(settings, 'OFFER_LETTER_EMAIL_HOST_PASSWORD', None) or settings.EMAIL_HOST_PASSWORD,
        use_tls=settings.EMAIL_USE_TLS, timeout=60,
    )


def _render(row_dict, photo):
    from ..welcome_aboard import generate_welcome_aboard_pdf
    return generate_welcome_aboard_pdf(row_dict, photo_bytes=photo)


def _store_pdf(w, pdf_bytes):
    from django.core.files.base import ContentFile
    safe = re.sub(r'[^A-Za-z0-9_.-]', '_', str(w.employee_name or w.id))[:40] or str(w.id)
    w.pdf_file.save(f'welcome_{safe}_{w.id}.pdf', ContentFile(pdf_bytes), save=True)


# ══════════════════════════════════════════════════════════════════════════

class WelcomeAboardPreviewView(SessionRequiredAPIView):
    """Render the poster from the form as it stands, saving nothing.

    Returns the PDF itself so the browser can show it in an <iframe>. Nothing
    is written, so a half-filled form costs a render and no history row.
    """
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    def post(self, request):
        from django.http import FileResponse
        fields = _fields_from_request(request.data)
        if not fields['employee_name']:
            return Response({'error': 'Employee name is required.'}, status=400)
        try:
            photo = _photo_bytes(request)
        except ValueError as e:
            return Response({'error': str(e)}, status=400)
        pdf = _render(fields, photo)
        return FileResponse(pdf, content_type='application/pdf',
                            filename='welcome-aboard-preview.pdf')


class WelcomeAboardCreateView(SessionRequiredAPIView):
    """Save one announcement, render its PDF, and optionally circulate it."""
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    def post(self, request):
        d = request.data
        fields = _fields_from_request(d)
        if not fields['employee_name']:
            return Response({'error': 'Employee name is required.'}, status=400)
        if not fields['designation']:
            return Response({'error': 'Designation is required — it is the poster\'s headline.'},
                            status=400)

        send = str(d.get('send_email', 'false')).lower() == 'true'
        recipients = _split_emails(d.get('recipients'))
        if send and not recipients:
            return Response({'error': 'Add at least one recipient, or save without sending.'},
                            status=400)
        try:
            photo = _photo_bytes(request)
        except ValueError as e:
            return Response({'error': str(e)}, status=400)

        w = WelcomeAboard.objects.create(
            created_by=_caller_email(request),
            recipients=', '.join(recipients), recipient_count=0,
            status='pending', **fields)
        if request.FILES.get('photo'):
            w.photo = request.FILES['photo']
            w.save(update_fields=['photo'])

        try:
            _store_pdf(w, _render(w.as_dict(), photo).getvalue())
            w.status = 'generated'
            w.save(update_fields=['status'])
        except Exception as e:
            w.status, w.error_message = 'failed', str(e)[:500]
            w.save(update_fields=['status', 'error_message'])
            return Response({'error': f'Could not render the announcement: {e}',
                             'id': w.id}, status=500)

        sent = 0
        if send:
            sent, err = _circulate(w, recipients, photo)
            if err:
                return Response({'id': w.id, 'status': w.status, 'sent': 0,
                                 'pdf_url': f'/api/pms/welcome/{w.id}/pdf/',
                                 'error': err}, status=502)
        return Response({'id': w.id, 'status': w.status, 'sent': sent,
                         'pdf_url': f'/api/pms/welcome/{w.id}/pdf/'})


def _circulate(w, recipients, photo):
    """Send one saved announcement. Returns (count, error_message).

    Never raises: a mail server that is down must leave the announcement
    saved and re-sendable, not lose it.
    """
    from ..welcome_aboard import send_welcome_aboard_email
    try:
        conn = _mail_connection()
        conn.open()
        try:
            pdf = w.pdf_file.open('rb')
            try:
                import io as _io
                buf = _io.BytesIO(pdf.read())
            finally:
                pdf.close()
            count = send_welcome_aboard_email(recipients, w.as_dict(), buf,
                                              photo_bytes=photo, connection=conn)
        finally:
            try:
                conn.close()
            except Exception:
                pass
    except Exception as e:
        w.status, w.error_message = 'failed', str(e)[:500]
        w.save(update_fields=['status', 'error_message'])
        return 0, str(e)
    w.status = 'sent'
    w.email_sent = True
    w.email_sent_at = timezone.now()
    w.recipients = ', '.join(recipients)
    w.recipient_count = count
    w.error_message = ''
    w.save(update_fields=['status', 'email_sent', 'email_sent_at', 'recipients',
                          'recipient_count', 'error_message'])
    return count, ''


class WelcomeAboardSendView(SessionRequiredAPIView):
    """Circulate — or re-circulate — an announcement that is already saved."""

    def post(self, request, welcome_id):
        try:
            w = WelcomeAboard.objects.get(id=welcome_id)
        except WelcomeAboard.DoesNotExist:
            return Response({'error': 'Not found'}, status=404)
        recipients = _split_emails(request.data.get('recipients')) or w.recipient_list
        if not recipients:
            return Response({'error': 'No recipients.'}, status=400)
        if not w.pdf_file:
            try:
                _store_pdf(w, _render(w.as_dict(), _photo_bytes(request, w)).getvalue())
            except Exception as e:
                return Response({'error': f'Could not render the announcement: {e}'}, status=500)
        count, err = _circulate(w, recipients, _photo_bytes(request, w))
        if err:
            return Response({'error': err, 'sent': 0}, status=502)
        return Response({'sent': count, 'status': w.status})


class WelcomeAboardPDFView(SessionRequiredAPIView):
    """Download a saved announcement."""

    def get(self, request, welcome_id):
        from django.http import FileResponse
        try:
            w = WelcomeAboard.objects.get(id=welcome_id)
        except WelcomeAboard.DoesNotExist:
            return Response({'error': 'Not found'}, status=404)
        if not w.pdf_file:
            return Response({'error': 'No PDF generated for this announcement'}, status=404)
        return FileResponse(w.pdf_file.open('rb'), content_type='application/pdf',
                            filename=_welcome_filename(w))


class WelcomeAboardHistoryView(SessionRequiredAPIView):
    """Every announcement made, newest first.

    Shares the `summary` shape the other three letter types return, because
    the Letters Generator hub reads all four the same way.
    """

    def get(self, request):
        from django.db.models import Q
        qs = WelcomeAboard.objects.all()
        search = (request.query_params.get('search') or '').strip()
        if search:
            qs = qs.filter(Q(employee_name__icontains=search) |
                           Q(employee_code__icontains=search) |
                           Q(department__icontains=search) |
                           Q(designation__icontains=search))
        status_filter = (request.query_params.get('status') or '').strip()
        if status_filter:
            qs = qs.filter(status=status_filter)

        total = qs.count()
        try:
            limit = max(1, min(500, int(request.query_params.get('limit', 100))))
        except (TypeError, ValueError):
            limit = 100
        try:
            offset = max(0, int(request.query_params.get('offset', 0)))
        except (TypeError, ValueError):
            offset = 0

        results = [{
            'id': w.id, 'employee_code': w.employee_code, 'name': w.employee_name,
            'salutation': w.salutation, 'designation': w.designation,
            'department': w.department, 'location': w.location,
            'letter_date': w.letter_date.isoformat() if w.letter_date else None,
            'effective_date': w.effective_date.isoformat() if w.effective_date else None,
            'status': w.status, 'email_sent': w.email_sent,
            'email_sent_at': w.email_sent_at.isoformat() if w.email_sent_at else None,
            'recipient_count': w.recipient_count,
            'error': w.error_message,
            'created_by': w.created_by, 'created_at': w.created_at.isoformat(),
            'photo_url': w.photo.url if w.photo else None,
            'pdf_url': f'/api/pms/welcome/{w.id}/pdf/' if w.pdf_file else None,
        } for w in qs[offset:offset + limit]]

        return Response({
            'results': results, 'total': total,
            'summary': {
                'total': total,
                'sent': qs.filter(status='sent').count(),
                'failed': qs.filter(status='failed').count(),
                'pending': qs.exclude(status__in=('sent', 'failed')).count(),
            },
        })


class WelcomeAboardRecipientsView(SessionRequiredAPIView):
    """Who an announcement can go to: everyone in the portal directory.

    Returned as a list the sender picks from rather than a "send to everyone"
    switch. A company-wide mail is not a thing to fire by accident, and the
    count in front of somebody before they press send is the only check that
    reliably works.
    """

    def get(self, request):
        from accounts.models import PortalUser
        q = (request.query_params.get('search') or '').strip()
        qs = PortalUser.objects.filter(is_active=True).exclude(email='')
        if q:
            from django.db.models import Q
            qs = qs.filter(Q(name__icontains=q) | Q(email__icontains=q) |
                           Q(department__icontains=q))
        dept = (request.query_params.get('department') or '').strip()
        if dept:
            qs = qs.filter(department__iexact=dept)
        rows = list(qs.order_by('name').values('name', 'email', 'department')[:1500])
        # The department list is always the WHOLE directory's, never the
        # filtered queryset's: a filter that narrowed the list must not also
        # remove the way back out of it.
        depts = sorted(PortalUser.objects.filter(is_active=True).exclude(department='')
                       .values_list('department', flat=True).distinct())
        return Response({'results': rows, 'count': len(rows), 'departments': depts})


class WelcomeAboardOptionsView(SessionRequiredAPIView):
    """The fixed lists the form offers. Served rather than duplicated in the
    frontend so the department list has exactly one definition."""

    def get(self, request):
        return Response({'departments': DEPARTMENTS})


class WelcomeAboardFromCtcView(SessionRequiredAPIView):
    """Candidates already costed in the CTC Calculator, as poster fields.

    Half the form is a retype of something the portal already knows: a person
    whose CTC was worked out has a name, a designation, a department, a work
    location and a joining date on file. Typing them a second time is how the
    announcement ends up saying something different from the offer.

    Only those fields come back — never the CTC, the cadre, the grade or any
    part of the break-up. This endpoint exists to fill an announcement, and an
    announcement that has read somebody's salary is one leak away from
    publishing it.
    """

    def get(self, request):
        from django.db.models import Q
        from ctc.models import CtcCandidate

        q = (request.query_params.get('search') or '').strip()
        qs = CtcCandidate.objects.all().order_by('-id')
        if q:
            qs = qs.filter(Q(candidate_name__icontains=q) |
                           Q(employee_code__icontains=q) |
                           Q(designation__icontains=q) |
                           Q(department__icontains=q))
        rows = [{
            'id': c.id,
            'employee_code': c.employee_code,
            'employee_name': c.candidate_name,
            'designation': c.designation,
            'department': canonical_department(c.department),
            'location': c.work_location,
            'effective_date': c.date_of_joining.isoformat() if c.date_of_joining else '',
        } for c in qs[:60]]
        return Response({'results': rows, 'count': len(rows)})
