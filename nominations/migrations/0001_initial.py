from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    initial = True

    # 0023_wish is the last accounts migration in git. Do not let a
    # regenerate point this at an untracked local one: QA would not have it.
    dependencies = [
        ('accounts', '0023_wish'),
    ]

    operations = [
        migrations.CreateModel(
            name='Nomination',
            fields=[
                ('id', models.AutoField(primary_key=True, serialize=False)),
                ('month', models.CharField(db_index=True, max_length=7)),
                ('values', models.JSONField(default=list)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('nominator', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE,
                                                related_name='nominations_given', to='accounts.portaluser')),
                ('nominee', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE,
                                              related_name='nominations_received', to='accounts.portaluser')),
            ],
            options={'ordering': ['id']},
        ),
        migrations.AddConstraint(
            model_name='nomination',
            constraint=models.UniqueConstraint(fields=('month', 'nominator', 'nominee'),
                                               name='nomination_once_a_month'),
        ),
    ]
