import csv
import io
import re
import time
import zipfile
from collections.abc import Iterator
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import PurePosixPath
from typing import IO
from xml.etree import ElementTree

import defusedxml.ElementTree as DefusedET
from defusedxml import DefusedXmlException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.bank_statement_line import BankStatementLine
from app.models.company_bank_account import CompanyBankAccount
from app.schemas.company_bank_account import BankStatementLineCreate
from app.services.bank_reconciliation_sessions import ensure_statement_date_editable

_MAX_ROWS = 5000
# A bank statement has a handful of columns; anything wider isn't one.
_MAX_COLUMNS = 100
# Excel's own widest column is XFD, the 16,384th.
_EXCEL_MAX_COLUMNS = 16_384
# What one workbook member may inflate to. A 5,000-row statement is a few MB
# of XML; this stops a small zip from inflating to gigabytes.
_MAX_XLSX_MEMBER_BYTES = 16 * 1024 * 1024
_XLSX_NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
_XLSX_TAG = "{" + _XLSX_NS["m"] + "}"
_TOO_MANY_ROWS = f"statement files are limited to {_MAX_ROWS} rows"
_TOO_MANY_COLUMNS = f"statement files are limited to {_MAX_COLUMNS} columns"


def _column_index(reference: str) -> int:
    letters = re.match(r"[A-Z]{1,3}", reference.upper())
    if letters is None:
        raise ValueError(f"invalid spreadsheet cell reference: {reference}")
    result = 0
    for char in letters.group():
        result = result * 26 + ord(char) - 64
    if result > _EXCEL_MAX_COLUMNS or reference[len(letters.group()) :][:1].isalpha():
        raise ValueError(f"invalid spreadsheet cell reference: {reference}")
    return result - 1


def _xlsx_member(workbook: zipfile.ZipFile, name: str) -> IO[bytes]:
    """Open one member of the workbook, refusing any that would inflate past
    _MAX_XLSX_MEMBER_BYTES. zipfile never returns more than the size the
    member declares, and checks the CRC at the end, so the declared size is
    a real bound."""
    info = workbook.getinfo(name)
    if info.file_size > _MAX_XLSX_MEMBER_BYTES:
        raise ValueError("the Excel workbook is too large to import")
    return workbook.open(info)


def _iter_elements(stream: IO[bytes], tag: str) -> Iterator[ElementTree.Element]:
    """Yield each finished `tag` element, then drop it and everything else
    outside one, so the parsed tree never grows however long the sheet is.
    Workbooks never carry a DTD, so one is refused outright, and with it any
    entity or external reference."""
    stack: list[ElementTree.Element] = []
    depth = 0  # how deep inside a `tag` element the parser is
    for event, element in DefusedET.iterparse(stream, events=("start", "end"), forbid_dtd=True):
        if event == "start":
            stack.append(element)
            if element.tag == tag:
                depth += 1
            continue
        stack.pop()
        if element.tag == tag:
            depth -= 1
            if depth == 0:
                yield element
        if depth == 0 and stack:
            stack[-1].remove(element)


def _xlsx_rows(content: bytes) -> list[list[str]]:
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as workbook:
            shared: list[str] = []
            if "xl/sharedStrings.xml" in workbook.namelist():
                with _xlsx_member(workbook, "xl/sharedStrings.xml") as stream:
                    for item in _iter_elements(stream, _XLSX_TAG + "si"):
                        shared.append(
                            "".join(node.text or "" for node in item.iterfind(".//m:t", _XLSX_NS))
                        )
            sheet_name = "xl/worksheets/sheet1.xml"
            if sheet_name not in workbook.namelist():
                sheets = sorted(
                    name
                    for name in workbook.namelist()
                    if name.startswith("xl/worksheets/") and name.endswith(".xml")
                )
                if not sheets:
                    raise ValueError("the Excel workbook has no worksheet")
                sheet_name = sheets[0]
            rows: list[list[str]] = []
            width = 0
            with _xlsx_member(workbook, sheet_name) as stream:
                for row in _iter_elements(stream, _XLSX_TAG + "row"):
                    cells: dict[int, str] = {}
                    for cell in row.iterfind("m:c", _XLSX_NS):
                        index = _column_index(cell.attrib.get("r", ""))
                        # Data past the header's last column is never read,
                        # so it isn't kept either.
                        if rows and index >= width:
                            continue
                        value_node = cell.find("m:v", _XLSX_NS)
                        value = value_node.text if value_node is not None else ""
                        if cell.attrib.get("t") == "s" and value:
                            value = shared[int(value)]
                        elif cell.attrib.get("t") == "inlineStr":
                            value = "".join(
                                node.text or "" for node in cell.iterfind(".//m:t", _XLSX_NS)
                            )
                        cells[index] = value or ""
                    if not cells:
                        continue
                    if not rows:
                        width = max(cells) + 1
                        if width > _MAX_COLUMNS:
                            raise ValueError(_TOO_MANY_COLUMNS)
                    elif len(rows) > _MAX_ROWS:
                        raise ValueError(_TOO_MANY_ROWS)
                    rows.append([cells.get(i, "") for i in range(max(cells) + 1)])
            return rows
    except (
        zipfile.BadZipFile,
        ElementTree.ParseError,
        DefusedXmlException,
        KeyError,
        IndexError,
    ) as exc:
        raise ValueError("the uploaded Excel file is invalid or unsupported") from exc


def _csv_rows(content: bytes) -> list[dict[str, str]]:
    try:
        decoded = content.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError("CSV must be UTF-8 encoded") from exc
    try:
        dialect = csv.Sniffer().sniff(decoded[:4096], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    reader = csv.DictReader(io.StringIO(decoded), dialect=dialect)
    try:
        if not reader.fieldnames:
            raise ValueError("CSV must include a header row")
        if len(reader.fieldnames) > _MAX_COLUMNS:
            raise ValueError(_TOO_MANY_COLUMNS)
        rows: list[dict[str, str]] = []
        for row in reader:
            # Rows are counted as they are read, so a file of millions of
            # short lines is refused before it is held in memory.
            if len(rows) >= _MAX_ROWS:
                raise ValueError(_TOO_MANY_ROWS)
            rows.append(
                {
                    _normalize_header(key or ""): (value or "").strip()
                    for key, value in row.items()
                    if key
                }
            )
        return rows
    except csv.Error as exc:
        raise ValueError(f"the uploaded CSV file is invalid: {exc}") from exc


def _parse_date(value: str) -> date:
    raw = value.strip()
    if not raw:
        raise ValueError("date is required")
    try:
        return date.fromisoformat(raw[:10])
    except ValueError:
        pass
    for pattern in ("%d/%m/%Y", "%m/%d/%Y", "%d-%m-%Y"):
        try:
            parsed = time.strptime(raw, pattern)
            return date(parsed.tm_year, parsed.tm_mon, parsed.tm_mday)
        except ValueError:
            continue
    try:
        serial = Decimal(raw)
        if serial >= 1:
            return date(1899, 12, 30) + timedelta(days=int(serial))
    except (InvalidOperation, OverflowError):
        pass
    raise ValueError(f"invalid date: {raw}")


def _amount_minor(value: str, *, already_minor: bool = False) -> int:
    raw = value.strip().replace(",", "").replace("₦", "").replace("$", "").replace("£", "")
    if not raw:
        return 0
    negative = raw.startswith("(") and raw.endswith(")")
    if negative:
        raw = raw[1:-1]
    try:
        amount = Decimal(raw)
    except InvalidOperation as exc:
        raise ValueError(f"invalid amount: {value}") from exc
    if already_minor:
        result = int(amount)
    else:
        result = int((amount * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))
    return -result if negative else result


def _normalize_header(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", value.strip().lower()).strip("_")


def _rows_from_file(filename: str, content: bytes) -> list[dict[str, str]]:
    suffix = PurePosixPath(filename.lower()).suffix
    if suffix == ".csv":
        return _csv_rows(content)
    if suffix in {".xlsx", ".xlsm"}:
        rows = _xlsx_rows(content)
        if not rows:
            raise ValueError("Excel workbook must include a header row")
        headers = [_normalize_header(value) for value in rows[0]]
        return [
            {
                headers[i]: (values[i] if i < len(values) else "").strip()
                for i in range(len(headers))
                if headers[i]
            }
            for values in rows[1:]
        ]
    raise ValueError("unsupported file type; upload a .csv or .xlsx file")


def parse_bank_statement_file(filename: str, content: bytes) -> list[BankStatementLineCreate]:
    rows = _rows_from_file(filename, content)
    if len(rows) > _MAX_ROWS:
        raise ValueError(f"statement files are limited to {_MAX_ROWS} rows")
    parsed: list[BankStatementLineCreate] = []
    for row_number, row in enumerate(rows, start=2):
        if not any(value.strip() for value in row.values()):
            continue
        date_value = row.get("date") or row.get("statement_date") or row.get("transaction_date")
        description = (
            row.get("description")
            or row.get("details")
            or row.get("narration")
            or row.get("transaction_details")
            or row.get("particulars")
        )
        if not date_value or not description:
            raise ValueError(f"row {row_number}: date and description columns are required")
        try:
            if row.get("amount_minor"):
                amount = _amount_minor(row["amount_minor"], already_minor=True)
            elif row.get("debit") or row.get("credit"):
                debit = _amount_minor(row.get("debit", ""))
                credit = _amount_minor(row.get("credit", ""))
                amount = credit - debit
            else:
                amount_value = row.get("amount") or row.get("transaction_amount")
                if not amount_value:
                    raise ValueError("amount, debit/credit, or amount_minor is required")
                amount = _amount_minor(amount_value)
            if amount == 0:
                raise ValueError("amount cannot be zero")
            parsed.append(
                BankStatementLineCreate(
                    statement_date=_parse_date(date_value),
                    description=description[:500],
                    amount_minor=amount,
                )
            )
        except (ValueError, InvalidOperation) as exc:
            raise ValueError(f"row {row_number}: {exc}") from exc
    if not parsed:
        raise ValueError("the uploaded statement contains no transaction rows")
    return parsed


def import_statement_file(
    db: Session,
    bank_account: CompanyBankAccount,
    *,
    filename: str,
    content: bytes,
) -> tuple[list[BankStatementLine], int]:
    parsed = parse_bank_statement_file(filename, content)
    existing = list(
        db.scalars(
            select(BankStatementLine).where(
                BankStatementLine.org_id == bank_account.org_id,
                BankStatementLine.bank_account_id == bank_account.id,
            )
        )
    )
    fingerprints = {
        (line.statement_date, line.description.strip().casefold(), line.amount_minor)
        for line in existing
    }
    imported: list[BankStatementLine] = []
    duplicates = 0
    for item in parsed:
        ensure_statement_date_editable(db, bank_account, item.statement_date)
        fingerprint = (
            item.statement_date,
            item.description.strip().casefold(),
            item.amount_minor,
        )
        if fingerprint in fingerprints:
            duplicates += 1
            continue
        fingerprints.add(fingerprint)
        imported.append(
            BankStatementLine(
                org_id=bank_account.org_id,
                bank_account_id=bank_account.id,
                statement_date=item.statement_date,
                description=item.description,
                amount_minor=item.amount_minor,
            )
        )
    db.add_all(imported)
    db.flush()
    return imported, duplicates
