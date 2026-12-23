from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('npd', '0002_seed_from_excel_tracker'),
    ]

    operations = [
        migrations.AddField(
            model_name='npdupdate',
            name='kind',
            field=models.CharField(choices=[('update', 'Update'), ('stage', 'Stage details'), ('brief', 'Brief details')], default='update', max_length=10),
        ),
        migrations.AddField(
            model_name='npdupdate',
            name='status',
            field=models.CharField(blank=True, max_length=100),
        ),
    ]
