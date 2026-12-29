"""My ID card - the signed-in person's own card, front and back.

  GET    /api/idcard/me/        the details the card is drawn from
  PATCH  /api/idcard/me/        {bloodGroup, emergencyMobile, mobile}
  POST   /api/idcard/me/photo/  multipart "photo": a passport-size photo
  DELETE /api/idcard/me/photo/

The Identity Cards tool (AppKey.IDENTITY_CARDS, superadmin or granted):
  GET    /api/idcard/all/?from=&to=&q=   every COMPLETE card (photo, blood group,
                                         emergency no., mobile), thumbnails
  GET    /api/idcard/all/download/       the same cards as .xlsx
  GET    /api/idcard/people/<id>/                     one person's card, full photo
  PATCH  /api/idcard/people/<id>/                     HR fills in / corrects the details
  POST   /api/idcard/people/<id>/photo/               HR adds the photo (DELETE removes)
  GET    /api/idcard/directory/?q=                    employees to make a card for

Only ever the caller's OWN card: the person comes from the session and no
endpoint takes an employee code. Not behind an AppKey - like Wishes, a
person's own card is not a tool somebody is granted.

Name, code, department, designation and joining date come from the
directory (HRMS), read-only here like My Profile. Blood group and an
emergency number are not in what HRMS gives us, so the person adds them;
blood group falls back to HRMS's BloodGroup where a sync has brought one.
"""
import base64
import io
import re
from datetime import date, timedelta

from django.core.cache import cache
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework.response import Response

from accounts.auth import SessionRequiredAPIView, require_app, require_user
from accounts.models import AppKey
from accounts.moderation import log_activity
from config.tz import ist_day_start

from .models import IdCardDetails

BLOOD_GROUPS = ['A+', 'A-', 'B+', 'B-', 'AB+', 'AB-', 'O+', 'O-']
MAX_UPLOAD = 8 * 1024 * 1024          # bytes a phone photo may be before it is refused
PHOTO_SIZE = (420, 540)               # 35 x 45 mm passport ratio, plenty for a printed card
PHONE_RE = re.compile(r'^\+?\d{8,15}$')


def _blood(value):
    """'b +ve', 'B Positive', 'b+' -> 'B+'; anything unreadable -> ''."""
    v = (value or '').upper().replace(' ', '')
    v = v.replace('POSITIVE', '+').replace('NEGATIVE', '-').replace('VE', '')
    v = v.replace('(', '').replace(')', '')
    return v if v in BLOOD_GROUPS else ''


def _phone(value):
    v = re.sub(r'[\s\-()]', '', value or '')
    return v


def _details(user):
    return IdCardDetails.objects.filter(user=user).first()


def card(user):
    d = _details(user)
    hrms_blood = _blood((user.hrms_raw or {}).get('BloodGroup'))
    blood = (d.blood_group if d else '') or hrms_blood
    mobile = (d.mobile if d else '') or user.office_mobile
    photo = None
    if d and d.photo:
        photo = 'data:image/jpeg;base64,' + base64.b64encode(bytes(d.photo)).decode()
    return {
        'name': user.name, 'employeeCode': user.employee_code,
        'department': user.department, 'designation': user.designation,
        'dateOfJoining': user.date_of_joining.isoformat() if user.date_of_joining else None,
        'bloodGroup': blood,
        'bloodGroupSource': 'self' if d and d.blood_group else ('hrms' if hrms_blood else ''),
        'mobile': mobile,
        'mobileSource': 'self' if d and d.mobile else ('hrms' if user.office_mobile else ''),
        'officeMobile': user.office_mobile,
        'emergencyMobile': d.emergency_mobile if d else '',
        'photo': photo,
        'photoUpdatedAt': d.photo_updated_at.isoformat() if d and d.photo_updated_at else None,
        'bloodGroups': BLOOD_GROUPS,
    }


def passport_jpeg(data):
    """Bytes of any common image -> a 420x540 JPEG, centre-cropped to the
    passport ratio and turned upright by its EXIF (phones save photos on their
    side and rely on that tag). Raises ValueError for anything that is not an
    image."""
    from PIL import Image, ImageOps, UnidentifiedImageError
    try:
        img = Image.open(io.BytesIO(data))
        img.load()
    except (UnidentifiedImageError, OSError) as e:
        raise ValueError('That file is not a photo we can read. Please choose a JPG or PNG.') from e
    img = ImageOps.exif_transpose(img).convert('RGB')
    img = ImageOps.fit(img, PHOTO_SIZE, Image.LANCZOS, centering=(0.5, 0.4))
    out = io.BytesIO()
    img.save(out, 'JPEG', quality=86, optimize=True)
    return out.getvalue()


def save_details(user, body):
    """Blood group / emergency number / mobile onto user's card. Returns an
    error Response, or None once saved. Shared by the employee's own card
    and HR's editor so both keep the same rules."""
    d, _ = IdCardDetails.objects.get_or_create(user=user)
    if 'bloodGroup' in body:
        raw = str(body.get('bloodGroup') or '')
        if raw and raw not in BLOOD_GROUPS:
            return Response({'error': 'Pick a blood group from the list.'}, status=400)
        d.blood_group = raw
    for key, field, label in (('emergencyMobile', 'emergency_mobile', 'Emergency number'),
                              ('mobile', 'mobile', 'Mobile number')):
        if key in body:
            v = _phone(str(body.get(key) or ''))
            if v and not PHONE_RE.match(v):
                return Response({'error': f'{label} should be 8 to 15 digits.'}, status=400)
            setattr(d, field, v)
    d.save()
    return None


def save_photo(user, f):
    """An uploaded photo onto user's card, as the passport JPEG. Returns an
    error Response, or None once saved."""
    if not f:
        return Response({'error': 'Choose a photo to upload.'}, status=400)
    if f.size > MAX_UPLOAD:
        return Response({'error': 'That photo is over 8 MB. Please choose a smaller one.'}, status=400)
    try:
        jpeg = passport_jpeg(f.read())
    except ValueError as e:
        return Response({'error': str(e)}, status=400)
    d, _ = IdCardDetails.objects.get_or_create(user=user)
    d.photo = jpeg
    d.photo_updated_at = timezone.now()
    d.save()
    return None


def clear_photo(user):
    d = _details(user)
    if d:
        d.photo = None
        d.photo_updated_at = None
        d.save()


class MyIdCardView(SessionRequiredAPIView):
    def get(self, request):
        user, err = require_user(request)
        if err:
            return err
        return Response(card(user))

    def patch(self, request):
        user, err = require_user(request)
        if err:
            return err
        return save_details(user, request.data or {}) or Response(card(user))


class MyIdCardPhotoView(SessionRequiredAPIView):
    def post(self, request):
        user, err = require_user(request)
        if err:
            return err
        return save_photo(user, request.FILES.get('photo')) or Response(card(user))

    def delete(self, request):
        user, err = require_user(request)
        if err:
            return err
        clear_photo(user)
        return Response(card(user))


# ── The Identity Cards tool: everybody's saved card ─────────────────────────

LIST_LIMIT = 1000
THUMB_SIZE = (84, 108)


def _thumb(d):
    """A small JPEG of the photo for the list, cached per photo version - the
    full photos for a whole company would be tens of megabytes in one answer."""
    if not d.photo:
        return None
    stamp = int(d.photo_updated_at.timestamp()) if d.photo_updated_at else 0
    key = f'idcard:thumb:{d.pk}:{stamp}'
    hit = cache.get(key)
    if hit:
        return hit
    from PIL import Image
    img = Image.open(io.BytesIO(bytes(d.photo))).convert('RGB')
    img.thumbnail(THUMB_SIZE)
    out = io.BytesIO()
    img.save(out, 'JPEG', quality=80)
    uri = 'data:image/jpeg;base64,' + base64.b64encode(out.getvalue()).decode()
    cache.set(key, uri, timeout=30 * 24 * 3600)
    return uri


def _day(value):
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


def complete(d):
    """A card the tool may list: photo, blood group, emergency number and
    mobile all there - as they print on the card, so a blood group from HRMS
    or the HRMS work number counts. Anything less is not ready to print."""
    u = d.user
    return bool(d.photo and d.emergency_mobile
                and (d.blood_group or _blood((u.hrms_raw or {}).get('BloodGroup')))
                and (d.mobile or u.office_mobile))


def _filtered(q):
    """The COMPLETE cards matching ?from=&to=&q=, newest first, and how many
    in the same range are not complete yet (counted, never listed). One
    function for the list and its download, so the file holds exactly what
    the screen shows."""
    qs = IdCardDetails.objects.select_related('user').order_by('-updated_at')
    # Dates are the day the card was last saved (photo or details), as a
    # datetime range against IST midnights - never __date, which counts
    # zero on the MySQL servers (CLAUDE.md, "Never ask the database what
    # day it is").
    start, end = _day(q.get('from')), _day(q.get('to'))
    if start:
        qs = qs.filter(updated_at__gte=ist_day_start(start))
    if end:
        qs = qs.filter(updated_at__lt=ist_day_start(end + timedelta(days=1)))
    if q.get('q'):
        t = q['q'].strip()
        qs = qs.filter(Q(user__name__icontains=t) | Q(user__employee_code__icontains=t)
                       | Q(user__department__icontains=t) | Q(user__designation__icontains=t))
    ready, waiting = [], 0
    for d in qs:
        if complete(d):
            ready.append(d)
        else:
            waiting += 1
    return ready, waiting, start, end


class AllIdCardsView(SessionRequiredAPIView):
    def get(self, request):
        user, err = require_app(request, AppKey.IDENTITY_CARDS)
        if err:
            return err
        ready, waiting, _start, _end = _filtered(request.query_params)

        rows = []
        total = len(ready)
        for d in ready:
            u = d.user
            blood = d.blood_group or _blood((u.hrms_raw or {}).get('BloodGroup'))
            if len(rows) >= LIST_LIMIT:
                continue
            rows.append({
                'id': u.pk, 'name': u.name, 'employeeCode': u.employee_code,
                'department': u.department, 'designation': u.designation, 'location': u.location,
                'dateOfJoining': u.date_of_joining.isoformat() if u.date_of_joining else None,
                'bloodGroup': blood, 'mobile': d.mobile or u.office_mobile, 'emergencyMobile': d.emergency_mobile,
                'thumb': _thumb(d), 'hasPhoto': bool(d.photo),
                'photoUpdatedAt': d.photo_updated_at.isoformat() if d.photo_updated_at else None,
                'updatedAt': d.updated_at.isoformat(),
            })
        first = IdCardDetails.objects.order_by('updated_at').values_list('updated_at', flat=True).first()
        return Response({
            'rows': rows, 'limited': total > LIST_LIMIT,
            'counts': {'cards': total, 'incomplete': waiting},
            'firstDay': timezone.localtime(first).date().isoformat() if first else None,
            'today': timezone.localdate().isoformat(),
            'canReset': bool(user.is_superadmin),
        })


RESET_WORD = 'RESET'


class IdCardsResetView(SessionRequiredAPIView):
    """POST /api/idcard/reset/ {"confirm": "RESET"} - delete EVERY saved ID
    card (photo, blood group, numbers), complete or not, so everybody starts
    again. Super admin only. Directory data (name, code, DOJ...) is not
    touched. Cannot be undone; the counts go to the activity log."""

    def post(self, request):
        user, err = require_app(request, AppKey.IDENTITY_CARDS)
        if err:
            return err
        if not user.is_superadmin:
            return Response({'error': 'Only a super admin can reset the identity cards.'}, status=403)
        if str(request.data.get('confirm') or '').strip().upper() != RESET_WORD:
            return Response({'error': f'Type {RESET_WORD} to confirm.'}, status=400)
        with transaction.atomic():
            qs = IdCardDetails.objects.all()
            cards = qs.count()
            photos = qs.exclude(photo__isnull=True).exclude(photo=b'').count()
            qs.delete()
        log_activity(user, 'deleted', user, summary=f'Identity cards reset: {cards} cards, {photos} photos removed',
                     detail={'cards': cards, 'photos': photos}, request=request)
        return Response({'removed': {'cards': cards, 'photos': photos}})


def _dmy(d):
    return d.strftime('%d-%m-%Y') if d else ''


def workbook(qs, start, end, filters):
    """An .xlsx of the cards in qs: one row each, with the photo in the
    first column. Every matching card, not capped like the screen list."""
    import openpyxl
    from openpyxl.drawing.image import Image as XlImage
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = 'Identity Cards'
    if start or end:
        span = f'{_dmy(start) or "the first card"} to {_dmy(end) or "today"}'
    else:
        span = 'all time'
    ws['A1'] = 'APIS India - Identity Cards'
    ws['A1'].font = Font(bold=True, size=14, color='92400E')
    ws['A2'] = f'Cards saved {span}' + (f' · {filters}' if filters else '') + \
        f' · downloaded {timezone.localtime().strftime("%d-%m-%Y %H:%M")}'
    ws['A2'].font = Font(italic=True, color='64748B')

    head = ['Photo', 'Name', 'Employee code', 'Department', 'Designation', 'Location',
            'Date of joining', 'Blood group', 'Mobile', 'Emergency no.', 'Photo added on', 'Last saved']
    widths = [12, 26, 15, 24, 26, 16, 15, 12, 15, 15, 18, 18]
    hr = 4
    fill = PatternFill('solid', fgColor='FDE68A')
    for i, (h, w) in enumerate(zip(head, widths), start=1):
        c = ws.cell(row=hr, column=i, value=h)
        c.font = Font(bold=True, color='78350F')
        c.fill = fill
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.freeze_panes = ws.cell(row=hr + 1, column=1)

    local = lambda dt: timezone.localtime(dt).strftime('%d-%m-%Y %H:%M') if dt else ''
    n = 0
    for n, d in enumerate(qs, start=1):
        u = d.user
        r = hr + n
        values = [
            '', u.name, u.employee_code, u.department, u.designation,
            u.location, _dmy(u.date_of_joining),
            d.blood_group or _blood((u.hrms_raw or {}).get('BloodGroup')),
            d.mobile or u.office_mobile, d.emergency_mobile,
            local(d.photo_updated_at), local(d.updated_at),
        ]
        for i, v in enumerate(values, start=1):
            c = ws.cell(row=r, column=i, value=v)
            c.alignment = Alignment(vertical='center')
        if d.photo:
            from PIL import Image
            img = Image.open(io.BytesIO(bytes(d.photo))).convert('RGB')
            img.thumbnail(THUMB_SIZE)
            buf = io.BytesIO()
            img.save(buf, 'PNG')
            buf.seek(0)
            pic = XlImage(buf)
            pic.width, pic.height = 60, 77
            ws.add_image(pic, f'A{r}')
            ws.row_dimensions[r].height = 62
    if not n:
        ws.cell(row=hr + 1, column=2, value='No cards were saved in this period.')
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue(), n


class IdCardsDownloadView(SessionRequiredAPIView):
    """GET /api/idcard/all/download/ - the same filters as all/, as .xlsx."""

    def get(self, request):
        _user, err = require_app(request, AppKey.IDENTITY_CARDS)
        if err:
            return err
        q = request.query_params
        qs, _waiting, start, end = _filtered(q)
        words = ['complete cards only']
        if q.get('q'):
            words.append(f'search "{q["q"].strip()}"')
        data, _n = workbook(qs, start, end, ', '.join(words))
        from django.http import HttpResponse
        if start or end:
            tag = f'{_dmy(start) or "start"}_to_{_dmy(end) or _dmy(timezone.localdate())}'
        else:
            tag = 'all-time'
        resp = HttpResponse(
            data, content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        resp['Content-Disposition'] = f'attachment; filename="Identity-Cards_{tag}.xlsx"'
        resp['Access-Control-Expose-Headers'] = 'Content-Disposition'
        return resp


def _person_or_404(pk, active_only=False):
    from accounts.models import PortalUser
    qs = PortalUser.objects.filter(pk=pk)
    if active_only:
        qs = qs.filter(is_active=True)
    return qs.first()


class PersonIdCardView(SessionRequiredAPIView):
    """One person's card. GET to view; PATCH lets HR (the Identity Cards
    grant) fill in or correct the details for somebody - same rules as the
    employee's own card."""

    def get(self, request, pk):
        _user, err = require_app(request, AppKey.IDENTITY_CARDS)
        if err:
            return err
        person = _person_or_404(pk)
        if not person:
            return Response({'error': 'No such person.'}, status=404)
        return Response(card(person))

    def patch(self, request, pk):
        _user, err = require_app(request, AppKey.IDENTITY_CARDS)
        if err:
            return err
        person = _person_or_404(pk, active_only=True)
        if not person:
            return Response({'error': 'That person is not on the directory.'}, status=404)
        return save_details(person, request.data or {}) or Response(card(person))


class PersonIdCardPhotoView(SessionRequiredAPIView):
    """HR adds or removes the photo on somebody's card."""

    def post(self, request, pk):
        _user, err = require_app(request, AppKey.IDENTITY_CARDS)
        if err:
            return err
        person = _person_or_404(pk, active_only=True)
        if not person:
            return Response({'error': 'That person is not on the directory.'}, status=404)
        return save_photo(person, request.FILES.get('photo')) or Response(card(person))

    def delete(self, request, pk):
        _user, err = require_app(request, AppKey.IDENTITY_CARDS)
        if err:
            return err
        person = _person_or_404(pk, active_only=True)
        if not person:
            return Response({'error': 'That person is not on the directory.'}, status=404)
        clear_photo(person)
        return Response(card(person))


class DirectorySearchView(SessionRequiredAPIView):
    """GET /api/idcard/directory/?q= - employees HR can make a card for,
    with whether each already has one started and whether it is complete."""

    def get(self, request):
        _user, err = require_app(request, AppKey.IDENTITY_CARDS)
        if err:
            return err
        from accounts.models import PortalUser
        q = (request.query_params.get('q') or '').strip()
        if len(q) < 2:
            return Response([])
        people = list(PortalUser.objects.filter(is_active=True)
                      .filter(Q(name__icontains=q) | Q(employee_code__icontains=q)
                              | Q(department__icontains=q) | Q(designation__icontains=q))
                      .select_related('id_card').order_by('name')[:20])
        out = []
        for u in people:
            d = getattr(u, 'id_card', None)
            out.append({'id': u.pk, 'name': u.name, 'employeeCode': u.employee_code,
                        'department': u.department, 'designation': u.designation,
                        'card': 'none' if d is None else ('complete' if complete(d) else 'started')})
        return Response(out)
