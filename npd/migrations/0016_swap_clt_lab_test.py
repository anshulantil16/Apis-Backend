"""CLT moves to stage 5 and Lab Trial, renamed Lab Test, to stage 6.

The stage NAMES live in code (models.PHASES); the database holds only stage
indexes. So every stored index 4 becomes 5 and 5 becomes 4 -- updates,
completed stages, stage-limited rights and attachments -- and each product's
current stage is worked out again. The swap is its own reverse.
"""
from django.db import migrations

SWAP = {4: 5, 5: 4}
COUNT = 11


def _s(i):
    return SWAP.get(i, i)


def swap(apps, schema_editor):
    NpdProduct = apps.get_model('npd', 'NpdProduct')
    NpdUpdate = apps.get_model('npd', 'NpdUpdate')
    NpdAccess = apps.get_model('npd', 'NpdAccess')
    NpdAttachment = apps.get_model('npd', 'NpdAttachment')
    for M in (NpdUpdate, NpdAttachment):
        for row in M.objects.filter(phase__in=SWAP):
            row.phase = _s(row.phase)
            row.save(update_fields=['phase'])
    for a in NpdAccess.objects.all():
        if a.stages:
            a.stages = sorted(_s(i) for i in a.stages)
            a.save(update_fields=['stages'])
    for p in NpdProduct.objects.all():
        completed = sorted({_s(i) for i in (p.completed or [])})
        left = [i for i in range(COUNT) if i not in completed]
        p.completed = completed
        p.done = not left
        p.phase = left[0] if left else COUNT - 1
        p.save(update_fields=['completed', 'done', 'phase'])


class Migration(migrations.Migration):

    dependencies = [
        ('npd', '0015_attachments'),
    ]

    operations = [
        migrations.RunPython(swap, swap),
    ]
