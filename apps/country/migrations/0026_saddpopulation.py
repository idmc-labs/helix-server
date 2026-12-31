import apps.country.models
import django.db.models.deletion
import django_enumfield.db.fields
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("country", "0025_household_size_unique_active"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="SaddPopulation",
            fields=[
                ("id", models.AutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("old_id", models.CharField(blank=True, max_length=32, null=True, verbose_name="Old primary key")),
                ("created_at", models.DateTimeField(auto_now_add=True, verbose_name="Created At")),
                ("modified_at", models.DateTimeField(auto_now=True, verbose_name="Modified At")),
                ("year", models.IntegerField(verbose_name="Year")),
                (
                    "sex",
                    django_enumfield.db.fields.EnumField(
                        enum=apps.country.models.SaddPopulation.Sex, verbose_name="Sex"
                    ),
                ),
                ("is_active", models.BooleanField(default=True, verbose_name="Is active?")),
                ("zero_to_four", models.IntegerField(verbose_name="0-4")),
                ("five_to_eleven", models.IntegerField(verbose_name="5-11")),
                ("twelve_to_seventeen", models.IntegerField(verbose_name="12-17")),
                ("eighteen_to_fiftynine", models.IntegerField(verbose_name="18-59")),
                ("sixty_plus", models.IntegerField(verbose_name="60+")),
                (
                    "country",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="sadd_populations",
                        to="country.country",
                        verbose_name="Country",
                    ),
                ),
                (
                    "created_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="created_saddpopulation",
                        to=settings.AUTH_USER_MODEL,
                        verbose_name="Created By",
                    ),
                ),
                (
                    "last_modified_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                        verbose_name="Last Modified By",
                    ),
                ),
                ("version_id", models.CharField(blank=True, max_length=16, null=True, verbose_name="Version")),
            ],
            options={
                "permissions": (("upload_sadd_population", "Can upload SADD population data"),),
            },
        ),
        migrations.AddConstraint(
            model_name="saddpopulation",
            constraint=models.UniqueConstraint(
                condition=models.Q(is_active=True),
                fields=("country", "year", "sex"),
                name="unique_active_sadd_population",
            ),
        ),
    ]
