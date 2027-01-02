"""
PMS - Performance Management System
Complete HR data model with all employee fields
"""
from datetime import date
from django.db import models
from django.utils import timezone


# ── Appraisal-cycle anchors for service-days (pro-rata) increment ─────────────
# The merit increment is pro-rated by how long the employee has actually served
# in the un-appraised period, relative to a full year (365 days).
APPRAISAL_CYCLE_END = date(2026, 3, 31)        # end of the current appraisal year
INCREMENT_REF_DAYS = 365                        # a full-year of service = full increment
# Employees who joined on/before this date already received their previous-cycle
# increment → no pro-rata (factor 1.0). Those who joined AFTER it get their first
# increment now, pro-rated by service days (more days → higher %, fewer → lower).
PRIOR_INCREMENT_CUTOFF = date(2024, 9, 30)


GRADE_META = {
    'A+': {'label': 'Exceptional',       'inc_min': 12, 'inc_max': 15, 'promo_pct': 5, 'color': '#059669'},
    'A':  {'label': 'Outstanding',        'inc_min': 10, 'inc_max': 12, 'promo_pct': 4, 'color': '#0284c7'},
    'B+': {'label': 'Exceeds Target',     'inc_min': 7,  'inc_max': 10, 'promo_pct': 3, 'color': '#7c3aed'},
    'B':  {'label': 'Meets Target',       'inc_min': 4,  'inc_max': 7,  'promo_pct': 2, 'color': '#d97706'},
    'C':  {'label': 'Near Target',        'inc_min': 0,  'inc_max': 4,  'promo_pct': 0, 'color': '#ea580c'},
    'D':  {'label': 'Needs Improvement',  'inc_min': 2,  'inc_max': 2,  'promo_pct': 0, 'color': '#dc2626'},
}

# ── Merit-Increment matrix per PMS Policy (APIS India, v1 Apr 2026) ────────────
# Fixed increment by Performance Grade × Cadre-group (no ranges).
#   staff1 = O1–O5, M1, M2, M3            → Merit Increment %
#   staff2 = M4, M5, M6, C1, C2, C3       → Merit Increment %
#   worker = W1–W4                        → FIXED monthly amount (₹), annual = ×12
#   special= C4, C5, D                    → MD's decision / Director prerogative (no auto %)
# promo_pct/worker_promo_monthly apply only when the employee is promoted.
INCREMENT_MATRIX = {
    'A+': {'staff1': 14, 'staff2': 10, 'worker_monthly': 800, 'worker_promo_monthly': 400, 'promotion_pct': 5, 'sustained_pct': 1.0},
    'A':  {'staff1': 12, 'staff2': 9,  'worker_monthly': 600, 'worker_promo_monthly': 300, 'promotion_pct': 4, 'sustained_pct': 0.75},
    'B+': {'staff1': 10, 'staff2': 8,  'worker_monthly': 400, 'worker_promo_monthly': 200, 'promotion_pct': 3, 'sustained_pct': 0.5},
    'B':  {'staff1': 8,  'staff2': 7,  'worker_monthly': 200, 'worker_promo_monthly': 100, 'promotion_pct': 2, 'sustained_pct': 0.25},
    'C':  {'staff1': 4,  'staff2': 3,  'worker_monthly': 100, 'worker_promo_monthly': 0,   'promotion_pct': 0, 'sustained_pct': 0.0},
    'D':  {'staff1': 0,  'staff2': 0,  'worker_monthly': 0,   'worker_promo_monthly': 0,   'promotion_pct': 0, 'sustained_pct': 0.0},
}


# Cadre/Band-wise SPECIAL REWARD range (₹) per policy. C/D = discretionary (Director/MD).
SPECIAL_REWARD_RANGE = {
    'M': (25000, 50000),
    'O': (15000, 25000),
    'W': (6000, 15000),
}


def _grade_code(band, cadre):
    """Find the cadre-grade code (e.g. 'M3', 'O5', 'W1', 'C2') from the band/cadre fields."""
    import re
    candidates = [(band or '').strip().upper(), (cadre or '').strip().upper()]
    for v in candidates:
        v2 = v.replace(' ', '')
        if re.match(r'^[WOMCD]\d', v2):
            return v2
    for v in candidates:
        if v and v[0] in 'WOMCD':
            return v
    return ''


def increment_group(band, cadre):
    """Return 'worker' | 'staff1' | 'staff2' | 'special' for the merit-increment table."""
    code = _grade_code(band, cadre)
    if not code:
        return 'staff1'
    letter = code[0]
    digits = ''.join(ch for ch in code if ch.isdigit())
    num = int(digits) if digits else 0
    if letter == 'W':
        return 'worker'
    if letter == 'O':
        return 'staff1'
    if letter == 'M':
        return 'staff1' if num <= 3 else 'staff2'
    if letter == 'C':
        return 'staff2' if 1 <= num <= 3 else 'special'   # C4, C5 → special
    if letter == 'D':
        return 'special'
    return 'staff1'


class PMSEmployee(models.Model):
    # ── Identity & Personal ───────────────────────────────────────────────────
    employee_id              = models.CharField(max_length=50, unique=True)
    name                     = models.CharField(max_length=200)
    gender                   = models.CharField(max_length=20, blank=True)
    qualification            = models.CharField(max_length=200, blank=True)
    date_of_birth            = models.DateField(null=True, blank=True)
    date_of_joining          = models.DateField(null=True, blank=True)

    # ── Designation & Organization ────────────────────────────────────────────
    designation              = models.CharField(max_length=200, blank=True)
    new_designation          = models.CharField(max_length=200, blank=True)
    new_designation_type     = models.CharField(max_length=100, blank=True)  # STAT/MANAGER/etc
    cadre                    = models.CharField(max_length=50, blank=True)   # M1, M2, O1, W1
    band                     = models.CharField(max_length=10, blank=True)   # D/C/M/O/W
    level                    = models.CharField(max_length=50, blank=True)   # Job level
    department               = models.CharField(max_length=200, blank=True)
    business                 = models.CharField(max_length=200, blank=True)
    location                 = models.CharField(max_length=200, blank=True)
    payroll_location         = models.CharField(max_length=200, blank=True)
    new_operational_location = models.CharField(max_length=200, blank=True)
    sub_category             = models.CharField(max_length=200, blank=True)
    cost_centre              = models.CharField(max_length=100, blank=True)
    category                 = models.CharField(max_length=100, blank=True)
    hq_location              = models.CharField(max_length=200, blank=True)

    # ── Reporting ─────────────────────────────────────────────────────────────
    reporting_manager        = models.CharField(max_length=200, blank=True)
    reporting_manager_id     = models.CharField(max_length=50, blank=True)
    hod_name                 = models.CharField(max_length=200, blank=True)
    hod_id                   = models.CharField(max_length=50, blank=True)

    # ── CTC History ───────────────────────────────────────────────────────────
    fy_2223_ctc              = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    fy_2324_ctc              = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    fy_2425_ctc              = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    current_ctc              = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    variable_pay             = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)  # Current Variable Pay (from import)

    # ── CTC Growth %  ──────────────────────────────────────────────────────────
    fy_2223_growth_pct       = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    fy_2324_growth_pct       = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    fy_2425_growth_pct       = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)

    # ── Performance Score ─────────────────────────────────────────────────────
    # Single final score is imported directly; the grade is derived from it.
    final_score_value        = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    # Legacy per-rater scores (kept for backward-compat; no longer used in calc)
    emp_score                = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    manager_score            = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    hod_score                = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)

    # ── Prior year GRADES for trend ───────────────────────────────────────────
    fy_2223_grade            = models.CharField(max_length=5, blank=True)
    fy_2324_grade            = models.CharField(max_length=5, blank=True)
    fy_2425_grade            = models.CharField(max_length=5, blank=True)

    # ── Promotion History ─────────────────────────────────────────────────────
    last_promotion_year      = models.IntegerField(null=True, blank=True)

    # ── Management Score & Overrides ──────────────────────────────────────────
    management_score         = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    override_increment_pct   = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    override_grade           = models.CharField(max_length=5, blank=True)
    salary_correction        = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    # ── Career Actions ────────────────────────────────────────────────────────
    promoted                 = models.BooleanField(default=False)
    promotion_pct            = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    redesignation            = models.BooleanField(default=False)
    on_time_reward           = models.BooleanField(default=False)
    reward_amount            = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    sustained_performance    = models.BooleanField(default=False)  # checkpoint flag; adds grade-based sustained %
    management_discretion_pct = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    promotion_readiness      = models.CharField(max_length=20, blank=True)  # ready_now/1_year/2_years/not_ready

    # ── Remarks & Notes ───────────────────────────────────────────────────────
    manager_remarks          = models.TextField(blank=True)
    hod_remarks              = models.TextField(blank=True)
    notes                    = models.TextField(blank=True)

    # ── Metadata ──────────────────────────────────────────────────────────────
    fiscal_year              = models.CharField(max_length=20, blank=True, default='2025-26')
    created_at               = models.DateTimeField(auto_now_add=True)
    updated_at               = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['department', 'name']

    def __str__(self):
        return f"{self.name} ({self.employee_id})"

    # ── Calculated Properties ─────────────────────────────────────────────────
    @property
    def final_score(self):
        """Final score is imported directly (no weighting/formula)."""
        return round(float(self.final_score_value or 0), 2)

    @property
    def auto_grade(self):
        s = self.final_score
        if s >= 106: return 'A+'
        if s >= 95:  return 'A'
        if s >= 85:  return 'B+'
        if s >= 65:  return 'B'
        if s >= 51:  return 'C'
        return 'D'

    @property
    def effective_grade(self):
        return self.override_grade or self.auto_grade

    @property
    def grade_config(self):
        return GRADE_META.get(self.effective_grade, GRADE_META['B'])

    @property
    def increment_group(self):
        """Which merit-increment column applies: worker / staff1 / staff2 / special."""
        return increment_group(self.band, self.cadre)

    @property
    def band_letter(self):
        code = _grade_code(self.band, self.cadre)
        return code[0] if code else ''

    @property
    def special_reward_range(self):
        """Suggested special-reward ₹ range for this band (None = Director/MD discretion)."""
        return SPECIAL_REWARD_RANGE.get(self.band_letter)

    @property
    def effective_department(self):
        """Department to show/group by everywhere: the New Department (imported as
        'business') when present, otherwise the original department."""
        return (self.business or '').strip() or (self.department or '').strip()

    @property
    def is_worker(self):
        return self.increment_group == 'worker'

    @property
    def increment_amount(self):
        """Grade/policy merit increment (₹) — the STANDARD increment shown on the
        bar. This stays the grade value; the service-days effect is a SEPARATE
        component (see service_adjustment_amount). Staff = % of CTC; Workers =
        fixed monthly ×12; manual override wins."""
        if self.override_increment_pct is not None:
            return round(float(self.current_ctc) * float(self.override_increment_pct) / 100, 2)
        row = INCREMENT_MATRIX.get(self.effective_grade, INCREMENT_MATRIX['D'])
        grp = self.increment_group
        if grp == 'worker':
            return round(row['worker_monthly'] * 12, 2)
        if grp == 'special':
            return 0.0   # C4/C5/D — management discretion, no auto increment
        pct = row['staff2'] if grp == 'staff2' else row['staff1']
        return round(float(self.current_ctc) * pct / 100, 2)

    @property
    def service_days(self):
        """Days of service counted for the increment: DOJ → 31-Mar-2026."""
        if not self.date_of_joining:
            return None
        return max(0, (APPRAISAL_CYCLE_END - self.date_of_joining).days)

    @property
    def increment_proration_factor(self):
        """Service-days multiplier for the increment:
          • manual override, or joined on/before the prior-increment cutoff → 1.0
          • joined after the cutoff → days(DOJ→31-Mar-2026) / 365
            (>1 for early joiners who missed last cycle, <1 for recent joiners)."""
        if self.override_increment_pct is not None:
            return 1.0
        doj = self.date_of_joining
        if not doj or doj <= PRIOR_INCREMENT_CUTOFF:
            return 1.0
        return round(max(0, (APPRAISAL_CYCLE_END - doj).days) / INCREMENT_REF_DAYS, 4)

    @property
    def is_increment_prorated(self):
        return abs(self.increment_proration_factor - 1.0) > 1e-6

    @property
    def service_adjustment_amount(self):
        """± ₹ SERVICE-DAYS adjustment to the increment (kept separate from the
        base increment). = increment × (factor − 1): positive for early joiners
        with extra un-appraised days, negative for recent joiners."""
        return round(self.increment_amount * (self.increment_proration_factor - 1.0), 2)

    @property
    def service_adjustment_pct(self):
        """The ± adjustment as % of current CTC."""
        cur = float(self.current_ctc) or 0
        return round(self.service_adjustment_amount / cur * 100, 2) if cur else 0.0

    @property
    def effective_increment_pct(self):
        """Grade increment as % of current CTC (the bar value — no pro-rata)."""
        cur = float(self.current_ctc) or 0
        return round(self.increment_amount / cur * 100, 2) if cur else 0.0

    @property
    def promotion_amount(self):
        if not self.promoted:
            return 0
        row = INCREMENT_MATRIX.get(self.effective_grade, INCREMENT_MATRIX['D'])
        if self.increment_group == 'worker':
            # Worker: fixed promotion amount (₹400/300/200/100/0/0 per month × 12)
            return round(row['worker_promo_monthly'] * 12, 2)
        # Staff: promotion % strictly from the policy table (A+5 / A4 / B+3 / B2 / C0 / D0)
        return round(float(self.current_ctc) * row['promotion_pct'] / 100, 2)

    @property
    def effective_promotion_pct(self):
        """Promotion increase as % of current CTC (0 if not promoted; derived for workers)."""
        if not self.promoted:
            return 0.0
        cur = float(self.current_ctc) or 0
        return round(self.promotion_amount / cur * 100, 2) if cur else 0.0

    @property
    def management_discretion_amount(self):
        return round(float(self.current_ctc) * float(self.management_discretion_pct) / 100, 2)

    @property
    def sustained_pct(self):
        """Grade-based sustained-performance % (only when the sustained checkpoint is met)."""
        if not self.sustained_performance:
            return 0.0
        row = INCREMENT_MATRIX.get(self.effective_grade, INCREMENT_MATRIX['D'])
        return float(row['sustained_pct'])

    @property
    def sustained_amount(self):
        return round(float(self.current_ctc) * self.sustained_pct / 100, 2)

    @property
    def reward_payout(self):
        """Special (one-time) reward ₹ — ENFORCED: capped at the band's max range (M/O/W).
        C/D bands have no fixed range (Director/MD discretion) so any amount is allowed."""
        if not self.on_time_reward:
            return 0.0
        amt = float(self.reward_amount or 0)
        rng = self.special_reward_range
        if rng:
            return min(max(amt, 0.0), float(rng[1]))
        return max(amt, 0.0)

    @property
    def salary_correction_allowed(self):
        """Policy notes 1 & 3: correction is allowed ONLY for A+/A/B+/B grades and NOT when promoted."""
        return (not self.promoted) and self.effective_grade in ('A+', 'A', 'B+', 'B')

    @property
    def salary_correction_amount(self):
        """ENFORCED: correction applies only when policy allows it (A+/A/B+/B & not promoted)."""
        if not self.salary_correction_allowed:
            return 0.0
        return float(self.salary_correction or 0)

    @property
    def merit_eligible(self):
        """Policy eligibility: joined on/before 01-Oct (prior FY). Informational — management may override."""
        if not self.date_of_joining:
            return True
        from datetime import date
        return self.date_of_joining <= date(2025, 10, 1)

    @property
    def new_ctc(self):
        """Revised (recurring) CTC = current + increment + promotion + mgmt-discretion%
        + sustained + salary/market correction (₹).
        NOTE: Special/On-Time Reward is a ONE-TIME payout and is NOT part of CTC."""
        cur = float(self.current_ctc)
        return round(cur + self.increment_amount + self.service_adjustment_amount
                     + self.promotion_amount + self.management_discretion_amount
                     + self.sustained_amount + self.salary_correction_amount, 2)

    @property
    def new_ctc_monthly(self):
        return round(self.new_ctc / 12, 2)

    @property
    def total_impact_pct(self):
        """Recurring CTC hike % (excludes the one-time special reward)."""
        cur = float(self.current_ctc) or 0
        total = (self.increment_amount + self.service_adjustment_amount + self.promotion_amount
                 + self.management_discretion_amount + self.sustained_amount
                 + self.salary_correction_amount)
        return round(total / cur * 100, 2) if cur else 0.0

    @property
    def age(self):
        if not self.date_of_birth:
            return None
        from datetime import date
        today = date.today()
        return today.year - self.date_of_birth.year - (
            (today.month, today.day) < (self.date_of_birth.month, self.date_of_birth.day)
        )

    @property
    def tenure_years(self):
        if not self.date_of_joining:
            return None
        from datetime import date
        today = date.today()
        return today.year - self.date_of_joining.year - (
            (today.month, today.day) < (self.date_of_joining.month, self.date_of_joining.day)
        )

    @property
    def tenure_display(self):
        """Tenure as 'X years Y months', as on the appraisal cycle end (31-Mar-2026) —
        matching the Excel's own "Tenure in APIS as on 31st Mar-2026" column."""
        if not self.date_of_joining:
            return None
        ref = APPRAISAL_CYCLE_END
        doj = self.date_of_joining
        years = ref.year - doj.year
        months = ref.month - doj.month
        if ref.day < doj.day:
            months -= 1
        if months < 0:
            years -= 1
            months += 12
        years = max(0, years)
        parts = []
        if years: parts.append(f"{years} year{'s' if years != 1 else ''}")
        parts.append(f"{months} month{'s' if months != 1 else ''}")
        return ' '.join(parts)


class PMSAuditLog(models.Model):
    """Tracks every change made to an employee record."""
    employee    = models.ForeignKey(PMSEmployee, on_delete=models.CASCADE, related_name='audit_logs')
    field       = models.CharField(max_length=100)
    old_value   = models.TextField(blank=True)
    new_value   = models.TextField(blank=True)
    changed_by  = models.CharField(max_length=200, blank=True, default='HR Admin')
    timestamp   = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['-timestamp']


class PMSSettings(models.Model):
    """Singleton settings for PMS. Holds the company-wide Management Score that
    applies equally to every employee (management reviews the whole company as one)."""
    management_score = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    updated_at       = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name_plural = 'PMS Settings'

    @classmethod
    def get_solo(cls):
        obj = cls.objects.first()
        if obj is None:
            obj = cls.objects.create()
        return obj


class OfferLetter(models.Model):
    """Tracks generated offer/appraisal (CTC revision) letters for employees."""
    LETTER_TYPE_CHOICES = [
        ('increment', 'Increment Letter'),
        ('promotion', 'Promotion Letter'),
        ('redesignation', 'Redesignation Letter'),
        ('combined', 'Combined Promotion & Increment Letter'),
    ]

    # Standalone system — NOT tied to PMS. Employee data comes straight from the
    # uploaded Excel. The optional FK is kept only for backward compatibility.
    employee       = models.ForeignKey(PMSEmployee, on_delete=models.SET_NULL, related_name='offer_letters', null=True, blank=True)
    employee_code  = models.CharField(max_length=50, blank=True)
    employee_name  = models.CharField(max_length=200, blank=True)
    letter_type    = models.CharField(max_length=20, choices=LETTER_TYPE_CHOICES, default='increment')
    current_ctc    = models.DecimalField(max_digits=14, decimal_places=2)
    new_ctc        = models.DecimalField(max_digits=14, decimal_places=2)
    increment_pct  = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    promotion_pct  = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    effective_date = models.DateField()
    # The date PRINTED on the letter, which is not the date the PDF was made.
    # A letter reissued in October because a figure was corrected still has to
    # read 31 July 2026 -- the day it was given to everybody -- or the reissued
    # copy contradicts the one already in the employee's file. Null means the
    # letter was made before this was recorded; those fall back to the day of
    # generation, which is what they already said.
    letter_date    = models.DateField(null=True, blank=True)
    old_designation = models.CharField(max_length=200, blank=True)
    new_designation = models.CharField(max_length=200, blank=True)
    performance_rating = models.CharField(max_length=100, blank=True)
    grade_label    = models.CharField(max_length=100, blank=True)
    salutation     = models.CharField(max_length=20, blank=True)   # Mr./Ms./Mr/Ms/Mrs
    assessment     = models.CharField(max_length=100, blank=True)  # e.g. "Strong Performer"
    # Annexure-A (Compensation Break-up) extra employee details + component amounts
    function       = models.CharField(max_length=200, blank=True)
    cadre          = models.CharField(max_length=100, blank=True)
    grade          = models.CharField(max_length=100, blank=True)
    date_of_joining = models.CharField(max_length=50, blank=True)
    work_location  = models.CharField(max_length=200, blank=True)
    salary_breakup = models.JSONField(default=dict, blank=True)  # {component_key: amount}
    special_reward = models.DecimalField(max_digits=14, decimal_places=2, default=0)  # one-time, NOT in CTC
    special_reward_note = models.CharField(max_length=300, blank=True)
    pdf_file       = models.FileField(upload_to='offer_letters/', null=True, blank=True)
    email_sent     = models.BooleanField(default=False)
    email_sent_at  = models.DateTimeField(null=True, blank=True)
    email_address  = models.EmailField(blank=True)
    status         = models.CharField(max_length=20, default='pending',
                                      choices=[('pending', 'Pending'), ('sent', 'Sent'), ('failed', 'Failed')])
    batch_id       = models.CharField(max_length=50, blank=True, db_index=True)
    department     = models.CharField(max_length=200, blank=True, db_index=True)
    created_at     = models.DateTimeField(auto_now_add=True)
    updated_at     = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        who = self.employee_name or (self.employee.name if self.employee else self.employee_code)
        return f"{who} - {self.letter_type.title()}"


class WarningLetter(models.Model):
    """Tracks generated disciplinary/warning letters.

    Second component of the Letters Generator (alongside OfferLetter, which
    handles appraisal/CTC-revision letters). Deliberately a SEPARATE table
    rather than a shared one: warning letters carry entirely different fields
    (incident, corrective action, response deadline) and must never be mixed
    into appraisal history or the appraisal ZIP export.

    Standalone — employee data comes straight from the form/uploaded Excel.
    The optional FK is kept only for convenience linking."""
    WARNING_TYPE_CHOICES = [
        ('verbal',      'Verbal Warning'),
        ('first',       'First Written Warning'),
        ('second',      'Second Written Warning'),
        ('final',       'Final Warning'),
        ('show_cause',  'Show Cause Notice'),
        # Not a warning. A performance conversation with the frontline sales
        # team, kept in this table because the flow around it is identical.
        ('sales_advisory', 'Sales Performance Advisory & Expectations Letter'),
    ]

    # db_constraint=False: PMSEmployee.id is a plain int in the live DB but a
    # historical migration-state mismatch means Django wants to create this FK
    # as bigint, which MySQL 8 rejects (error 3780) since column types must
    # match under a real constraint. This field is never actually written
    # (every create() call passes employee=None; identity comes from
    # employee_code/employee_name copied straight from the upload), so there
    # is nothing to lose by making it a logical-only relation.
    employee        = models.ForeignKey(PMSEmployee, on_delete=models.SET_NULL,
                                        related_name='warning_letters', null=True, blank=True,
                                        db_constraint=False)
    employee_code   = models.CharField(max_length=50, blank=True)
    employee_name   = models.CharField(max_length=200, blank=True)
    salutation      = models.CharField(max_length=20, blank=True)     # Mr./Ms.
    designation     = models.CharField(max_length=200, blank=True)
    department      = models.CharField(max_length=200, blank=True, db_index=True)
    function        = models.CharField(max_length=200, blank=True)
    grade           = models.CharField(max_length=100, blank=True)
    cadre           = models.CharField(max_length=100, blank=True)
    date_of_joining = models.CharField(max_length=50, blank=True)
    work_location   = models.CharField(max_length=200, blank=True)
    reporting_manager = models.CharField(max_length=200, blank=True)

    warning_type    = models.CharField(max_length=20, choices=WARNING_TYPE_CHOICES, default='first')
    # Free-text override — set when HR needs a heading the fixed choices above
    # don't cover. Takes precedence over warning_type in the rendered letter.
    warning_type_label = models.CharField(max_length=150, blank=True)
    subject         = models.CharField(max_length=300, blank=True)
    incident_date   = models.CharField(max_length=50, blank=True)
    incident_description = models.TextField(blank=True)
    previous_warning_ref = models.CharField(max_length=300, blank=True)
    corrective_action = models.TextField(blank=True)
    response_due_days = models.IntegerField(default=0)   # 0 = no response deadline
    letter_date     = models.DateField()
    issued_by       = models.CharField(max_length=200, blank=True)
    issued_by_designation = models.CharField(max_length=300, blank=True)
    remarks         = models.TextField(blank=True)
    # Anything the final approved format needs that isn't a column above —
    # avoids a migration per wording tweak while the format is being finalised.
    extra_fields    = models.JSONField(default=dict, blank=True)

    pdf_file        = models.FileField(upload_to='warning_letters/', null=True, blank=True)
    email_sent      = models.BooleanField(default=False)
    email_sent_at   = models.DateTimeField(null=True, blank=True)
    email_address   = models.EmailField(blank=True)
    # Comma/semicolon-separated CC recipients (reporting manager, HOD, P&C...).
    # Plain text rather than a related table: it is per-letter, free-form, and
    # never queried on — a join would buy nothing.
    cc_emails       = models.TextField(blank=True)
    status          = models.CharField(max_length=20, default='pending',
                                       choices=[('pending', 'Pending'), ('sent', 'Sent'), ('failed', 'Failed')])
    batch_id        = models.CharField(max_length=50, blank=True, db_index=True)
    created_at      = models.DateTimeField(auto_now_add=True)
    updated_at      = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']

    @property
    def cc_list(self):
        """cc_emails split into a clean list of addresses."""
        raw = (self.cc_emails or '').replace(';', ',').replace('\n', ',')
        return [e.strip() for e in raw.split(',') if e.strip()]

    @property
    def type_label(self):
        """Heading shown on the letter — free-text override wins over the choice."""
        return self.warning_type_label.strip() or self.get_warning_type_display()

    def __str__(self):
        who = self.employee_name or self.employee_code
        return f"{who} - {self.type_label}"


class WarningLetterBatch(models.Model):
    """Bulk warning-letter run progress — mirrors OfferLetterBatch so the UI can
    poll the same way while letters are produced in a background thread."""
    batch_id    = models.CharField(max_length=50, unique=True, db_index=True)
    total       = models.IntegerField(default=0)
    processed   = models.IntegerField(default=0)
    generated   = models.IntegerField(default=0)
    emailed     = models.IntegerField(default=0)
    failed      = models.IntegerField(default=0)
    send_emails = models.BooleanField(default=False)
    status      = models.CharField(max_length=20, default='running')  # running / completed / error
    errors      = models.JSONField(default=list, blank=True)
    created_at  = models.DateTimeField(auto_now_add=True)
    updated_at  = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f"WarningBatch {self.batch_id} — {self.processed}/{self.total} ({self.status})"


class OfferLetterBatch(models.Model):
    """Tracks a bulk offer-letter generation run so the UI can poll progress
    while the letters are produced in a background thread."""
    batch_id    = models.CharField(max_length=50, unique=True, db_index=True)
    total       = models.IntegerField(default=0)
    processed   = models.IntegerField(default=0)
    generated   = models.IntegerField(default=0)
    emailed     = models.IntegerField(default=0)
    failed      = models.IntegerField(default=0)
    send_emails = models.BooleanField(default=False)
    status      = models.CharField(max_length=20, default='running')  # running / completed / error
    errors      = models.JSONField(default=list, blank=True)
    created_at  = models.DateTimeField(auto_now_add=True)
    updated_at  = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f"Batch {self.batch_id} — {self.processed}/{self.total} ({self.status})"


class ArrearsLetter(models.Model):
    """One person's Arrears Compensation Structure.

    Sibling of OfferLetter and deliberately the same shape, because the flow
    around it is the same one: upload a sheet, generate a PDF each, optionally
    mail them, keep a record of what went where.

    What it holds that OfferLetter does not is the arrears breakup itself -
    stored as JSON keyed by the component keys in arrears_letter.py rather
    than as twenty columns, so adding a component is a change in one list and
    not a migration.
    """

    # Explicit AutoField, matching every other pms table. Left implicit it
    # resolves to BigAutoField, and any future ForeignKey between these and
    # the int-keyed pms tables would fail on MySQL with an incompatible
    # constraint - which is precisely how this migration first broke.
    id = models.AutoField(primary_key=True)

    # No ForeignKey to PMSEmployee on purpose. It was never read - the code
    # and name below are what the document carries - and on MySQL the FK
    # column came out bigint against pms_pmsemployee.id's int, which is
    # exactly the incompatible-constraint failure that killed the deploy.
    # A statement is a snapshot anyway: it must keep saying what it said even
    # if the employee row is later edited or removed.
    employee_code  = models.CharField(max_length=50, blank=True, db_index=True)
    employee_name  = models.CharField(max_length=200, blank=True)
    email_address  = models.EmailField(blank=True)

    department     = models.CharField(max_length=200, blank=True, db_index=True)
    designation    = models.CharField(max_length=200, blank=True)
    cadre          = models.CharField(max_length=100, blank=True)
    grade          = models.CharField(max_length=100, blank=True)
    paid_days      = models.CharField(max_length=50, blank=True)

    # What the arrears are for - "Apr 2026 to Aug 2026". Free text because
    # arrears periods are irregular and a date range would imply otherwise.
    period         = models.CharField(max_length=120, blank=True)

    # {component_key: amount}, keyed to ARREARS_COMPONENTS.
    salary_breakup = models.JSONField(default=dict, blank=True)

    # {component_key: {'old': x, 'new': y}} - the master salary structure
    # before and after the revision. Not itself an arrears figure: it is the
    # reference the monthly earned amounts are read against.
    master_breakup = models.JSONField(default=dict, blank=True)

    # The month-wise distribution, in the order the sheet listed it:
    # [{'month': 'Apr 2026', 'present_days': '30',
    #   'components': {key: {'old': x, 'new': y}}}, ...]
    #
    # A list, not a dict keyed by month, because the order the arrears period
    # runs in is information and a dict would not preserve it. Present days
    # stays a string for the same reason paid_days does - sheets carry '30',
    # '30.0' and 'NA', and a document must print what was entered.
    monthly_breakup = models.JSONField(default=list, blank=True)

    # Every subtotal, frozen at generation time. The PDF that was sent must
    # keep saying what it said, even if the component list changes later.
    totals         = models.JSONField(default=dict, blank=True)

    pdf_file       = models.FileField(upload_to='arrears_letters/', null=True, blank=True)
    email_sent     = models.BooleanField(default=False)
    email_sent_at  = models.DateTimeField(null=True, blank=True)
    status         = models.CharField(max_length=20, default='pending')  # pending/generated/sent/failed
    error_message  = models.TextField(blank=True)

    batch_id       = models.CharField(max_length=50, blank=True, db_index=True)
    created_at     = models.DateTimeField(auto_now_add=True)
    updated_at     = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'Arrears — {self.employee_name} ({self.employee_code})'


class ArrearsLetterBatch(models.Model):
    """Progress of one bulk arrears run, polled by the UI while it works."""

    # Explicit AutoField, matching every other pms table. Left implicit it
    # resolves to BigAutoField, and any future ForeignKey between these and
    # the int-keyed pms tables would fail on MySQL with an incompatible
    # constraint - which is precisely how this migration first broke.
    id = models.AutoField(primary_key=True)
    batch_id    = models.CharField(max_length=50, unique=True, db_index=True)
    total       = models.IntegerField(default=0)
    processed   = models.IntegerField(default=0)
    generated   = models.IntegerField(default=0)
    emailed     = models.IntegerField(default=0)
    failed      = models.IntegerField(default=0)
    send_emails = models.BooleanField(default=False)
    status      = models.CharField(max_length=20, default='running')
    errors      = models.JSONField(default=list, blank=True)
    created_at  = models.DateTimeField(auto_now_add=True)
    updated_at  = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'Arrears batch {self.batch_id} — {self.processed}/{self.total} ({self.status})'


class WelcomeAboard(models.Model):
    """One new-joiner announcement — the Welcome Aboard poster.

    The fourth Letters Generator table, and the only one whose row is not a
    document sent TO the person it names. It is an announcement about them,
    circulated to the company, so what is tracked is different: who it went
    to and how many, not whether that one employee acknowledged it.

    Deliberately its own table rather than another flavour of WarningLetter or
    OfferLetter: it carries a photograph, has no salary or incident, and must
    never appear in an appraisal history or a disciplinary ZIP.
    """
    # Explicit AutoField for the same reason as the arrears tables: the live
    # MySQL schema has int primary keys and a default bigint would not match.
    id = models.AutoField(primary_key=True)

    employee_code   = models.CharField(max_length=50, blank=True, db_index=True)
    employee_name   = models.CharField(max_length=200)
    salutation      = models.CharField(max_length=20, blank=True, default='Mr.')
    designation     = models.CharField(max_length=200, blank=True)
    department      = models.CharField(max_length=200, blank=True, db_index=True)
    location        = models.CharField(max_length=200, blank=True)
    reports_to      = models.CharField(max_length=300, blank=True)
    effective_date  = models.DateField(null=True, blank=True)
    # The date printed on the poster's strip, which is the day it is announced
    # — not always the day it was generated, and not the joining date.
    letter_date     = models.DateField()

    qualification   = models.CharField(max_length=300, blank=True)
    institute       = models.CharField(max_length=300, blank=True)
    experience_years = models.CharField(max_length=20, blank=True)
    experience_areas = models.TextField(blank=True)
    previous_companies = models.TextField(blank=True)
    last_domain     = models.CharField(max_length=200, blank=True)
    last_company    = models.CharField(max_length=300, blank=True)
    last_role       = models.CharField(max_length=300, blank=True)

    email           = models.CharField(max_length=254, blank=True)
    mobile          = models.CharField(max_length=50, blank=True)
    hr_buddy        = models.CharField(max_length=300, blank=True)
    # No office_city column: the footer is the company's identity, the same on
    # every announcement, and lives as a constant in welcome_aboard.py.

    # Replaces the auto-written middle of the announcement when People &
    # Culture need wording the fields cannot express. Kept rather than making
    # them edit the generated PDF somewhere else.
    custom_body     = models.TextField(blank=True)

    photo           = models.ImageField(upload_to='welcome_aboard/photos/', null=True, blank=True)
    pdf_file        = models.FileField(upload_to='welcome_aboard/', null=True, blank=True)

    # Who it was circulated to. Stored as text rather than a relation: the
    # list is a historical fact about one send, and must not change when
    # somebody later leaves the company.
    recipients      = models.TextField(blank=True)
    recipient_count = models.IntegerField(default=0)
    email_sent      = models.BooleanField(default=False)
    email_sent_at   = models.DateTimeField(null=True, blank=True)
    error_message   = models.TextField(blank=True)
    status          = models.CharField(max_length=20, default='pending')  # pending/generated/sent/failed

    created_by      = models.CharField(max_length=254, blank=True)
    created_at      = models.DateTimeField(auto_now_add=True)
    updated_at      = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'Welcome Aboard — {self.employee_name} ({self.designation})'

    @property
    def recipient_list(self):
        """The stored recipients as a list, for the history view."""
        return [e.strip() for e in (self.recipients or '').replace(';', ',').split(',')
                if e.strip()]

    def as_dict(self):
        """Every field the renderers read, in one place.

        The PDF, the preview and the email all take a plain dict, so a field
        added to the poster is wired up here once instead of in three call
        sites that could drift apart.
        """
        return {
            'employee_code': self.employee_code, 'employee_name': self.employee_name,
            'salutation': self.salutation, 'designation': self.designation,
            'department': self.department, 'location': self.location,
            'reports_to': self.reports_to, 'effective_date': self.effective_date,
            'letter_date': self.letter_date, 'qualification': self.qualification,
            'institute': self.institute, 'experience_years': self.experience_years,
            'experience_areas': self.experience_areas,
            'previous_companies': self.previous_companies,
            'last_domain': self.last_domain, 'last_company': self.last_company,
            'last_role': self.last_role, 'email': self.email, 'mobile': self.mobile,
            'hr_buddy': self.hr_buddy, 'custom_body': self.custom_body,
        }
# ── FSSAI licence reminders (Letters Generator) ──────────────────────────────
# The customer sheet exported from the ERP is uploaded here; a daily job reads
# the latest upload and mails a fixed list of people the customers whose FSSAI
# licence has expired or runs out within FSSAI_WARN_DAYS. See pms/fssai.py.

class FssaiCustomer(models.Model):
    """One row of the most recent upload. An upload replaces the whole table:
    the sheet is the current list, so a customer missing from it is no longer
    one we chase."""
    id = models.AutoField(primary_key=True)
    code          = models.CharField(max_length=50, db_index=True)
    name          = models.CharField(max_length=255)
    city          = models.CharField(max_length=120, blank=True)
    posting_group = models.CharField(max_length=60, blank=True)
    price_group   = models.CharField(max_length=60, blank=True)
    start_date    = models.DateField(null=True, blank=True)
    end_date      = models.DateField(db_index=True)

    class Meta:
        ordering = ['end_date', 'code']

    def __str__(self):
        return f'{self.code} {self.name} (ends {self.end_date})'


class FssaiReminderConfig(models.Model):
    """Single row (pk=1): who is mailed, who signs it, whether the daily run is
    on, and what the current customer list came from."""
    id = models.AutoField(primary_key=True)
    # [{"name": "...", "email": "..."}] - each gets their own "Dear <name>" mail.
    recipients   = models.JSONField(default=list, blank=True)
    # ["a@x.com", ...] - copied once, on the first recipient's mail, so each
    # CC'd person receives exactly one copy however many recipients there are.
    cc           = models.JSONField(default=list, blank=True)
    signed_by    = models.CharField(max_length=120, blank=True)
    auto_enabled = models.BooleanField(default=False)
    file_name    = models.CharField(max_length=255, blank=True)
    uploaded_by  = models.CharField(max_length=200, blank=True)
    uploaded_at  = models.DateTimeField(null=True, blank=True)
    row_count    = models.IntegerField(default=0)
    updated_at   = models.DateTimeField(auto_now=True)

    @classmethod
    def get(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj


class FssaiMailLog(models.Model):
    """One send - by the daily job, by a person, or a test to oneself."""
    KINDS = [('auto', 'Daily job'), ('manual', 'Sent now'), ('test', 'Test to self')]
    id = models.AutoField(primary_key=True)
    kind           = models.CharField(max_length=10, choices=KINDS)
    for_date       = models.DateField(db_index=True)
    sent_at        = models.DateTimeField(auto_now_add=True)
    sent_by        = models.CharField(max_length=200, blank=True)
    recipients     = models.JSONField(default=list, blank=True)
    cc             = models.JSONField(default=list, blank=True)
    expired_count  = models.IntegerField(default=0)
    expiring_count = models.IntegerField(default=0)
    ok             = models.BooleanField(default=False)
    error          = models.TextField(blank=True)

    class Meta:
        ordering = ['-sent_at']


class PoReceiptLine(models.Model):
    """One purchase line of the most recent PO upload (pms/po_reminder.py).
    An upload replaces the whole table: the sheet is the current list."""
    id = models.AutoField(primary_key=True)
    vendor_name   = models.CharField(max_length=255)
    status        = models.CharField(max_length=60, blank=True)
    item_no       = models.CharField(max_length=50, blank=True)
    description   = models.CharField(max_length=255, blank=True)
    order_date    = models.DateField(null=True, blank=True)
    expected_date = models.DateField(db_index=True)

    class Meta:
        ordering = ['expected_date', 'vendor_name', 'item_no']

    def __str__(self):
        return f'{self.vendor_name} {self.item_no} (expected {self.expected_date})'


class PoReminderConfig(models.Model):
    """Single row (pk=1): who is mailed, CC, whether the daily run is on, and
    what the current PO list came from."""
    id = models.AutoField(primary_key=True)
    recipients   = models.JSONField(default=list, blank=True)   # [{"name", "email"}]
    cc           = models.JSONField(default=list, blank=True)   # on the first mail only
    auto_enabled = models.BooleanField(default=False)
    file_name    = models.CharField(max_length=255, blank=True)
    uploaded_by  = models.CharField(max_length=200, blank=True)
    uploaded_at  = models.DateTimeField(null=True, blank=True)
    row_count    = models.IntegerField(default=0)
    updated_at   = models.DateTimeField(auto_now=True)

    @classmethod
    def get(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj


class PoMailLog(models.Model):
    """One PO reminder send - by the daily job, by a person, or a test."""
    KINDS = [('auto', 'Daily job'), ('manual', 'Sent now'), ('test', 'Test to self')]
    id = models.AutoField(primary_key=True)
    kind          = models.CharField(max_length=10, choices=KINDS)
    for_date      = models.DateField(db_index=True)
    sent_at       = models.DateTimeField(auto_now_add=True)
    sent_by       = models.CharField(max_length=200, blank=True)
    recipients    = models.JSONField(default=list, blank=True)
    cc            = models.JSONField(default=list, blank=True)
    overdue_count = models.IntegerField(default=0)
    due_count     = models.IntegerField(default=0)
    ok            = models.BooleanField(default=False)
    error         = models.TextField(blank=True)

    class Meta:
        ordering = ['-sent_at']


class StarsCertificate(models.Model):
    """One S.T.A.R.S Award certificate — 'Strive to Achieve Record Sales'.

    Fourth Letters Generator table, beside OfferLetter (appraisal),
    WarningLetter (disciplinary) and ArrearsLetter. Separate for the same
    reason those are: it carries an achievement percentage, a month and a
    channel, and mixing a monthly sales award into appraisal history would
    put it in the appraisal ZIP export.

    Standalone — the winner's details come from the form or the uploaded
    sheet, exactly as the warning letters do. There is no FK to PMSEmployee
    because most of the sales force this is awarded to is identified by the
    code on the sales sheet rather than by a PMS row.
    """
    from .stars_certificate import CHANNEL_CHOICES as _CHANNEL_CHOICES

    CHANNEL_CHOICES = _CHANNEL_CHOICES

    employee_code   = models.CharField(max_length=50, blank=True, db_index=True)
    employee_name   = models.CharField(max_length=200, blank=True)
    # Mr. / Ms. — used in the mail's "Dear Mr. Gouri Shankar," only. The
    # certificate itself prints the bare name, exactly as the approved artwork
    # does, so a blank salutation costs nothing on the PDF.
    salutation      = models.CharField(max_length=20, blank=True)
    designation     = models.CharField(max_length=200, blank=True)
    department      = models.CharField(max_length=200, blank=True)
    work_location   = models.CharField(max_length=200, blank=True)
    reporting_manager = models.CharField(max_length=200, blank=True)

    # General Trade / Alternate Channels. Decides which National Sales Head's
    # signature is printed, which is the only way the two certificates differ.
    channel         = models.CharField(max_length=10, choices=CHANNEL_CHOICES,
                                       default='gt', db_index=True)
    # The award month as text, printed verbatim ('July 2026'). Text and not a
    # DateField because the certificate's own blank says "Month:" — a quarter
    # or a campaign name belongs there just as legitimately as a month, and a
    # date column would force one of those to be invented as the 1st.
    award_month     = models.CharField(max_length=60, blank=True, db_index=True)
    # Stored as typed ('105', '104.5'). The % sign is part of the artwork.
    achievement_percent = models.CharField(max_length=20, blank=True)
    # Overrides the printed sentence outright. Exists so People & Culture can
    # reword the citation without a release.
    citation        = models.TextField(blank=True)
    remarks         = models.TextField(blank=True)

    pdf_file        = models.FileField(upload_to='stars_certificates/', null=True, blank=True)
    email_sent      = models.BooleanField(default=False)
    email_sent_at   = models.DateTimeField(null=True, blank=True)
    email_address   = models.EmailField(blank=True)
    # Comma/semicolon-separated CC recipients (reporting manager, the National
    # Sales Head, P&C). Plain text, never queried on — same call as the
    # warning letters.
    cc_emails       = models.TextField(blank=True)
    status          = models.CharField(max_length=20, default='pending',
                                       choices=[('pending', 'Pending'), ('sent', 'Sent'),
                                                ('failed', 'Failed')])
    batch_id        = models.CharField(max_length=50, blank=True, db_index=True)
    created_at      = models.DateTimeField(auto_now_add=True)
    updated_at      = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']

    @property
    def cc_list(self):
        """cc_emails split into a clean list of addresses."""
        raw = (self.cc_emails or '').replace(';', ',').replace('\n', ',')
        return [e.strip() for e in raw.split(',') if e.strip()]

    @property
    def channel_label(self):
        return self.get_channel_display()

    def __str__(self):
        who = self.employee_name or self.employee_code
        return f"{who} - STARS {self.award_month or ''}".strip()


class StarsCertificateBatch(models.Model):
    """Bulk S.T.A.R.S run progress — mirrors WarningLetterBatch so the UI can
    poll it the same way while certificates are produced on a background
    thread."""
    batch_id    = models.CharField(max_length=50, unique=True, db_index=True)
    total       = models.IntegerField(default=0)
    processed   = models.IntegerField(default=0)
    generated   = models.IntegerField(default=0)
    emailed     = models.IntegerField(default=0)
    failed      = models.IntegerField(default=0)
    send_emails = models.BooleanField(default=False)
    status      = models.CharField(max_length=20, default='running')  # running / completed / error
    errors      = models.JSONField(default=list, blank=True)
    created_at  = models.DateTimeField(auto_now_add=True)
    updated_at  = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f"StarsBatch {self.batch_id} — {self.processed}/{self.total} ({self.status})"
