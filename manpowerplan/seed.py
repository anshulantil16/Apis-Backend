"""The two masters, typed from the documents, and the arithmetic that proves it.

`DEPARTMENTS` is the HRMS department master — code, name and the Reporting
Officer HRMS names against it. `BUDGET_2627` is the signed Manpower Budget for
2026-27, one tuple per row of the summary sheet.

**`check_budget()` is not decoration.** The sheet reconciles five ways — each
column's total and the grand total — and all six figures were verified against
the signed copy before this was written: 50 on-roll staff, 33 on-roll workers,
271 contract workers, 6 contract staff, 7 upcoming, 367 in all. A typo while
transcribing 20 rows by hand is the likeliest failure here and the one nobody
would notice, so the totals are asserted by a test rather than trusted.

Two things about the paper that are deliberately kept, not corrected:

- **HRMS lists BLOW MOULDING MACHINE twice**, as `BBM` and `PBM`. Both are
  real codes in HRMS and both are kept; merging them here would hide a
  duplicate that only HRMS can fix.
- **`OPS` is not in the HRMS master at all.** The budget has an Operation row
  (2 upcoming staff) and the department master does not list it, so it is
  created with `in_hrms=False` and the Departments screen says so. Inventing
  it silently would make a gap in HRMS look like a tidy master.

Where a printed figure and a handwritten amendment disagree, **the printed
figure is used**, because that is the one the column totals add up to and the
one the HOD signed under. The two rows this affects carry a `note`.
"""

# (code, name, ro_name, aliases)
DEPARTMENTS = [
    ('ACC',   'Accounts',               'Nishchal Bhardwaj', ['account', 'accounts & finance']),
    ('ADM',   'Admin',                  '',                  ['administration']),
    ('BBM',   'Blow Moulding Machine',  'Rahul Dutt Sharma', []),
    ('CARP',  'Carpenter',              '',                  []),
    ('DATES', 'Dates',                  'Rahul Dutt Sharma', []),
    ('FLPCK', 'Filling and Packaging',  'Rahul Dutt Sharma', ['filling', 'filling & packaging',
                                                              'filling and packageing',
                                                              'filling & packing']),
    ('HOUS',  'Housekeeping',           '',                  ['house keeping']),
    ('HRD',   'Human Resources',        'Praveen Sharma',    ['hr', 'hr/admin/it', 'people & culture',
                                                              'p&c', 'hr & admin']),
    ('IT',    'Information Technology', '',                  ['i.t.', 'information technology (it)']),
    ('LOG',   'Logistics',              '',                  []),
    ('MAINT', 'Maintenance',            'Vipul Kumar',       ['maintainance']),
    ('PBM',   'Blow Moulding Machine',  'Rahul Dutt Sharma', ['blow moulding']),
    ('PRD',   'Production',             'Jaspal Singh',      ['molding', 'moulding']),
    ('PUR',   'Purchase',               '',                  ['procurement']),
    ('QUA',   'Quality',                'Sunil Tomar',       ['qa', 'qc', 'quality assurance']),
    ('SIDCL', 'Warehouse',              '',                  []),
    ('STO',   'Store',                  'Amir Khan',         ['stores']),
    ('TANSH', 'Tanshipur Warehouse',    '',                  ['tanshipur']),
]

# Departments on the budget sheet that HRMS does not list.
EXTRA_DEPARTMENTS = [
    ('OPS', 'Operation', '', []),
]

# (sr, dept code, sub department, on-roll staff, on-roll W, contract W,
#  contract staff, upcoming staff, signed Total, note)
BUDGET_2627 = [
    (1,  'STO',   'RM',            2,  3,  8,  0, 0, 13, ''),
    (2,  'STO',   'PM/WED',        1,  0, 13,  3, 0, 17, ''),
    (3,  'STO',   'FG & Export',   4,  1,  9,  0, 0, 14, ''),
    (4,  'STO',   'Drum',          1,  0,  4,  0, 0,  5, ''),
    (5,  'STO',   'GS',            0,  0,  1,  0, 0,  1, ''),
    (6,  'HRD',   'Housekeeping',  0,  1, 10,  0, 0, 11, ''),
    (7,  'HRD',   'HR/Admin/IT',   4,  0,  0,  0, 1,  5, ''),
    (8,  'QUA',   'QC',           13,  0,  1,  1, 2, 17,
     'Sheet carries a handwritten 1 against On-roll W; the signed total of 17 '
     'is the printed columns, so the printed 0 is used.'),
    (9,  'LOG',   'Tanshipur',     3,  1, 10,  0, 0, 14, ''),
    (10, 'MAINT', 'Electrical',    2,  4,  3,  0, 0,  9, ''),
    (11, 'MAINT', 'Mechanical',    2,  5,  3,  0, 0, 10, ''),
    (12, 'MAINT', 'Boiler',        0,  0,  3,  0, 0,  3,
     'Sheet carries a handwritten 3 against On-roll W; the signed total of 3 '
     'is the printed columns, so the printed 0 is used.'),
    (13, 'MAINT', 'ETP',           2,  0,  6,  0, 0,  8, ''),
    (14, 'ACC',   'Account',       5,  0,  0,  0, 0,  5, ''),
    (15, 'OPS',   'Operation',     0,  0,  0,  0, 2,  2, ''),
    (16, 'PUR',   'Purchase',      1,  0,  0,  1, 0,  2, ''),
    (17, 'PRD',   'Production',    4,  7, 24,  0, 0, 35, ''),
    (18, 'FLPCK', 'Filling',       4,  8, 85,  1, 2, 100, ''),
    (19, 'DATES', 'Dates',         1,  2, 85,  0, 0, 88, ''),
    (20, 'PRD',   'Molding',       1,  1,  6,  0, 0,  8, ''),
]

# The signed sheet's own totals row, and what it must still add up to.
SIGNED_TOTALS = {'on_roll_staff': 50, 'on_roll_worker': 33, 'contract_worker': 271,
                 'contract_staff': 6, 'upcoming_staff': 7, 'sanctioned': 367}

COLUMNS = ['on_roll_staff', 'on_roll_worker', 'contract_worker',
           'contract_staff', 'upcoming_staff', 'sanctioned']


def check_budget(rows=None):
    """Every disagreement between what was typed here and what was signed.

    Returns a list of plain sentences, empty when the transcription is exact:
    each column's total, the grand total, and every row whose own columns do
    not add up to its signed Total.
    """
    rows = BUDGET_2627 if rows is None else rows
    found = []
    totals = dict.fromkeys(COLUMNS, 0)
    for sr, code, sub, staff, worker, cw, cs, up, total, _note in rows:
        counted = staff + worker + cw + cs + up
        if counted != total:
            found.append(f'Row {sr} ({code} / {sub}): columns add to {counted}, '
                         f'signed total says {total}.')
        for name, value in zip(COLUMNS, (staff, worker, cw, cs, up, total)):
            totals[name] += value
    for name, expected in SIGNED_TOTALS.items():
        if totals[name] != expected:
            found.append(f'{name}: rows add to {totals[name]}, the signed sheet '
                         f'totals {expected}.')
    return found
