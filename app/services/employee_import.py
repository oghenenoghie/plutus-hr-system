import csv
import io
import uuid
from dataclasses import dataclass

from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.employee import Employee
from app.schemas.employees import EmployeeCreate
from app.services.employee_provisioning import assign_unique_login_code


@dataclass(frozen=True)
class EmployeeImportRowError:
    row: int
    employee_number: str | None
    error: str


@dataclass(frozen=True)
class EmployeeImportResult:
    created: list[Employee]
    row_errors: list[EmployeeImportRowError]


def bulk_import_employees(
    db: Session, *, org_id: uuid.UUID, csv_content: str
) -> EmployeeImportResult:
    """Import each valid CSV row independently.

    Headers are matched case-insensitively after trimming whitespace and a
    possible UTF-8 BOM. Only non-empty supplied cells are passed to
    EmployeeCreate, so absent optional fields stay unset and model defaults
    apply only where the employee schema explicitly defines them.

    The database requires employee_number, full_name, state_of_residence,
    employment_type, date_of_joining and the basic/housing/transport pay
    components for a new employee. Those values must be present in the source;
    the importer never fabricates identity, employment or salary data.
    """
    reader = csv.DictReader(io.StringIO(csv_content.removeprefix("\ufeff")))
    created: list[Employee] = []
    row_errors: list[EmployeeImportRowError] = []

    if not reader.fieldnames:
        return EmployeeImportResult(
            created=[],
            row_errors=[
                EmployeeImportRowError(
                    row=1, employee_number=None, error="CSV header row is missing"
                )
            ],
        )

    normalized_headers = [(header or "").strip().lower() for header in reader.fieldnames]
    if any(not header for header in normalized_headers):
        return EmployeeImportResult(
            created=[],
            row_errors=[
                EmployeeImportRowError(
                    row=1, employee_number=None, error="Every column must have a header"
                )
            ],
        )
    if len(set(normalized_headers)) != len(normalized_headers):
        return EmployeeImportResult(
            created=[],
            row_errors=[
                EmployeeImportRowError(
                    row=1, employee_number=None, error="Duplicate column headers are not allowed"
                )
            ],
        )

    reader.fieldnames = normalized_headers

    for index, raw_row in enumerate(reader, start=2):
        employee_number = (raw_row.get("employee_number") or "").strip() or None
        # Empty cells mean "not supplied". This is especially important for
        # optional UUID/date fields, which should not fail validation merely
        # because a spreadsheet cell is blank.
        cleaned = {
            key: value.strip()
            for key, value in raw_row.items()
            if key and value is not None and value.strip()
        }

        try:
            parsed = EmployeeCreate.model_validate(cleaned)
        except ValidationError as exc:
            first_error = exc.errors()[0]
            field = ".".join(str(part) for part in first_error.get("loc", ()))
            message = first_error["msg"]
            error = f"{field}: {message}" if field else message
            row_errors.append(
                EmployeeImportRowError(row=index, employee_number=employee_number, error=error)
            )
            continue

        employee = Employee(org_id=org_id, **parsed.model_dump())
        try:
            with db.begin_nested():
                db.add(employee)
                db.flush()
        except IntegrityError:
            row_errors.append(
                EmployeeImportRowError(
                    row=index,
                    employee_number=employee_number,
                    error="Employee number already exists in this organisation",
                )
            )
            continue

        if not assign_unique_login_code(db, employee):
            row_errors.append(
                EmployeeImportRowError(
                    row=index,
                    employee_number=employee_number,
                    error="Could not assign a unique login code",
                )
            )
            continue

        created.append(employee)

    return EmployeeImportResult(created=created, row_errors=row_errors)
