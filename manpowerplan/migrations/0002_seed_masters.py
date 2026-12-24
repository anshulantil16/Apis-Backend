"""Seed the HRMS department master and the signed 2026-27 Manpower Budget.

Runs only on empty tables, so it never duplicates or overwrites a department
somebody has since corrected. The figures come from `manpowerplan/seed.py`,
whose totals are proven against the signed sheet by `check_budget()` and by a
test -- a transcription typo in twenty rows is the realistic failure here and
is not something a reviewer would catch by eye.
"""
from django.db import migrations

from manpowerplan.seed import BUDGET_2627, DEPARTMENTS, EXTRA_DEPARTMENTS, check_budget


def seed(apps, schema_editor):
    Department = apps.get_model('manpowerplan', 'Department')
    BudgetLine = apps.get_model('manpowerplan', 'BudgetLine')
    if Department.objects.exists():
        return

    problems = check_budget()
    if problems:
        # Refuse rather than seed a budget that does not reconcile: a wrong
        # sanctioned number is the one figure this whole tool is measured on.
        raise ValueError('Manpower budget does not reconcile: ' + ' '.join(problems))

    by_code = {}
    for code, name, ro, aliases in DEPARTMENTS:
        by_code[code] = Department.objects.create(code=code, name=name, ro_name=ro,
                                                  aliases=aliases, in_hrms=True)
    for code, name, ro, aliases in EXTRA_DEPARTMENTS:
        by_code[code] = Department.objects.create(code=code, name=name, ro_name=ro,
                                                  aliases=aliases, in_hrms=False)

    for sr, code, sub, staff, worker, cw, cs, up, total, note in BUDGET_2627:
        BudgetLine.objects.create(
            fy='2026-27', department=by_code[code], sub_dept=sub, sr_no=sr,
            on_roll_staff=staff, on_roll_worker=worker, contract_worker=cw,
            contract_staff=cs, upcoming_staff=up, sanctioned=total,
            hod_signed=True, note=note)


class Migration(migrations.Migration):

    dependencies = [
        ('manpowerplan', '0001_initial'),
    ]

    operations = [
        migrations.RunPython(seed, migrations.RunPython.noop),
    ]
