"""Insert IDMC's source types and subtypes, and give every organization the subtype its kind maps to.

The kinds and each organization's kind do not change. Fails, changing nothing, if an organization has a
kind that KIND_TO_SUB_TYPE does not map.
"""

import re

from django.db import migrations

# (level, type, subtypes). A type with a single subtype names it after the type.
SOURCE_TYPE_TAXONOMY = [
    (
        1,
        "Government",
        [
            "IDP Specific Institutions",
            "National Government",
            "Sub-national Government",
            "Local Authorities",
            "Disaster Agencies",
            "Other",
        ],
    ),
    (1, "United Nations", ["United Nations"]),
    (
        1,
        "International Organisations",
        [
            "Clusters and Consortia",
            "Intergovernmental Organisations",
            "Red Cross/Red Crescent",
        ],
    ),
    (2, "International NGOs", ["International NGOs"]),
    (
        2,
        "Civilians",
        [
            "National NGOs and Associations",
            "Academic and Research Institutions",
            "Community Leaders",
            "Affected Population",
            "Other",
        ],
    ),
    (3, "Media", ["Media"]),
    (3, "Other", ["Private Sector", "Non-State Armed Group", "Unclassified"]),
]

# Kind name -> (type name, subtype name).
KIND_TO_SUB_TYPE = {
    "Media": ("Media", "Media"),
    "Government": ("Government", "National Government"),
    "Civil Society": ("Civilians", "National NGOs and Associations"),
    "National/Regional Disaster Authority": ("Government", "Disaster Agencies"),
    "United Nations": ("United Nations", "United Nations"),
    "Local Authority": ("Government", "Local Authorities"),
    "International Organisations": ("International Organisations", "Intergovernmental Organisations"),
    "International NGOs": ("International NGOs", "International NGOs"),
    "Red Cross/Red Crescent Movement": ("International Organisations", "Red Cross/Red Crescent"),
    "Other": ("Other", "Unclassified"),
    "Clusters and Consortias": ("International Organisations", "Clusters and Consortia"),
    "Private Sector": ("Other", "Private Sector"),
    "Community Leaders": ("Civilians", "Community Leaders"),
    "Academia": ("Civilians", "Academic and Research Institutions"),
    "Non-State Armed Group": ("Other", "Non-State Armed Group"),
    "Affected population": ("Civilians", "Affected Population"),
}

# The kind of the subtypes that no kind maps to.
OTHER_SUB_TYPE_KINDS = {
    ("Government", "IDP Specific Institutions"): "Government",
    ("Government", "Sub-national Government"): "Government",
    ("Government", "Other"): "Government",
    ("Civilians", "Other"): "Civil Society",
}

NO_KIND_SUB_TYPE = ("Other", "Unclassified")


def _key(name):
    # Ignore case, and non-breaking or repeated spaces, in kind names.
    return re.sub(r"\s+", " ", name.replace("\xa0", " ")).strip().casefold()


def fill_source_sub_types(apps, schema_editor):
    SourceType = apps.get_model("organization", "SourceType")
    SourceSubType = apps.get_model("organization", "SourceSubType")
    Organization = apps.get_model("organization", "Organization")
    OrganizationKind = apps.get_model("organization", "OrganizationKind")

    kinds = {_key(kind.name): kind for kind in OrganizationKind.objects.all()}
    kind_of_sub_type = {sub_type: kind for kind, sub_type in KIND_TO_SUB_TYPE.items()}
    kind_of_sub_type.update(OTHER_SUB_TYPE_KINDS)

    sub_types = {}
    for level, type_name, sub_type_names in SOURCE_TYPE_TAXONOMY:
        source_type = SourceType.objects.create(name=type_name, level=level)
        for name in sub_type_names:
            sub_types[(type_name, name)] = SourceSubType.objects.create(
                name=name,
                source_type=source_type,
                organization_kind=kinds.get(_key(kind_of_sub_type[(type_name, name)])),
            )

    mapping = {_key(kind): sub_types[sub_type] for kind, sub_type in KIND_TO_SUB_TYPE.items()}
    used = OrganizationKind.objects.filter(organizations__isnull=False).distinct().order_by("name")
    unmapped = [kind.name for kind in used if _key(kind.name) not in mapping]
    if unmapped:
        raise RuntimeError(f"Kinds that KIND_TO_SUB_TYPE does not map: {unmapped}")

    for kind in used:
        Organization.objects.filter(organization_kind=kind).update(source_sub_type=mapping[_key(kind.name)])
    Organization.objects.filter(organization_kind=None).update(source_sub_type=sub_types[NO_KIND_SUB_TYPE])


def remove_source_sub_types(apps, schema_editor):
    apps.get_model("organization", "Organization").objects.update(source_sub_type=None)
    apps.get_model("organization", "SourceSubType").objects.all().delete()
    apps.get_model("organization", "SourceType").objects.all().delete()


class Migration(migrations.Migration):
    dependencies = [
        ("organization", "0012_source_type"),
    ]
    operations = [
        migrations.RunPython(fill_source_sub_types, remove_source_sub_types),
    ]
