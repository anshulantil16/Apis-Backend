from django.db import models

from accounts.models import PortalUser

# The eight values a colleague is nominated for: UPLIFT, plus two. The key is
# what is stored; letter, name and meaning are what the page prints. Order is
# the order of the columns on the page and in the Excel.
VALUES = [
    {'key': 'unity',          'letter': 'U',    'name': 'Unity',             'meaning': 'Helps other teams without being asked'},
    {'key': 'passion',        'letter': 'P',    'name': 'Passion',           'meaning': 'Brings energy and takes pride in the work'},
    {'key': 'learning',       'letter': 'L',    'name': 'Learning',          'meaning': 'Picks up new skills and teaches others'},
    {'key': 'integrity',      'letter': 'I',    'name': 'Integrity',         'meaning': 'Does the right thing, even when no one is watching'},
    {'key': 'customer',       'letter': 'F',    'name': 'Focus on customer', 'meaning': 'Protects quality, delivery and trust'},
    {'key': 'transformation', 'letter': 'T',    'name': 'Transformation',    'meaning': 'Improves a process or welcomes change'},
    {'key': 'commitment',     'letter': 'Plus', 'name': 'Commitment',        'meaning': 'Keeps promises and finishes the job'},
    {'key': 'creativity',     'letter': 'Plus', 'name': 'Creativity',        'meaning': 'Finds a smarter way'},
]
VALUE_KEYS = [v['key'] for v in VALUES]

MIN_NOMINEES = 2
MAX_NOMINEES = 6
MAX_VALUES = 4          # ticked per person nominated (at least one)


class Nomination(models.Model):
    """One person nominating one colleague in one month, with the values
    (1 to MAX_VALUES of VALUE_KEYS) they are nominated for.

    A month's nominations are saved as a set - 2 to 6 colleagues, never
    oneself - and saving again replaces the set, so the unique constraint
    below is the whole of "one nomination per colleague per month".

    **Both people are snapshotted beside their foreign key**, the same way
    ``accounts.Wish`` snapshots its sender, and for a stronger reason: this
    table is the record of a company-wide activity that gets read, exported
    and announced months later. The FKs alone would make a past month's
    results a live query against today's directory, so an HRMS rename or a
    transfer would quietly rewrite a result that had already been published,
    and deleting an account would CASCADE a closed month's rows out of
    existence. The snapshot is what the Excel and the results screen read;
    the FK is what the uniqueness rule and "my own nominations" need. Both
    are therefore load-bearing and neither replaces the other.
    """
    id = models.AutoField(primary_key=True)
    month = models.CharField(max_length=7, db_index=True)      # 'YYYY-MM', IST
    nominator = models.ForeignKey(PortalUser, on_delete=models.CASCADE, related_name='nominations_given')
    nominee = models.ForeignKey(PortalUser, on_delete=models.CASCADE, related_name='nominations_received')
    values = models.JSONField(default=list)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    # Who these two were at the moment the nomination was saved. Written by
    # the view on every save; see the class docstring for why.
    nominee_name         = models.CharField(max_length=200, blank=True)
    nominee_code         = models.CharField(max_length=50, blank=True)
    nominee_department   = models.CharField(max_length=200, blank=True)
    nominee_designation  = models.CharField(max_length=200, blank=True)
    nominator_name       = models.CharField(max_length=200, blank=True)
    nominator_code       = models.CharField(max_length=50, blank=True)
    nominator_department = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ['id']
        constraints = [models.UniqueConstraint(fields=['month', 'nominator', 'nominee'],
                                               name='nomination_once_a_month')]

    def __str__(self):
        return f'{self.month}: {self.nominator_name or self.nominator_id} -> {self.nominee_name or self.nominee_id}'


def snapshot(nominee, nominator):
    """The seven snapshot columns for a pair of directory rows.

    One function because the view, the backfill migration and the tests must
    all write the same seven fields -- a second copy of this is how a column
    quietly stops being filled in.
    """
    return {
        'nominee_name': nominee.name or '',
        'nominee_code': nominee.employee_code or '',
        'nominee_department': nominee.department or '',
        'nominee_designation': nominee.designation or '',
        'nominator_name': nominator.name or '',
        'nominator_code': nominator.employee_code or '',
        'nominator_department': nominator.department or '',
    }
