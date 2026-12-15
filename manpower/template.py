"""The Plant Manpower template: download, fill in one row per person per
day, upload it back on the same page.

Generated rather than kept as a file, so it always matches what the parser
expects (sheet.COLUMNS). The register sheet holds nothing but the header
row -- an example row left there is uploaded by mistake sooner or later --
with the help on the header cells as comments and a worked day on a second
sheet.
"""
from io import BytesIO

from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from .sheet import COLUMNS, EXAMPLE, HELP, SHEET_NAME

HEADER_FILL = PatternFill('solid', fgColor='F59E0B')      # APIS amber
REQUIRED_FILL = PatternFill('solid', fgColor='D97706')
HEADER_FONT = Font(bold=True, color='FFFFFF')


def build_template():
    wb = Workbook()
    ws = wb.active
    ws.title = SHEET_NAME
    for i, (heading, field, width, required) in enumerate(COLUMNS, start=1):
        cell = ws.cell(row=1, column=i, value=heading)
        cell.font = HEADER_FONT
        cell.fill = REQUIRED_FILL if required else HEADER_FILL
        cell.alignment = Alignment(horizontal='center', vertical='center', wrap_text=True)
        note = HELP[field] + ('' if required else '\n\nOptional.')
        cell.comment = Comment(note, 'APIS Intranet')
        ws.column_dimensions[get_column_letter(i)].width = width
    ws.row_dimensions[1].height = 32
    ws.freeze_panes = 'A2'

    guide = wb.create_sheet('How to fill it in')
    guide.column_dimensions['A'].width = 22
    guide.column_dimensions['B'].width = 96
    lines = [
        ('', 'One row per person per day. Upload a day, a week or a whole month — '
             'the dashboard adds them up either way.'),
        ('', ''),
        ('Two totals rules', 'A working day: Total Working Hours = Shift Hours + Extra Hours.'),
        ('', 'A weekly off or holiday: Total Working Hours = Extra Hours alone, because '
             'the person was not on shift at all.'),
        ('', 'Write "Sunday", "Weekly Off" or "Holiday" in Remark on those days. '
             'A Sunday with a blank remark is treated as the weekly off.'),
        ('', ''),
        ('Shift Time', 'Type it however the register already does. All of these are read:'),
        ('', '9:30PM TO 6:40AM    8.00PM TO 6.00AM    8.33AM TO4.07PM'),
        ('', '08:23 Am To 06:30 PM    7:00AM to 7:00PM    06:00 Pm To 06:30 AM'),
        ('', 'A night shift ending the next morning is understood as such.'),
        ('', ''),
        ('Emp No', 'Any format — RK00039, C002527, NP000022, or a plant serial number. '
                   'Rows without one are flagged, because they cannot be matched '
                   'back to HRMS or Saviour.'),
        ('', ''),
        ('Nothing is rejected', 'A row that does not add up is still loaded and is listed under '
                                'Needs a look, with what disagrees. Only a row with no date or '
                                'no name stops the upload, because it cannot be placed.'),
    ]
    for label, text in lines:
        row = guide.max_row + 1 if guide.max_row > 1 or guide['A1'].value else 1
        guide.cell(row=row, column=1, value=label).font = Font(bold=True)
        c = guide.cell(row=row, column=2, value=text)
        c.alignment = Alignment(wrap_text=True, vertical='top')

    example = wb.create_sheet('Example day')
    for i, (heading, _f, width, _r) in enumerate(COLUMNS, start=1):
        cell = example.cell(row=1, column=i, value=heading)
        cell.font = HEADER_FONT
        cell.fill = HEADER_FILL
        example.column_dimensions[get_column_letter(i)].width = width
    for i, value in enumerate(EXAMPLE, start=1):
        example.cell(row=2, column=i, value=value)
    example.cell(row=3, column=1, value='01-11-2026')
    for i, value in enumerate(['MAINTENANCE', 'Ajit Kumar', 'RK00095', 'Worker',
                               '08:23 Am To 06:30 PM', 8.5, 1.62, 10.12, ''], start=2):
        example.cell(row=3, column=i, value=value)
    example.cell(row=5, column=1, value='Row 2 is a weekly off: Total = Extra alone (8).')
    example.cell(row=6, column=1, value='Row 3 is a working day: Total = 8.5 + 1.62 = 10.12.')

    out = BytesIO()
    wb.save(out)
    out.seek(0)
    return out.read()
