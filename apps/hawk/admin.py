from apps.hawk.models import HAWK_PROCESSING_FIELDS

# Hawk bookkeeping columns for the admin of a HawkProcessingModel; its fields are read-only there.
HAWK_ADMIN_LIST_DISPLAY = (
    "hawk_processing_needed",
    "hawk_request_count",
    "hawk_last_sent",
    "hawk_version",
)
HAWK_ADMIN_READONLY_FIELDS = HAWK_PROCESSING_FIELDS
HAWK_ADMIN_LIST_FILTER = ("hawk_processing_needed",)
