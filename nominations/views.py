"""Nominations - every employee nominates colleagues for the company values.

  GET  /api/nominations/me/                 this month's form: values, rules, my picks
  PUT  /api/nominations/me/                 {nominations: [{id, values: [key, ...]}]}
  GET  /api/nominations/people/?q=          colleagues to pick from (never yourself)
  GET  /api/nominations/results/?month=     everybody's picks, counted (granted)
  GET  /api/nominations/results/download/?month=   the same as .xlsx

Open to every signed-in employee, like Wishes - nominating a colleague is not
a tool somebody is granted. Reading the results is: AppKey
NOMINATIONS_RESULTS, or a superadmin.

The rules are the server's, the page only mirrors them: 2 to 6 colleagues a
month, each with 1 to 4 of the 8 values, nobody twice, never yourself, and
only people currently on the directory. A month is the IST calendar month;
the form edits the current one only, and saving replaces that month's set.
"""
import io
from datetime import date

from django.db import transaction
from django.db.models import Q
from django.http import HttpResponse
from django.utils import timezone
from rest_framework.response import Response

from accounts.auth import SessionRequiredAPIView, require_app, require_user
from accounts.models import AppKey, PortalUser

from .models import MAX_NOMINEES, MAX_VALUES, MIN_NOMINEES, VALUE_KEYS, VALUES, Nomination

PEOPLE_LIMIT = 20


def this_month():
    return timezone.localdate().strftime('%Y-%m')


def month_label(month):
    try:
        return date(int(month[:4]), int(month[5:7]), 1).strftime('%B %Y')
    except (TypeError, ValueError):
        return month


def _person(u):
    return {'id': u.pk, 'name': u.name, 'employeeCode': u.employee_code,
            'department': u.department, 'designation': u.designation, 'location': u.location}


def _err(msg, status=400):
    return Response({'error': msg}, status=status)


def _form(user):
    month = this_month()
    mine = (Nomination.objects.filter(month=month, nominator=user)
            .select_related('nominee').order_by('id'))
    saved = max((n.updated_at for n in mine), default=None)
    return {
        'month': month, 'monthLabel': month_label(month),
        'values': VALUES, 'min': MIN_NOMINEES, 'max': MAX_NOMINEES, 'maxValues': MAX_VALUES,
        'nominations': [{'person': _person(n.nominee), 'values': n.values} for n in mine],
        'savedAt': saved.isoformat() if saved else None,
        'canSeeResults': user.can_open(AppKey.NOMINATIONS_RESULTS),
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
        rows = (request.data or {}).get('nominations')
        if not isinstance(rows, list):
            return _err('Send the colleagues you are nominating.')
        if not MIN_NOMINEES <= len(rows) <= MAX_NOMINEES:
            return _err(f'Nominate at least {MIN_NOMINEES} and at most {MAX_NOMINEES} colleagues.')

        picks = []
        for row in rows:
            try:
                pid = int((row or {}).get('id'))
            except (TypeError, ValueError):
                return _err('Pick each colleague from the list.')
            if pid == user.pk:
                return _err('You cannot nominate yourself.')
            if pid in [p for p, _ in picks]:
                return _err('Each colleague can be nominated only once.')
            values = row.get('values')
            if not isinstance(values, list) or not values:
                return _err('Tick at least one value for every colleague.')
            if len(set(values)) != len(values) or any(v not in VALUE_KEYS for v in values):
                return _err('Pick the values from the list.')
            if len(values) > MAX_VALUES:
                return _err(f'Tick at most {MAX_VALUES} values for each colleague.')
            picks.append((pid, [k for k in VALUE_KEYS if k in values]))   # keep the page's order

        people = {u.pk: u for u in PortalUser.objects.filter(pk__in=[p for p, _ in picks], is_active=True)}
        if len(people) != len(picks):
            return _err('One of those colleagues is not on the directory any more. Pick again.')

        month = this_month()
        with transaction.atomic():
            Nomination.objects.filter(month=month, nominator=user).delete()
            Nomination.objects.bulk_create([
                Nomination(month=month, nominator=user, nominee=people[pid], values=values)
                for pid, values in picks])
        return Response(_form(user))


class PeopleView(SessionRequiredAPIView):
    def get(self, request):
        user, err = require_user(request)
        if err:
            return err
        q = (request.query_params.get('q') or '').strip()
        if len(q) < 2:
            return Response([])
        qs = (PortalUser.objects.filter(is_active=True).exclude(pk=user.pk)
              .filter(Q(name__icontains=q) | Q(employee_code__icontains=q)
                      | Q(department__icontains=q) | Q(designation__icontains=q))
              .order_by('name')[:PEOPLE_LIMIT])
        return Response([_person(u) for u in qs])


def _months():
    have = set(Nomination.objects.values_list('month', flat=True).distinct())
    have.add(this_month())
    return [{'key': m, 'label': month_label(m)} for m in sorted(have, reverse=True)]


def results(month):
    rows = {}
    totals = {k: 0 for k in VALUE_KEYS}
    nominators = set()
    qs = (Nomination.objects.filter(month=month)
          .select_related('nominee', 'nominator').order_by('nominee__name', 'nominator__name'))
    for n in qs:
        nominators.add(n.nominator_id)
        r = rows.setdefault(n.nominee_id, {'person': _person(n.nominee), 'count': 0,
                                           'values': {k: 0 for k in VALUE_KEYS}, 'by': []})
        r['count'] += 1
        for v in n.values:
            if v in r['values']:
                r['values'][v] += 1
                totals[v] += 1
        r['by'].append({'name': n.nominator.name, 'employeeCode': n.nominator.employee_code,
                        'department': n.nominator.department, 'values': n.values})
    ranked = sorted(rows.values(), key=lambda r: (-r['count'], -sum(r['values'].values()), r['person']['name']))
    return {
        'month': month, 'monthLabel': month_label(month), 'months': _months(), 'values': VALUES,
        'counts': {'nominators': len(nominators), 'nominees': len(rows),
                   'nominations': sum(r['count'] for r in ranked)},
        'valueTotals': totals,
        'rows': ranked,
    }


def _month_param(request):
    m = (request.query_params.get('month') or '').strip()
    return m if len(m) == 7 and m[4] == '-' and m[:4].isdigit() and m[5:].isdigit() else this_month()


class ResultsView(SessionRequiredAPIView):
    def get(self, request):
        _user, err = require_app(request, AppKey.NOMINATIONS_RESULTS)
        if err:
            return err
        return Response(results(_month_param(request)))


def workbook(data):
    import openpyxl
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = openpyxl.Workbook()
    head_fill = PatternFill('solid', fgColor='FDE68A')
    names = [f"{v['letter']} - {v['name']}" if v['letter'] != 'Plus' else f"Plus - {v['name']}" for v in VALUES]

    def sheet(ws, title, header, widths):
        ws['A1'] = f"APIS India - Nominations, {data['monthLabel']}"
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

    ws = wb.active
    ws.title = 'By nominee'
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
    sheet(ws2, 'One row per nomination: who nominated whom, for which values',
          ['Nominee', 'Nominee code', 'Nominee department', 'Nominated by', 'Nominator code',
           'Nominator department', 'Values'], [26, 15, 24, 26, 15, 24, 60])
    label = {v['key']: v['name'] for v in VALUES}
    for r in data['rows']:
        p = r['person']
        for b in r['by']:
            ws2.append([p['name'], p['employeeCode'], p['department'], b['name'], b['employeeCode'],
                        b['department'], ', '.join(label.get(k, k) for k in b['values'])])
    if not data['rows']:
        ws.cell(row=5, column=2, value='Nobody has nominated anyone this month yet.')
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


class ResultsDownloadView(SessionRequiredAPIView):
    def get(self, request):
        _user, err = require_app(request, AppKey.NOMINATIONS_RESULTS)
        if err:
            return err
        data = results(_month_param(request))
        resp = HttpResponse(workbook(data),
                            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        resp['Content-Disposition'] = f'attachment; filename="Nominations_{data["month"]}.xlsx"'
        resp['Access-Control-Expose-Headers'] = 'Content-Disposition'
        return resp
