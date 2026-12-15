"""Plant Manpower — the daily manpower register, uploaded as a sheet.

The plants already keep this register by hand, one row per person per day:
who worked, in which department, on what shift, and how many hours beyond
the shift. Nobody could see it across plants or across a week, because it
lived in a separate workbook per plant per month.

So the sheet stays the input. Somebody uploads a day (or a month) and the
rows are kept as a batch, exactly as the CTC Calculator keeps candidates:
the page can show what arrived together, who sent it and when, and a
mistaken upload is removed in one go.

Nothing here is overwritten on a re-upload. Two uploads covering the same
day are both kept and both counted -- a register is a record of what was
filed, and quietly replacing a day would lose the one somebody is about to
ask about. The page shows uploads separately and the dashboard reads
whichever uploads are in scope.
"""
from django.db import models


class ManpowerUpload(models.Model):
    """One uploaded register — a day, a week or a month of rows."""

    original_name = models.CharField(max_length=255, blank=True)
    uploaded_by = models.ForeignKey(
        'accounts.PortalUser', null=True, blank=True, on_delete=models.SET_NULL,
        related_name='+')
    # Kept as text as well, so the record still says who filed it if the
    # account is later removed.
    uploaded_by_name = models.CharField(max_length=200, blank=True)
    # The plant / unit the register is for. Typed on upload, because the
    # sheets themselves do not carry it -- the workbook's name is the plant.
    unit = models.CharField(max_length=120, blank=True)
    row_count = models.PositiveIntegerField(default=0)
    # The span the rows cover, worked out from the rows themselves, so the
    # list can say "01-11-2026 to 30-11-2026" without reading them again.
    first_date = models.DateField(null=True, blank=True)
    last_date = models.DateField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        verbose_name = 'manpower upload'

    def __str__(self):
        return f'{self.original_name or "register"} ({self.row_count} rows)'

    def can_manage(self, user):
        """Whoever uploaded it, or a super admin."""
        return bool(user and (user.is_superadmin or self.uploaded_by_id == user.id))


class ManpowerRow(models.Model):
    """One line of a register — one person, one day."""

    upload = models.ForeignKey(ManpowerUpload, on_delete=models.CASCADE, related_name='rows')
    # The line of the sheet it came from, so a problem can be traced back to
    # the row somebody typed.
    row_number = models.PositiveIntegerField()

    work_date   = models.DateField()
    department  = models.CharField(max_length=120, blank=True)
    employee_name = models.CharField(max_length=200, blank=True)
    # Four different formats appear in the real registers (RK00039, C002527,
    # NP000022 and a bare "7"), so this is text and is never parsed.
    employee_code = models.CharField(max_length=40, blank=True)
    designation = models.CharField(max_length=120, blank=True)

    # The shift exactly as typed ("9:30PM TO 6:40AM", "08:23 Am To 06:30 PM").
    shift_text  = models.CharField(max_length=80, blank=True)
    # The same, parsed. Null where the text could not be read -- which is
    # recorded as an issue rather than guessed at.
    shift_start = models.TimeField(null=True, blank=True)
    shift_end   = models.TimeField(null=True, blank=True)
    # Minutes between the two, counting a shift that crosses midnight as
    # running into the next day.
    span_minutes = models.PositiveIntegerField(null=True, blank=True)

    shift_hours = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    extra_hours = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    total_hours = models.DecimalField(max_digits=5, decimal_places=2, default=0)

    remark      = models.CharField(max_length=200, blank=True)
    # A night shift, decided at parse time from the shift's start hour and
    # stored rather than derived in a query. Two reasons: the project rule
    # is never to ask the database what time it is, and a row whose shift
    # text could not be read is neither day nor night -- a SQL expression
    # would quietly file every one of them as a day shift.
    is_night = models.BooleanField(default=False)

    # A weekly off or a holiday: on such a day the whole of Total is extra,
    # and that is what makes the two totalling rules differ. Set from the
    # remark, falling back to the day being a Sunday (see sheet.py).
    is_week_off = models.BooleanField(default=False)

    # What did not add up on this row, as sentences for the screen. Empty
    # for a clean row. Never a reason to refuse the upload: the register is
    # a record of what the plant filed, and a row that disagrees with itself
    # is the single most useful thing on this dashboard.
    issues      = models.JSONField(default=list, blank=True)

    class Meta:
        ordering = ['work_date', 'department', 'row_number']
        verbose_name = 'manpower row'
        indexes = [
            models.Index(fields=['work_date']),
            models.Index(fields=['department']),
            models.Index(fields=['employee_code']),
        ]

    def __str__(self):
        return f'{self.employee_name} {self.work_date}'
