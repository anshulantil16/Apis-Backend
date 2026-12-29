"""Keep a copy of who both people were when the nomination was saved.

Adding seven blank CharFields, which is an additive change and safe on MySQL
(nothing is narrowed and nothing is indexed), plus a backfill so rows already
saved before this migration read the same as rows saved after it. Without the
backfill a month's results would be a table of blank names for exactly the
rows that were there first.

The backfill reads the foreign keys, which is the live directory -- that is
the best this can do for a row saved before anything was snapshotted, and it
is right for every row saved recently, which on both servers is all of them.
"""
from django.db import migrations, models


def fill(apps, schema_editor):
    Nomination = apps.get_model('nominations', 'Nomination')
    rows = []
    for n in Nomination.objects.select_related('nominee', 'nominator').all():
        n.nominee_name = n.nominee.name or ''
        n.nominee_code = n.nominee.employee_code or ''
        n.nominee_department = n.nominee.department or ''
        n.nominee_designation = n.nominee.designation or ''
        n.nominator_name = n.nominator.name or ''
        n.nominator_code = n.nominator.employee_code or ''
        n.nominator_department = n.nominator.department or ''
        rows.append(n)
    if rows:
        Nomination.objects.bulk_update(rows, [
            'nominee_name', 'nominee_code', 'nominee_department', 'nominee_designation',
            'nominator_name', 'nominator_code', 'nominator_department'], batch_size=500)


def unfill(apps, schema_editor):
    """Nothing to undo -- the columns themselves go away in the reverse of the
    AddFields below. Present so the migration is reversible at all."""


class Migration(migrations.Migration):

    dependencies = [('nominations', '0001_initial')]

    operations = [
        migrations.AddField(model_name='nomination', name='nominee_name',
                            field=models.CharField(blank=True, max_length=200)),
        migrations.AddField(model_name='nomination', name='nominee_code',
                            field=models.CharField(blank=True, max_length=50)),
        migrations.AddField(model_name='nomination', name='nominee_department',
                            field=models.CharField(blank=True, max_length=200)),
        migrations.AddField(model_name='nomination', name='nominee_designation',
                            field=models.CharField(blank=True, max_length=200)),
        migrations.AddField(model_name='nomination', name='nominator_name',
                            field=models.CharField(blank=True, max_length=200)),
        migrations.AddField(model_name='nomination', name='nominator_code',
                            field=models.CharField(blank=True, max_length=50)),
        migrations.AddField(model_name='nomination', name='nominator_department',
                            field=models.CharField(blank=True, max_length=200)),
        migrations.RunPython(fill, unfill),
    ]
