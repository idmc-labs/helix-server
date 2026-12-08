import apps.country.models
import django.db.models.deletion
import django_enumfield.db.fields
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("country", "0026_saddpopulation"),
        ("gidd", "0048_giddfigure_disaggregation_indexes"),
    ]

    operations = [
        migrations.CreateModel(
            name="GiddSaddPopulation",
            fields=[
                ("id", models.AutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                (
                    "country",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="gidd_sadd_populations",
                        to="country.country",
                        verbose_name="Country",
                    ),
                ),
                ("year", models.IntegerField(verbose_name="Year")),
                (
                    "sex",
                    django_enumfield.db.fields.EnumField(
                        enum=apps.country.models.SaddPopulation.Sex, verbose_name="Sex"
                    ),
                ),
                ("zero_to_four", models.IntegerField(verbose_name="0-4")),
                ("five_to_eleven", models.IntegerField(verbose_name="5-11")),
                ("twelve_to_seventeen", models.IntegerField(verbose_name="12-17")),
                ("eighteen_to_fiftynine", models.IntegerField(verbose_name="18-59")),
                ("sixty_plus", models.IntegerField(verbose_name="60+")),
            ],
        ),
    ]
