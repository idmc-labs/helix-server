# Source type -> (level, subtypes). A type with a single subtype names it after the type.
SOURCE_TYPES = {
    "Government": (
        1,
        [
            "IDP Specific Institutions",
            "National Government",
            "Sub-national Government",
            "Local Authorities",
            "Disaster Agencies",
            "Other",
        ],
    ),
    "United Nations": (1, ["United Nations"]),
    "International Organisations": (
        1,
        [
            "Clusters and Consortia",
            "Intergovernmental Organisations",
            "Red Cross/Red Crescent",
        ],
    ),
    "International NGOs": (2, ["International NGOs"]),
    "Civilians": (
        2,
        [
            "National NGOs and Associations",
            "Academic and Research Institutions",
            "Community Leaders",
            "Affected Population",
            "Other",
        ],
    ),
    "Media": (3, ["Media"]),
    "Other": (3, ["Private Sector", "Non-State Armed Group", "Unclassified"]),
}
