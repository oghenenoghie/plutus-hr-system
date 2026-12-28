"""Bank statement files are untrusted uploads: whatever their content, parsing
one must stay small and fast, and end in a ValueError (a 400) rather than a
crash, a 500 or an exhausted server."""

import io
import time
import tracemalloc
import zipfile
from collections.abc import Callable

import pytest

from app.services.bank_statement_import import parse_bank_statement_file

_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"


def _workbook(sheet: str, *, shared: str | None = None) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("xl/worksheets/sheet1.xml", sheet)
        if shared is not None:
            archive.writestr("xl/sharedStrings.xml", shared)
    return buffer.getvalue()


def _sheet(rows: str) -> str:
    return f'<worksheet xmlns="{_NS}"><sheetData>{rows}</sheetData></worksheet>'


def _cell(ref: str, text: str) -> str:
    return f'<c r="{ref}" t="inlineStr"><is><t>{text}</t></is></c>'


_HEADER = '<row r="1">' + _cell("A1", "date") + _cell("B1", "description") + _cell("C1", "amount")
_HEADER += "</row>"


def _data_row(n: int) -> str:
    return (
        f'<row r="{n}">'
        + _cell(f"A{n}", "2026-10-05")
        + _cell(f"B{n}", f"Deposit {n}")
        + f'<c r="C{n}"><v>12.50</v></c></row>'
    )


def _peak_mb[T](call: Callable[[], T]) -> tuple[T, float]:
    """Run `call`, returning its result and the most memory Python held
    during it, in MB."""
    tracemalloc.start()
    try:
        result = call()
        _current, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    return result, peak / (1024 * 1024)


def test_a_valid_workbook_still_imports() -> None:
    content = _workbook(_sheet(_HEADER + _data_row(2) + _data_row(3)))
    lines = parse_bank_statement_file("statement.xlsx", content)
    assert [line.description for line in lines] == ["Deposit 2", "Deposit 3"]
    assert lines[0].amount_minor == 1250


def test_shared_strings_still_resolve() -> None:
    shared = (
        f'<sst xmlns="{_NS}"><si><t>date</t></si><si><t>description</t></si>'
        "<si><t>amount</t></si><si><t>Shared deposit</t></si></sst>"
    )
    sheet = _sheet(
        '<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c>'
        '<c r="C1" t="s"><v>2</v></c></row>'
        '<row r="2">' + _cell("A2", "2026-10-05") + '<c r="B2" t="s"><v>3</v></c>'
        '<c r="C2"><v>5</v></c></row>'
    )
    lines = parse_bank_statement_file("statement.xlsx", _workbook(sheet, shared=shared))
    assert lines[0].description == "Shared deposit"


def test_a_cell_reference_past_excel_s_last_column_is_refused_at_once() -> None:
    # A reference far past Excel's last column is refused, not expanded.
    content = _workbook(_sheet('<row r="1">' + _cell("ZZZZZZZZZZZZ1", "x") + "</row>"))
    started = time.monotonic()
    with pytest.raises(ValueError, match="invalid spreadsheet cell reference"):
        parse_bank_statement_file("statement.xlsx", content)
    assert time.monotonic() - started < 1


@pytest.mark.parametrize("ref", ["XFE1", "AAAA1"])
def test_columns_beyond_xfd_are_refused(ref: str) -> None:
    content = _workbook(_sheet('<row r="1">' + _cell(ref, "x") + "</row>"))
    with pytest.raises(ValueError, match="invalid spreadsheet cell reference"):
        parse_bank_statement_file("statement.xlsx", content)


def test_a_header_wider_than_a_statement_is_refused() -> None:
    content = _workbook(_sheet('<row r="1">' + _cell("XFD1", "x") + "</row>"))
    with pytest.raises(ValueError, match="limited to 100 columns"):
        parse_bank_statement_file("statement.xlsx", content)


def test_data_past_the_last_header_column_is_not_kept() -> None:
    # A tiny row whose only cell sits at XFD would otherwise become a list of
    # 16,384 cells, and 5,000 such rows a few hundred MB.
    rows = "".join(f'<row r="{n}">' + _cell(f"XFD{n}", "x") + "</row>" for n in range(2, 4000))
    content = _workbook(_sheet(_HEADER + rows + _data_row(4000)))
    lines, peak = _peak_mb(lambda: parse_bank_statement_file("statement.xlsx", content))
    assert [line.description for line in lines] == ["Deposit 4000"]
    assert peak < 30


def test_a_member_that_inflates_past_the_limit_is_refused_unread() -> None:
    # 17 MB of padding compresses to a few KB.
    padding = " " * (17 * 1024 * 1024)
    content = _workbook(
        _sheet(_HEADER + _data_row(2)).replace("<sheetData>", padding + "<sheetData>")
    )
    assert len(content) < 100_000
    with pytest.raises(ValueError, match="too large to import"):
        parse_bank_statement_file("statement.xlsx", content)


def test_too_many_rows_are_refused_while_reading() -> None:
    rows = "".join(_data_row(n) for n in range(2, 5003))
    with pytest.raises(ValueError, match="limited to 5000 rows"):
        parse_bank_statement_file("statement.xlsx", _workbook(_sheet(_HEADER + rows)))


def test_millions_of_empty_elements_do_not_build_up() -> None:
    # Each finished element is dropped, so tags outside rows cost nothing.
    filler = "<x/>" * 1_000_000
    content = _workbook(
        _sheet(_HEADER + _data_row(2)).replace("<sheetData>", filler + "<sheetData>")
    )
    lines, peak = _peak_mb(lambda: parse_bank_statement_file("statement.xlsx", content))
    assert len(lines) == 1
    assert peak < 30


def test_entity_expansion_is_refused() -> None:
    bomb = (
        '<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY lol "lol">'
        '<!ENTITY lol2 "&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;">]>'
        + _sheet(_HEADER + '<row r="2">' + _cell("A2", "&lol2;") + "</row>")
    )
    with pytest.raises(ValueError, match="invalid or unsupported"):
        parse_bank_statement_file("statement.xlsx", _workbook(bomb))


def test_csv_with_a_huge_header_is_refused() -> None:
    header = ",".join(f"c{i}" for i in range(500))
    content = (header + "\n" + "x\n" * 10).encode()
    with pytest.raises(ValueError, match="limited to 100 columns"):
        parse_bank_statement_file("statement.csv", content)


def test_csv_rows_are_counted_as_they_are_read() -> None:
    content = ("date,description,amount\n" + "2026-10-05,Deposit,1\n" * 5001).encode()
    with pytest.raises(ValueError, match="limited to 5000 rows"):
        parse_bank_statement_file("statement.csv", content)


def test_a_csv_field_over_the_reader_limit_is_a_clean_error() -> None:
    content = ('date,description,amount\n2026-10-05,"' + "x" * 200_000 + '",1\n').encode()
    with pytest.raises(ValueError, match="CSV file is invalid"):
        parse_bank_statement_file("statement.csv", content)
