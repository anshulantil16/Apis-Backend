# Hand-trimmed: only the new table. makemigrations also proposed `id`
# AlterFields on the other roompulse models (the DEFAULT_AUTO_FIELD drift,
# see CLAUDE.md "Migrations"); those are deliberately left out.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('roompulse', '0022_purpose_erp_meeting'),
    ]

    operations = [
        migrations.CreateModel(
            name='HelpDeskNotice',
            fields=[
                ('id', models.AutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('recipient_email', models.EmailField(db_index=True, max_length=254)),
                ('kind', models.CharField(choices=[('booking', 'Room booking'), ('resource', 'Admin request'), ('ticket', 'IT ticket')], max_length=20)),
                ('object_id', models.IntegerField()),
                ('action', models.CharField(default='cancelled', max_length=20)),
                ('title', models.CharField(max_length=200)),
                ('body', models.CharField(blank=True, max_length=500)),
                ('actor_name', models.CharField(blank=True, max_length=200)),
                ('read_at', models.DateTimeField(blank=True, null=True)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
            ],
            options={
                'ordering': ['-created_at'],
                'indexes': [models.Index(fields=['recipient_email', 'read_at'], name='roompulse_h_recipie_853703_idx')],
            },
        ),
    ]
