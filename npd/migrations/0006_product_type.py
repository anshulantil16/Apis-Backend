from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('npd', '0005_eleven_stages'),
    ]

    operations = [
        migrations.AddField(
            model_name='npdproduct',
            name='product_type',
            field=models.CharField(blank=True, choices=[('existing', 'Existing'), ('new', 'New')], max_length=10),
        ),
    ]
