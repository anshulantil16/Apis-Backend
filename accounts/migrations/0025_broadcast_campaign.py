"""Company Mailer: the campaign being prepared - accounts.BroadcastCampaign.

The generator also proposed AlterField on the `id` of six existing tables.
Those were removed by hand: DEFAULT_AUTO_FIELD is unset on this project and
Django has proposed that drift for years (see CLAUDE.md). Rewriting the
primary key of PortalUser, PortalSession and ActivityLog on a live MySQL
install is not something to bundle into a mail tool.
"""

import accounts.models
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0024_broadcast_mail_log'),
    ]

    operations = [
        migrations.CreateModel(
            name='BroadcastCampaign',
            fields=[
                ('id', models.AutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('key', models.CharField(max_length=60, unique=True)),
                ('title', models.CharField(blank=True, max_length=200)),
                ('status', models.CharField(choices=[('draft', 'Being prepared'), ('scheduled', 'Scheduled'), ('sending', 'Going out'), ('sent', 'Sent'), ('failed', 'Stopped with errors')], default='draft', max_length=20)),
                ('video', models.FileField(blank=True, null=True, storage=accounts.models._broadcast_storage, upload_to='')),
                ('video_url', models.URLField(blank=True)),
                ('joiners', models.FileField(blank=True, null=True, storage=accounts.models._broadcast_storage, upload_to='')),
                ('domain', models.CharField(default='all', max_length=20)),
                ('skip', models.TextField(blank=True)),
                ('scheduled_for', models.DateTimeField(blank=True, null=True)),
                ('started_at', models.DateTimeField(blank=True, null=True)),
                ('finished_at', models.DateTimeField(blank=True, null=True)),
                ('sent_count', models.PositiveIntegerField(default=0)),
                ('failed_count', models.PositiveIntegerField(default=0)),
                ('note', models.CharField(blank=True, max_length=500)),
                ('created_by', models.CharField(blank=True, max_length=254)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
            ],
            options={
                'ordering': ['-created_at'],
            },
        ),
    ]
