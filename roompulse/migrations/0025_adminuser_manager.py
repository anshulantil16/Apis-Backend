# Hand-written: only the two new columns. makemigrations also proposes `id`
# AlterFields on the other roompulse models (the DEFAULT_AUTO_FIELD drift,
# see CLAUDE.md "Migrations"); those are deliberately left out.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('roompulse', '0024_it_ticket_location'),
    ]

    operations = [
        migrations.AddField(
            model_name='adminuser',
            name='manager_email',
            field=models.EmailField(blank=True, default='', max_length=254),
        ),
        migrations.AddField(
            model_name='adminuser',
            name='manager_name',
            field=models.CharField(blank=True, default='', max_length=200),
        ),
    ]
