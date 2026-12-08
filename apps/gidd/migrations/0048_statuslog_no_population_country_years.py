from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("gidd", "0047_giddsaddpopulation"),
    ]

    operations = [
        migrations.AddField(
            model_name="statuslog",
            name="no_population_country_years",
            field=models.JSONField(blank=True, null=True),
        ),
    ]
