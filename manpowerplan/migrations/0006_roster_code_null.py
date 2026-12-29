"""The code-less roster row carries NULL, and the unique index is real.

`0005` shipped the constraint as `UniqueConstraint(fields=['fy', 'code'],
condition=~Q(code=''))`, which SQLite builds and **MySQL does not**. Applying
0005 on QA said so plainly and carried on:

    manpowerplan.RosterEntry: (models.W036) MySQL does not support unique
    constraints with conditions. A constraint won't be created.

So the protection existed on a developer machine and on neither server -- the
local test proving a code cannot be used twice was proving something about
SQLite. NULL is distinct to a unique index on every backend we run, so the
condition is dropped and the code-less rows carry NULL instead.

Nothing is lost: a blank code and a missing code were always the same fact.
"""
from django.db import migrations, models


def blanks_to_null(apps, schema_editor):
    apps.get_model('manpowerplan', 'RosterEntry').objects.filter(code='').update(code=None)


def null_to_blanks(apps, schema_editor):
    apps.get_model('manpowerplan', 'RosterEntry').objects.filter(code=None).update(code='')


class Migration(migrations.Migration):

    dependencies = [('manpowerplan', '0005_rosterentry')]

    operations = [
        migrations.RemoveConstraint(model_name='rosterentry', name='mpp_roster_code_once'),
        migrations.AlterField(
            model_name='rosterentry',
            name='code',
            field=models.CharField(blank=True, db_index=True, max_length=40, null=True),
        ),
        migrations.RunPython(blanks_to_null, null_to_blanks),
        migrations.AddConstraint(
            model_name='rosterentry',
            constraint=models.UniqueConstraint(fields=('fy', 'code'),
                                               name='mpp_roster_code_once'),
        ),
    ]
