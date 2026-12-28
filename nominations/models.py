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
    below is the whole of "one nomination per colleague per month"."""
    id = models.AutoField(primary_key=True)
    month = models.CharField(max_length=7, db_index=True)      # 'YYYY-MM', IST
    nominator = models.ForeignKey(PortalUser, on_delete=models.CASCADE, related_name='nominations_given')
    nominee = models.ForeignKey(PortalUser, on_delete=models.CASCADE, related_name='nominations_received')
    values = models.JSONField(default=list)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['id']
        constraints = [models.UniqueConstraint(fields=['month', 'nominator', 'nominee'],
                                               name='nomination_once_a_month')]

    def __str__(self):
        return f'{self.month}: {self.nominator_id} -> {self.nominee_id}'
