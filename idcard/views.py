"""My ID card - the signed-in person's own card, front and back.

  GET    /api/idcard/me/        the details the card is drawn from
  PATCH  /api/idcard/me/        {bloodGroup, emergencyMobile, mobile}
  POST   /api/idcard/me/photo/  multipart "photo": a passport-size photo
  DELETE /api/idcard/me/photo/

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

from django.utils import timezone
from rest_framework.response import Response

from accounts.auth import SessionRequiredAPIView, require_user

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
