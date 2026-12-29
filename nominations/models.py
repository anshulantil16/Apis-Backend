from django.db import models
from django.utils import timezone

from accounts.models import PortalUser

# The eight values a colleague is nominated for: the six of UPLIFT, and two
# more. The key is what is stored; letter, name and meaning are what the page
# prints. Order is the order of the cards on the page and of the columns in
# the Excel.
#
# **Commitment and Creativity carry `Co` and `Cr`, not a `+` sign.** Both
# begin with C, which is why they were originally drawn as a plus: they sit
# outside the UPLIFT acronym and a single letter cannot tell them apart. Two
# letters can, so all eight now read as marks of the same kind and the page
# draws them identically. `in_uplift` is what still records the distinction,
# for the one place it is worth saying out loud - the value's own popup.
VALUES = [
    {'key': 'unity',          'letter': 'U',  'name': 'Unity',             'in_uplift': True,  'meaning': 'Helps other teams without being asked'},
    {'key': 'passion',        'letter': 'P',  'name': 'Passion',           'in_uplift': True,  'meaning': 'Brings energy and takes pride in the work'},
    {'key': 'learning',       'letter': 'L',  'name': 'Learning',          'in_uplift': True,  'meaning': 'Picks up new skills and teaches others'},
    {'key': 'integrity',      'letter': 'I',  'name': 'Integrity',         'in_uplift': True,  'meaning': 'Does the right thing, even when no one is watching'},
    {'key': 'customer',       'letter': 'F',  'name': 'Focus on customer', 'in_uplift': True,  'meaning': 'Protects quality, delivery and trust'},
    {'key': 'transformation', 'letter': 'T',  'name': 'Transformation',    'in_uplift': True,  'meaning': 'Improves a process or welcomes change'},
    {'key': 'commitment',     'letter': 'Co', 'name': 'Commitment',        'in_uplift': False, 'meaning': 'Keeps promises and finishes the job'},
    {'key': 'creativity',     'letter': 'Cr', 'name': 'Creativity',        'in_uplift': False, 'meaning': 'Finds a smarter way'},
]
VALUE_KEYS = [v['key'] for v in VALUES]

MIN_NOMINEES = 2
# Eight, set on 29-12-2026 by request. It has been six (a guess made before
# the launch plan existed) and then ten (the plan's own "Nominate up to 10
# colleagues"); eight is the number actually wanted. **The server is the
# authority and every screen mirrors it off the form payload**, so this one
# line is the whole change -- nothing hard-codes a number, which is why the
# last two changes were also a single line each. Keep it that way.
MAX_NOMINEES = 8
MAX_VALUES = 4          # ticked per person nominated (at least one)
# "Add one line on what they did." A reason is optional -- a nomination
# without one is still a nomination and refusing it would cost more
# nominations than the reasons are worth -- but it is the thing worth
# reading out at the review, so it is asked for on every card.
MAX_REASON = 300
MAX_RESOLUTION = 500


class Nomination(models.Model):
    """One person nominating one colleague in one month, with the values
    (1 to MAX_VALUES of VALUE_KEYS) they are nominated for.

    A round's nominations are saved as a set - MIN_NOMINEES to
    MAX_NOMINEES colleagues, never oneself - in one go, and sending is
    once per round, so the unique constraint below is the whole of "one
    nomination per colleague per round".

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
    # One line on what they actually did. Optional; see MAX_REASON.
    reason = models.CharField(max_length=MAX_REASON, blank=True)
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


class Cycle(models.Model):
    """One month's nomination window: when it opens, the last day to take
    part, and whether the results have been announced.

    **A month with no Cycle row is open and has no closing date**, which is
    how the activity behaved before cycles existed and is therefore what a
    deploy must not change -- nominations already saved on a server keep
    working and nobody is locked out by a table that happens to be empty. A
    superadmin opts into the control by creating a row; absence is not a
    closed door, and a closed door should never be something nobody chose.

    **Results are private until somebody announces them.** The counts say who
    was nominated and how often, which is a thing to be published once and
    deliberately -- not something that leaks out of a half-finished month
    while people are still deciding. Until `announced_at` is set, only the
    `NOMINATIONS_RESULTS` grant (and a superadmin) can read them; after it,
    every signed-in employee can. Announcing is reversible, because the
    commonest reason to announce is a mistake about which month.
    """
    month = models.CharField(max_length=7, unique=True)   # 'YYYY-MM', IST
    title = models.CharField(max_length=200, blank=True)
    opens_on = models.DateField(null=True, blank=True)
    closes_on = models.DateField(null=True, blank=True)

    announced_at = models.DateTimeField(null=True, blank=True)
    # Snapshotted for the same reason the nominations are: whoever announced
    # a month should still be readable once they have left.
    announced_by_name = models.CharField(max_length=200, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-month']

    def __str__(self):
        return f'{self.month}{" (announced)" if self.announced else ""}'

    @property
    def announced(self):
        return self.announced_at is not None

    def is_open(self, day=None):
        """Can somebody nominate today?

        A blank date is 'no bound on that side', so a row with neither is
        open all month -- the same as having no row at all, which is the
        point: setting a title should not accidentally close the window.
        """
        day = day or timezone.localdate()
        if self.opens_on and day < self.opens_on:
            return False
        if self.closes_on and day > self.closes_on:
            return False
        return True

    def why_shut(self, day=None):
        """The sentence to show somebody who cannot take part, or ''."""
        day = day or timezone.localdate()
        if self.opens_on and day < self.opens_on:
            return f'Nominations open on {self.opens_on.strftime("%d %b %Y")}.'
        if self.closes_on and day > self.closes_on:
            return f'Nominations closed on {self.closes_on.strftime("%d %b %Y")}.'
        return ''

    @classmethod
    def for_month(cls, month):
        return cls.objects.filter(month=month).first()


class Resolution(models.Model):
    """One person's answer to the SECOND step: a promise for the year ahead.

    From the launch plan: "Everyone participating also takes one resolution
    for 2027. The one living to the resolution - be it personal or
    professional - will be awarded with a surprise gift on the town hall day
    celebrations March 2027."

    **It is a separate table from Nomination, not a column on it**, because
    it is a different fact about a different person. A nomination is about a
    colleague and there are several of them; a resolution is about
    yourself and there is exactly one. Hanging it off one of the ten
    nomination rows would make "whose resolution is this" depend on which
    colleague happened to be saved first, and clearing one person's
    nominations (`cycles/clear/`) would throw their promise away with them.

    **A row here is an ANSWER, not necessarily a promise.** `joined` is what
    they said when asked whether they wanted to take part in this step at
    all; a declined row carries `joined=False` and blank `text`. Recording
    the no is what stops the page asking the same question forever, and it
    is what makes "answered" a different count from "took one" on the
    participation screen -- a distinction the whole second step rests on.

    **A decline can be changed; a promise cannot.** Saying no is not a
    one-way door -- somebody who said no in the morning and thought better
    of it over lunch should be able to take one -- but a submitted promise
    is sent once, exactly like the nominations. `locked` on the step's form
    is `joined and text`, never the bare existence of a row.

    **There is no "kept it" flag here and there must not be.** The gift is
    decided at a town hall in March by people. What this app holds is
    `ResolutionAward` below -- the decision those people made, written down,
    with the person who wrote it down on the row. That is a minute of a
    meeting, not a judgement the system formed about whether somebody lived
    up to a private promise, and the difference is the whole reason the
    award is its own table rather than a boolean on this one.

    The author is snapshotted for the same reason the nominations are: this
    is read and read out months later, and a rename or a leaver must not
    rewrite or erase it.
    """
    id = models.AutoField(primary_key=True)
    month = models.CharField(max_length=7, db_index=True)      # the round's key
    user = models.ForeignKey(PortalUser, on_delete=models.CASCADE, related_name='resolutions')
    # Blank where they were asked and said no; see the docstring.
    text = models.CharField(max_length=MAX_RESOLUTION, blank=True)
    joined = models.BooleanField(default=True)
    user_name = models.CharField(max_length=200, blank=True)
    user_code = models.CharField(max_length=50, blank=True)
    user_department = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['id']
        constraints = [models.UniqueConstraint(fields=['month', 'user'],
                                               name='one_resolution_a_round')]

    @property
    def took_one(self):
        """They are in the second step with something written down."""
        return bool(self.joined and (self.text or '').strip())

    def __str__(self):
        return f'{self.month}: {self.user_name or self.user_id}'


class ResolutionAward(models.Model):
    """Who won the SECOND step, as decided by people at the town hall.

    The first step's winners are counted -- most nominations for a value,
    most in an office -- so `value_winners()` and `group_winners()` derive
    them and nothing is stored. **The second step's winner cannot be
    counted at all**: nobody votes on a colleague's personal promise and
    there is no figure in this database that could rank one. It is a
    judgement somebody makes out loud in March, so the only honest thing
    this app can do is write it down afterwards and say who wrote it.

    Hence a table rather than a flag on `Resolution`: this row is the
    minute of a meeting (who, why, when, recorded by whom), not the system
    deciding anything about anybody. A boolean called `kept_it` would have
    been the other thing, and that is the line this keeps.

    Several per round is allowed -- the plan says "a surprise gift" and a
    town hall can easily name two people. Uniqueness is per person per
    round, so the same colleague cannot be awarded twice.

    The resolution's words are snapshotted beside the person's, because the
    award is published and read out: it has to still say what they promised
    even if the row it came from is ever cleared.
    """
    id = models.AutoField(primary_key=True)
    month = models.CharField(max_length=7, db_index=True)
    user = models.ForeignKey(PortalUser, on_delete=models.CASCADE, related_name='resolution_awards')
    note = models.CharField(max_length=MAX_RESOLUTION, blank=True)   # why, in the admin's words
    user_name = models.CharField(max_length=200, blank=True)
    user_code = models.CharField(max_length=50, blank=True)
    user_department = models.CharField(max_length=200, blank=True)
    resolution_text = models.CharField(max_length=MAX_RESOLUTION, blank=True)
    decided_at = models.DateTimeField(auto_now_add=True)
    decided_by_name = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ['id']
        constraints = [models.UniqueConstraint(fields=['month', 'user'],
                                               name='one_award_a_person_a_round')]

    def __str__(self):
        return f'{self.month}: {self.user_name or self.user_id} (resolution award)'


def resolution_snapshot(user):
    return {
        'user_name': user.name or '',
        'user_code': user.employee_code or '',
        'user_department': user.department or '',
    }
