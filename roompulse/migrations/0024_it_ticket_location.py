# Hand-written: only the two new columns. makemigrations also proposes `id`
# AlterFields on the other roompulse models (the DEFAULT_AUTO_FIELD drift,
# see CLAUDE.md "Migrations"); those are deliberately left out.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('roompulse', '0023_helpdesk_notice'),
    ]

    operations = [
        migrations.AddField(
            model_name='adminuser',
            name='location',
            field=models.CharField(blank=True, choices=[('', 'Not set'), ('ho', 'HO'), ('plant', 'Plant')],
                                   default='', max_length=10),
        ),
        migrations.AddField(
            model_name='resourcerequest',
            name='location',
            field=models.CharField(blank=True, choices=[('ho', 'HO'), ('plant', 'Plant')],
                                   default='', max_length=10),
        ),
        migrations.AddField(
            model_name='supportticket',
            name='location',
            field=models.CharField(blank=True, choices=[('ho', 'HO'), ('plant', 'Plant')],
                                   default='', max_length=10),
        ),
    ]
