import itertools
import logging
import typing

from django.conf import settings
from django.core.management.base import CommandError
from django.template.defaultfilters import filesizeformat
from django.utils.translation import gettext

from apps.contrib.management.base import BaseImportCommand
from apps.contrib.management.base.reader import read_numbered_rows
from apps.contrib.management.base.utils import is_empty

from .serializers import GiddReleaseRevisionSerializer

logger = logging.getLogger(__name__)

# Data rows one file may hold; blank rows are not counted.
MAX_ROWS = 10000


class RevisionFileError(Exception):
    """The file as a whole cannot be used, whatever its rows hold."""


def read_revision_rows(file) -> typing.List[typing.Dict]:
    """
    The sheet's non-blank rows, as input for GiddReleaseRevisionSerializer.

    `uuid` is the row's number in the sheet: the error formatter keys each row's errors by it.
    """
    if not (getattr(file, "name", None) or "").lower().endswith(".xlsx"):
        raise RevisionFileError(gettext("Invalid file. Only an .xlsx file is accepted."))
    if not file.size:
        raise RevisionFileError(gettext("The file is empty."))
    if file.size > settings.DJANGO_MAX_UPLOAD_SIZE:
        raise RevisionFileError(
            gettext("File is too large (%(size)s). Maximum allowed is %(limit)s.")
            % {"size": filesizeformat(file.size), "limit": filesizeformat(settings.DJANGO_MAX_UPLOAD_SIZE)}
        )

    try:
        numbered_rows = read_numbered_rows(
            file,
            data_sheet=BaseImportCommand.DATA_SHEET,
            allowed_columns=GiddReleaseRevisionSerializer.Meta.fields,
            # The upload replaces every row, so a row must not go missing in silence.
            refuse_uncalculated=True,
        )
        # Rows are parsed lazily: a damaged sheet can also fail here, and an oversized one is not read to its end.
        numbered_rows = list(itertools.islice(numbered_rows, MAX_ROWS + 1))
    except CommandError as e:
        raise RevisionFileError(str(e))
    except Exception:
        # A damaged file can fail anywhere in openpyxl, zipfile or lxml, with almost any exception type.
        logger.warning("Could not read an uploaded revision file", exc_info=True)
        raise RevisionFileError(gettext("The file is not a valid .xlsx file."))

    if not numbered_rows:
        raise RevisionFileError(gettext("The file is empty."))
    if len(numbered_rows) > MAX_ROWS:
        raise RevisionFileError(gettext("The file has too many rows. At most %(limit)s are allowed.") % {"limit": MAX_ROWS})

    return [
        {
            "uuid": str(row_number),
            # A blank cell is left out, so the serializer reports it as required.
            **{
                column: value.strip() if isinstance(value, str) else value
                for column, value in row.items()
                if not is_empty(value)
            },
        }
        for row_number, row in numbered_rows
    ]
