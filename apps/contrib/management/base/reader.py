"""Reading and validating rows from an import .xlsx sheet."""

import itertools
import typing

from django.core.management.base import CommandError

from .utils import DISPLAY_SEP, is_empty

# The last row an .xlsx sheet can have. The rows of a gap are walked one by one, so a crafted
# row number past it could keep a worker busy for minutes.
MAX_SHEET_ROW = 1048576


def _iter_sheet(file, data_sheet: str, *, data_only: bool) -> typing.Iterator[typing.Tuple]:
    """The rows of the data sheet, or of the only sheet when a workbook has just one."""
    from openpyxl import load_workbook

    workbook = load_workbook(file, read_only=True, data_only=data_only)
    names = workbook.sheetnames
    if not names:
        # openpyxl finds no sheets in the "Strict Open XML" variant that Excel can also save.
        raise CommandError("No sheet could be read. Save the file again as an 'Excel Workbook (.xlsx)'.")
    matches = [name for name in names if name.strip().lower() == data_sheet.lower()]
    if data_sheet in matches:
        name = data_sheet
    elif len(matches) == 1:
        name = matches[0]
    elif matches:
        raise CommandError(f"Several sheets are named like '{data_sheet}': {DISPLAY_SEP.join(matches)}. Keep only one.")
    elif len(names) == 1:
        name = names[0]
    else:
        # Reading whichever sheet was open last could import the wrong rows in silence.
        raise CommandError(f"No sheet is named '{data_sheet}'. Sheets in the file: {DISPLAY_SEP.join(names)}.")
    worksheet = workbook[name]
    # A chart sheet has no rows.
    if not hasattr(worksheet, "iter_rows"):
        raise CommandError(f"The file has no worksheet to read. Put the rows in a sheet named '{data_sheet}'.")
    # The size stored in the file can be wrong, and openpyxl would drop every cell outside it in silence.
    worksheet.reset_dimensions()
    return worksheet.iter_rows(values_only=True)


def read_rows(
    file_path: str,
    *,
    data_sheet: str,
    allowed_columns: typing.Iterable[str],
) -> typing.Iterator[typing.Dict]:
    """Read the data sheet as an iterator of {header: value} dicts. See read_numbered_rows."""
    numbered_rows = read_numbered_rows(file_path, data_sheet=data_sheet, allowed_columns=allowed_columns)
    return (row for _, row in numbered_rows)


def read_numbered_rows(
    file: typing.Union[str, typing.IO[bytes]],
    *,
    data_sheet: str,
    allowed_columns: typing.Iterable[str],
    refuse_uncalculated: bool = False,
) -> typing.Iterator[typing.Tuple[int, typing.Dict]]:
    """
    Read the data sheet of a path or open file as (row number in the sheet, {header: value}) pairs.

    The header row must contain only columns in `allowed_columns`. Fully blank rows are skipped.
    Yielded rather than listed, since a sheet can carry hundreds of thousands of rows; the header
    checks still run eagerly, so a malformed sheet fails before any row is touched.

    A formula saved without its result reads as a blank cell. `refuse_uncalculated` raises on one
    instead, at the cost of parsing the sheet twice.
    """
    rows_iter = _iter_sheet(file, data_sheet, data_only=True)
    formulas_iter = _iter_sheet(file, data_sheet, data_only=False) if refuse_uncalculated else None
    try:
        header_row = next(rows_iter)
    except StopIteration:
        raise CommandError("The sheet is empty.")

    from openpyxl.utils import get_column_letter

    # Trailing empty cells are phantom columns left by formatting, and carry no data of their own.
    header_cells = list(header_row)
    while header_cells and is_empty(header_cells[-1]):
        header_cells.pop()

    # Headers keep their position: a value is read against the header above it, so a blank header
    # among the columns cannot be dropped. Dropping it would pair every header to its right with
    # the previous column's value and write the wrong field without saying so.
    headers = ["" if cell is None else str(cell).strip() for cell in header_cells]
    unheaded = [get_column_letter(index + 1) for index, header in enumerate(headers) if not header]
    if unheaded:
        raise CommandError(
            f"Column(s) {DISPLAY_SEP.join(unheaded)} have no header. Delete the column or restore its "
            "header: a blank header would read the values beside it against the wrong columns."
        )

    # zip() pairs a header with the cell below it, so a header appearing twice keeps only the
    # rightmost column and discards the other in silence.
    seen: typing.Set[str] = set()
    repeated = sorted({header for header in headers if header in seen or seen.add(header)})
    if repeated:
        raise CommandError(
            f"Duplicate column(s): {DISPLAY_SEP.join(repeated)}. Each column may appear once: "
            "a repeated header would keep one of its cells and drop the other without saying which."
        )

    allowed = set(allowed_columns)
    unknown = [header for header in headers if header not in allowed]
    if unknown:
        raise CommandError(f"Unknown column(s): {DISPLAY_SEP.join(unknown)}. Allowed columns: {', '.join(sorted(allowed))}")

    if formulas_iter is not None:
        next(formulas_iter)  # the header row
    return _iter_data_rows(headers, rows_iter, formulas_iter)


def _iter_data_rows(
    headers: typing.List[str],
    rows_iter,
    formulas_iter=None,
) -> typing.Iterator[typing.Tuple[int, typing.Dict]]:
    """Yield (row number, dict) per non-blank data row. Separate so the header checks stay eager."""
    from openpyxl.utils import get_column_letter

    for row_number, values in enumerate(rows_iter, start=2):
        if row_number > MAX_SHEET_ROW:
            raise CommandError(f"The sheet has a row past {MAX_SHEET_ROW}, the last one an .xlsx sheet can have.")
        if formulas_iter is not None:
            uncalculated = [
                get_column_letter(index + 1)
                for index, (value, formula) in enumerate(zip(values, next(formulas_iter)))
                if is_empty(value) and not is_empty(formula)
            ]
            if uncalculated:
                raise CommandError(
                    f"Row {row_number} has formula(s) without a result in column(s) {DISPLAY_SEP.join(uncalculated)}. "
                    "Replace them with plain values."
                )
        if all(is_empty(value) for value in values):
            continue  # skip fully blank rows
        # A value past the last header belongs to a column the header row does not name, so it
        # would be dropped silently.
        beyond = [
            get_column_letter(index + 1)
            for index, value in enumerate(values)
            if index >= len(headers) and not is_empty(value)
        ]
        if beyond:
            raise CommandError(
                f"Row {row_number} has value(s) in column(s) {DISPLAY_SEP.join(beyond)}, which the "
                "header row does not name. Add a header or clear the column."
            )
        # A row ends at its last filled cell, so the columns after it are blank.
        yield row_number, dict(itertools.zip_longest(headers, values[: len(headers)]))
