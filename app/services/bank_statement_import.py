import csv
import io
import re
import time
import zipfile
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import PurePosixPath
from xml.etree import ElementTree

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.bank_statement_line import BankStatementLine
from app.models.company_bank_account import CompanyBankAccount
from app.schemas.company_bank_account import BankStatementLineCreate
from app.services.accounting_periods import require_open_period

_MAX_ROWS = 5000
_XLSX_NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}


def _column_index(reference: str) -> int:
    letters = re.match(r"[A-Z]+", reference.upper())
    if letters is None:
        raise ValueError(f"invalid spreadsheet cell reference: {reference}")
    result = 0
    for char in letters.group():
        result = result * 26 + ord(char) - 64
    return result - 1


def _xlsx_rows(content: bytes) -> list[list[str]]:
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as workbook:
            shared: list[str] = []
            if "xl/sharedStrings.xml" in workbook.namelist():
                root = ElementTree.fromstring(workbook.read("xl/sharedStrings.xml"))
                for item in root.findall("m:si", _XLSX_NS):
                    shared.append(
                        "".join(node.text or "" for node in item.findall(".//m:t", _XLSX_NS))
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
            root = ElementTree.fromstring(workbook.read(sheet_name))
            rows: list[list[str]] = []
            for row in root.findall(".//m:sheetData/m:row", _XLSX_NS):
                cells: dict[int, str] = {}
                for cell in row.findall("m:c", _XLSX_NS):
                    index = _column_index(cell.attrib.get("r", ""))
                    value_node = cell.find("m:v", _XLSX_NS)
                    value = value_node.text if value_node is not None else ""
                    if cell.attrib.get("t") == "s" and value:
                        value = shared[int(value)]
                    elif cell.attrib.get("t") == "inlineStr":
                        value = "".join(
                            node.text or "" for node in cell.findall(".//m:t", _XLSX_NS)
                        )
                    cells[index] = value or ""
                if cells:
                    rows.append([cells.get(i, "") for i in range(max(cells) + 1)])
            return rows
    except (zipfile.BadZipFile, ElementTree.ParseError, KeyError, IndexError) as exc:
        raise ValueError("the uploaded Excel file is invalid or unsupported") from exc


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
        try:
            decoded = content.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise ValueError("CSV must be UTF-8 encoded") from exc
        try:
            dialect = csv.Sniffer().sniff(decoded[:4096], delimiters=",;\t")
        except csv.Error:
            dialect = csv.excel
        reader = csv.DictReader(io.StringIO(decoded), dialect=dialect)
        if not reader.fieldnames:
            raise ValueError("CSV must include a header row")
        return [
            {
                _normalize_header(key or ""): (value or "").strip()
                for key, value in row.items()
                if key
            }
            for row in reader
        ]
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
    for item in parsed:
        require_open_period(db, org_id=bank_account.org_id, entry_date=item.statement_date)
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
