"""One row per person per company-wide mail - see accounts.BroadcastMailLog.

Hand-written, and the dependency is hand-pinned to 0023_wish on purpose: the
generator on this laptop has repeatedly reached for an untracked local
accounts migration (0024_npd_manager and friends), which QA and the portal do
not have, and the migration then refuses to apply there. Check this
dependency again if it is ever regenerated.
"""
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [('accounts', '0023_wish')]

    operations = [
        migrations.CreateModel(
            name='BroadcastMailLog',
            fields=[
                # AutoField, not BigAutoField: DEFAULT_AUTO_FIELD is unset on
                # this project (see CLAUDE.md), so a BigAutoField here would
                # add a new model to the id drift Django already proposes on
                # pms and roompulse.
                ('id', models.AutoField(auto_created=True, primary_key=True,
                                        serialize=False, verbose_name='ID')),
                ('campaign', models.CharField(db_index=True, max_length=60)),
                ('address', models.EmailField(max_length=254)),
                ('employee_code', models.CharField(blank=True, max_length=50)),
                ('name', models.CharField(blank=True, max_length=200)),
                ('ok', models.BooleanField(default=False)),
                ('error', models.CharField(blank=True, max_length=300)),
                ('sent_at', models.DateTimeField(auto_now_add=True)),
            ],
            options={'ordering': ['-sent_at']},
        ),
        migrations.AddConstraint(
            model_name='broadcastmaillog',
            constraint=models.UniqueConstraint(fields=('campaign', 'address'),
                                               name='one_broadcast_mail_per_person'),
        ),
    ]
