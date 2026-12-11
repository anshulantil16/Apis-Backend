# Hand-written: only the new table. makemigrations also proposes `id`
# AlterFields on the other roompulse models (the DEFAULT_AUTO_FIELD drift,
# see CLAUDE.md "Migrations"); those are deliberately left out.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('roompulse', '0025_adminuser_manager'),
    ]

    operations = [
        migrations.CreateModel(
            name='OverdueAck',
            fields=[
                ('id', models.AutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('viewer_email', models.EmailField(max_length=254)),
                ('kind', models.CharField(choices=[('booking', 'Room booking'), ('resource', 'Admin request'), ('ticket', 'IT ticket')], max_length=20)),
                ('object_id', models.IntegerField()),
                ('acked_at', models.DateTimeField(auto_now_add=True)),
            ],
            options={
                'constraints': [models.UniqueConstraint(fields=('viewer_email', 'kind', 'object_id'), name='overdue_ack_once')],
            },
        ),
    ]
