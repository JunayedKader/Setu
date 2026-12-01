# ADM-5: variants are deactivated instead of deleted.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('catalog', '0002_catalog_search_thumbnails'),
    ]

    operations = [
        migrations.AddField(
            model_name='variant',
            name='is_active',
            field=models.BooleanField(db_default=True, default=True),
        ),
    ]
