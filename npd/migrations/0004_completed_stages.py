"""Stages can now be completed in any order, so each product records WHICH
stages are complete. Existing products moved strictly in order, so stages
before their current one are complete -- and all six if it is done."""
from django.db import migrations, models

STAGES = 6


def fill(apps, schema_editor):
    NpdProduct = apps.get_model('npd', 'NpdProduct')
    for p in NpdProduct.objects.all():
        p.completed = list(range(STAGES)) if p.done else list(range(p.phase))
        p.save(update_fields=['completed'])


class Migration(migrations.Migration):

    dependencies = [
        ('npd', '0003_update_kind_status'),
    ]

    operations = [
        migrations.AddField(
            model_name='npdproduct',
            name='completed',
            field=models.JSONField(blank=True, default=list),
        ),
        migrations.RunPython(fill, migrations.RunPython.noop),
    ]
