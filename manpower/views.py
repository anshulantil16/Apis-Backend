"""Plant Manpower — upload a daily register, read it back as a dashboard.

Gated on `AppKey.MANPOWER`: the register carries every worker's hours and
who came in on their weekly off, which is not something every employee
should be able to read about everybody.

Who sees which uploads follows the CTC Calculator: your own, or everybody's
if you are a super admin. The dashboard reads exactly the uploads the
caller can see, so a figure on it is never built partly out of rows they
could not open.
"""
import os
from datetime import datetime

from django.db import transaction
from django.db.models import Max, Min, Q
from django.http import HttpResponse
from rest_framework import status as http
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.response import Response

from accounts.auth import PortalScopedAPIView, require_app
from accounts.models import AppKey
from accounts.moderation import log_activity

from . import summary
from .models import ManpowerRow, ManpowerUpload
from .sheet import SheetError, parse
from .template import build_template

MAX_BYTES = 10 * 1024 * 1024          # a month of a whole plant is well under this
XLSX_MAGIC = b'PK\x03\x04'            # .xlsx is a zip
ALLOWED_EXTS = ('.xlsx', '.csv')
# The table on screen draws this many at a time; the dashboard figures above
# it are computed over every row in scope, never over this slice.
ROW_LIMIT = 3000
FIELDS = ['work_date', 'department', 'employee_name', 'employee_code', 'designation',
          'shift_text', 'shift_start', 'shift_end', 'span_minutes', 'is_night',
          'shift_hours', 'extra_hours', 'total_hours', 'remark', 'is_week_off', 'issues']


def _visible(user):
    uploads = ManpowerUpload.objects.all()
    if not user.is_superadmin:
        uploads = uploads.filter(uploaded_by=user)
    return uploads


def _upload(u, viewer):
    return {
        'id': u.id, 'fileName': u.original_name, 'unit': u.unit, 'rowCount': u.row_count,
        'uploadedBy': u.uploaded_by_name,
        'uploadedAt': u.created_at.isoformat() if u.created_at else None,
        'firstDate': u.first_date.isoformat() if u.first_date else None,
        'lastDate': u.last_date.isoformat() if u.last_date else None,
        'canDelete': u.can_manage(viewer),
    }


def _row(r):
    return {
        'id': r.id, 'uploadId': r.upload_id, 'rowNumber': r.row_number,
        'date': r.work_date.isoformat(),
        'department': r.department, 'name': r.employee_name, 'code': r.employee_code,
        'designation': r.designation, 'shiftText': r.shift_text,
        'shiftStart': r.shift_start.strftime('%H:%M') if r.shift_start else None,
        'shiftEnd': r.shift_end.strftime('%H:%M') if r.shift_end else None,
        'spanMinutes': r.span_minutes, 'night': r.is_night,
        'shiftHours': summary._f(r.shift_hours),
        'extraHours': summary._f(r.extra_hours),
        'totalHours': summary._f(r.total_hours),
        'remark': r.remark, 'weekOff': r.is_week_off, 'issues': r.issues or [],
    }


def _date(text):
    try:
        return datetime.strptime((text or '').strip(), '%Y-%m-%d').date()
    except ValueError:
        return None


def _scoped(request, user):
    """The rows this request is about: the caller's uploads, narrowed by the
    filters on the page. Unreadable filter values are ignored rather than
    refused -- an empty dashboard because of a typo in a date reads as no
    data at all."""
    rows = ManpowerRow.objects.filter(upload__in=_visible(user))
    start, end = _date(request.query_params.get('from')), _date(request.query_params.get('to'))
    if start:
        rows = rows.filter(work_date__gte=start)
    if end:
        rows = rows.filter(work_date__lte=end)
    department = (request.query_params.get('department') or '').strip()
    if department:
        rows = rows.filter(department__iexact=department)
    unit = (request.query_params.get('unit') or '').strip()
    if unit:
        rows = rows.filter(upload__unit__iexact=unit)
    upload = (request.query_params.get('upload') or '').strip()
    if upload.isdigit():
        rows = rows.filter(upload_id=int(upload))
    designation = (request.query_params.get('designation') or '').strip()
    if designation:
        rows = rows.filter(designation__iexact=designation)
    # A name or an employee number, whichever somebody typed. One box,
    # because nobody knows which of the two they have in front of them.
    search = (request.query_params.get('q') or '').strip()
    if search:
        rows = rows.filter(Q(employee_name__icontains=search)
                           | Q(employee_code__icontains=search))
    # Day / night reads the stored flag, never a SQL hour expression: a row
    # whose shift text could not be read is neither, and an expression files
    # every one of them as a day shift.
    shift = (request.query_params.get('shift') or '').strip().lower()
    if shift == 'night':
        rows = rows.filter(is_night=True)
    elif shift == 'day':
        rows = rows.filter(is_night=False, shift_start__isnull=False)
    elif shift == 'unknown':
        rows = rows.filter(shift_start__isnull=True)
    # `off` is every row marked as a weekly off, rest days included;
    # `offworked` is only the ones somebody came in for. They are different
    # questions and the screen offers both by name.
    daytype = (request.query_params.get('daytype') or '').strip().lower()
    if daytype == 'off':
        rows = rows.filter(is_week_off=True)
    elif daytype == 'offworked':
        rows = rows.filter(is_week_off=True, total_hours__gt=0)
    elif daytype == 'working':
        rows = rows.filter(is_week_off=False)
    return rows


class ManpowerTemplateView(PortalScopedAPIView):
    def get(self, request):
        _user, err = require_app(request, AppKey.MANPOWER)
        if err:
            return err
        response = HttpResponse(
            build_template(),
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        response['Content-Disposition'] = 'attachment; filename="Manpower_Register_Template.xlsx"'
        return response


class ManpowerUploadListView(PortalScopedAPIView):
    parser_classes = [MultiPartParser, FormParser]

    def get(self, request):
        user, err = require_app(request, AppKey.MANPOWER)
        if err:
            return err
        return Response([_upload(u, user) for u in _visible(user)])

    def post(self, request):
        user, err = require_app(request, AppKey.MANPOWER)
        if err:
            return err

        f = request.FILES.get('file')
        if f is None:
            return Response({'error': 'Choose the filled-in register to upload.'},
                            status=http.HTTP_400_BAD_REQUEST)
        ext = os.path.splitext(f.name or '')[1].lower()
        if ext not in ALLOWED_EXTS:
            return Response({'error': 'Please upload the register as an .xlsx or .csv file.'},
                            status=http.HTTP_400_BAD_REQUEST)
        if f.size > MAX_BYTES:
            return Response({'error': 'That file is over 10 MB. Please split it by month.'},
                            status=http.HTTP_400_BAD_REQUEST)
        if ext == '.xlsx':
            f.seek(0)
            if f.read(len(XLSX_MAGIC)) != XLSX_MAGIC:
                return Response({'error': "That file isn't a valid .xlsx workbook."},
                                status=http.HTTP_400_BAD_REQUEST)
        f.seek(0)

        try:
            rows, problems = parse(f, f.name or '')
        except SheetError as e:
            return Response({'error': str(e)}, status=http.HTTP_400_BAD_REQUEST)
        # A row with no date or no name cannot be placed, so nothing is
        # stored. Rows that merely disagree with themselves ARE stored and
        # listed under "Needs a look" -- those are the point of the tool.
        if problems:
            return Response({'error': 'Nothing was uploaded — please fix these rows and try again.',
                             'problems': problems[:50]},
                            status=http.HTTP_400_BAD_REQUEST)
        if not rows:
            return Response({'error': 'There are no rows in that file yet.'},
                            status=http.HTTP_400_BAD_REQUEST)

        dates = [r['work_date'] for r in rows]
        with transaction.atomic():
            u = ManpowerUpload.objects.create(
                original_name=(f.name or '')[:255], uploaded_by=user,
                uploaded_by_name=user.name or user.email or '',
                unit=(request.data.get('unit') or '').strip()[:120],
                row_count=len(rows), first_date=min(dates), last_date=max(dates))
            ManpowerRow.objects.bulk_create([
                ManpowerRow(upload=u, row_number=r['row_number'],
                            **{field: r[field] for field in FIELDS})
                for r in rows
            ], batch_size=500)

        flagged = sum(1 for r in rows if r['issues'])
        log_activity(user, 'created', u,
                     summary=f'Manpower register: {len(rows)} rows',
                     detail={'file': u.original_name, 'unit': u.unit,
                             'from': str(u.first_date), 'to': str(u.last_date),
                             'flagged': flagged},
                     request=request)
        return Response({**_upload(u, user), 'flagged': flagged,
                         'message': f'{len(rows):,} row{"s" if len(rows) != 1 else ""} loaded '
                                    f'({u.first_date:%d-%m-%Y} to {u.last_date:%d-%m-%Y}).'},
                        status=http.HTTP_201_CREATED)


class ManpowerUploadDetailView(PortalScopedAPIView):
    def delete(self, request, pk):
        user, err = require_app(request, AppKey.MANPOWER)
        if err:
            return err
        u = _visible(user).filter(pk=pk).first()
        if u is None:
            return Response({'error': 'That upload no longer exists.'},
                            status=http.HTTP_404_NOT_FOUND)
        if not u.can_manage(user):
            return Response({'error': 'Only the person who uploaded it, or a super admin, '
                                      'can remove an upload.'}, status=http.HTTP_403_FORBIDDEN)
        name, count = u.original_name, u.row_count
        log_activity(user, 'deleted', u, summary=f'Manpower register removed: {count} rows',
                     detail={'file': name}, request=request)
        u.delete()
        return Response({'message': f'“{name}” and its {count:,} rows were removed.'})


class ManpowerDashboardView(PortalScopedAPIView):
    """Every figure on the page, over the rows in scope."""

    def get(self, request):
        user, err = require_app(request, AppKey.MANPOWER)
        if err:
            return err
        rows = _scoped(request, user)
        data = summary.build(rows)
        uploads = list(_visible(user))
        data['uploads'] = [_upload(u, user) for u in uploads]
        # The filter rail offers only what the loaded registers actually
        # carry, so no control can be set to something that answers nothing.
        # Deliberately measured over EVERY visible row, not over the rows the
        # current filters left -- a dropdown that shrank as you used it would
        # take away the option you needed to get back.
        all_rows = ManpowerRow.objects.filter(upload__in=uploads)
        departments = all_rows.values_list('department', flat=True).distinct()
        designations = all_rows.values_list('designation', flat=True).distinct()
        span = all_rows.aggregate(first=Min('work_date'), last=Max('work_date'))
        data['filters'] = {
            'departments': sorted({(d or '').strip() for d in departments if (d or '').strip()}),
            'designations': sorted({(d or '').strip() for d in designations if (d or '').strip()}),
            'units': sorted({u.unit for u in uploads if u.unit}),
            # The dates the register covers. The page clamps its date boxes to
            # this and anchors its presets on `last`, because "the last 7 days"
            # has to mean the last seven days OF THE REGISTER -- measured
            # against today it answers nothing the moment the sheet is a month
            # old, which is the ordinary case.
            'span': {'first': span['first'].isoformat() if span['first'] else None,
                     'last': span['last'].isoformat() if span['last'] else None},
            # Which of the fixed choices exist at all. Day/night reads the
            # stored flag for the reason in the model.
            'shifts': {
                'day': all_rows.filter(is_night=False, shift_start__isnull=False).exists(),
                'night': all_rows.filter(is_night=True).exists(),
                'unknown': all_rows.filter(shift_start__isnull=True).exists(),
            },
            'daytypes': {
                'working': all_rows.filter(is_week_off=False).exists(),
                'off': all_rows.filter(is_week_off=True).exists(),
            },
        }
        return Response(data)


class ManpowerRowsView(PortalScopedAPIView):
    """The register itself, for the table under the figures."""

    def get(self, request):
        user, err = require_app(request, AppKey.MANPOWER)
        if err:
            return err
        rows = _scoped(request, user)
        if (request.query_params.get('flagged') or '') in ('1', 'true', 'yes'):
            rows = rows.exclude(issues=[])
        total = rows.count()
        page = list(rows.select_related(None)[:ROW_LIMIT])
        return Response({'rows': [_row(r) for r in page], 'total': total,
                         'truncated': total > len(page), 'limit': ROW_LIMIT})
