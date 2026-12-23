"""Six stages become the roadmap's eleven.

Each old stage is mapped to the new stage it corresponds to:

    0 Idea & Planning        -> 0  Product Brief for Marketing
    1 Product Development    -> 3  Recipe Finalization
    2 Costing & Vendors      -> 8  Costing Finalization
    3 Packaging & Artwork    -> 6  Packaging Development
    4 Trials & Readiness     -> 9  Launch Readiness
    5 Production & Launch    -> 10 Final Production

A product's current stage moves by that map, and every new stage before it
counts as complete -- the old products moved strictly in order, so that is
what their position meant. A stage completed AHEAD of the product (out of
order) stays completed at its mapped place. Done products stay done. Every
update is re-filed under the mapped stage.
"""
from django.db import migrations

OLD_TO_NEW = {0: 0, 1: 3, 2: 8, 3: 6, 4: 9, 5: 10}
NEW_COUNT = 11


def forwards(apps, schema_editor):
    NpdProduct = apps.get_model('npd', 'NpdProduct')
    NpdUpdate = apps.get_model('npd', 'NpdUpdate')
    for u in NpdUpdate.objects.exclude(phase=None):
        u.phase = OLD_TO_NEW.get(u.phase, u.phase)
        u.save(update_fields=['phase'])
    for p in NpdProduct.objects.all():
        if p.done:
            completed = set(range(NEW_COUNT))
        else:
            at = OLD_TO_NEW.get(p.phase, 0)
            completed = set(range(at)) | {OLD_TO_NEW[c] for c in (p.completed or [])
                                          if c > p.phase and c in OLD_TO_NEW}
        left = [i for i in range(NEW_COUNT) if i not in completed]
        p.completed = sorted(completed)
        p.done = not left
        p.phase = left[0] if left else NEW_COUNT - 1
        p.save(update_fields=['completed', 'done', 'phase'])


class Migration(migrations.Migration):

    dependencies = [
        ('npd', '0004_completed_stages'),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
