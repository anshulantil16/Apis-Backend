"""My ID card - the signed-in person's own card, front and back.

  GET    /api/idcard/me/        the details the card is drawn from
  PATCH  /api/idcard/me/        {bloodGroup, emergencyMobile, mobile}
  POST   /api/idcard/me/photo/  multipart "photo": a passport-size photo
  DELETE /api/idcard/me/photo/

The Identity Cards tool (AppKey.IDENTITY_CARDS, superadmin or granted):
  GET    /api/idcard/all/?from=&to=&q=&photo=yes|no   every saved card, thumbnails
  GET    /api/idcard/people/<id>/                     one person's card, full photo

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
from django.db.models import Q
from django.utils import timezone
from rest_framework.response import Response

from accounts.auth import SessionRequiredAPIView, require_app, require_user
from accounts.models import AppKey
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
        body = request.data or {}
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
        return Response(card(user))


class MyIdCardPhotoView(SessionRequiredAPIView):
    def post(self, request):
        user, err = require_user(request)
        if err:
            return err
        f = request.FILES.get('photo')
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
        return Response(card(user))

    def delete(self, request):
        user, err = require_user(request)
        if err:
            return err
        d = _details(user)
        if d:
            d.photo = None
            d.photo_updated_at = None
            d.save()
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


class AllIdCardsView(SessionRequiredAPIView):
    def get(self, request):
        _user, err = require_app(request, AppKey.IDENTITY_CARDS)
        if err:
            return err
        q = request.query_params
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
        if q.get('photo') == 'yes':
            qs = qs.exclude(photo=None)
        elif q.get('photo') == 'no':
            qs = qs.filter(photo=None)

        rows = []
        total = with_photo = with_blood = with_emergency = 0
        for d in qs:
            u = d.user
            total += 1
            with_photo += bool(d.photo)
            blood = d.blood_group or _blood((u.hrms_raw or {}).get('BloodGroup'))
            with_blood += bool(blood)
            with_emergency += bool(d.emergency_mobile)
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
            'counts': {'cards': total, 'withPhoto': with_photo, 'withoutPhoto': total - with_photo,
                       'withBloodGroup': with_blood, 'withEmergency': with_emergency},
            'firstDay': timezone.localtime(first).date().isoformat() if first else None,
            'today': timezone.localdate().isoformat(),
        })


class PersonIdCardView(SessionRequiredAPIView):
    def get(self, request, pk):
        _user, err = require_app(request, AppKey.IDENTITY_CARDS)
        if err:
            return err
        from accounts.models import PortalUser
        person = PortalUser.objects.filter(pk=pk).first()
        if not person:
            return Response({'error': 'No such person.'}, status=404)
        return Response(card(person))
