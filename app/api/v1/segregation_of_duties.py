from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy.orm import Session

from app.core.deps import get_tenant_db, require_roles
from app.core.security import TokenClaims
from app.models.membership import Role
from app.schemas.segregation_of_duties import SegregationOfDutiesReportOut
from app.services import report_export as export
from app.services.audit import record_audit_event
from app.services.segregation_of_duties import segregation_of_duties_report

router = APIRouter(prefix="/reports/segregation-of-duties", tags=["reports"])

# The same readers as the other accounting reports (app/api/v1/reports.py
# _VIEW): read-only, so the auditor sees it too.
_VIEW = require_roles(Role.ADMIN, Role.PAYROLL_MANAGER, Role.ACCOUNTANT, Role.AUDITOR)


def _report(
    db: Session, claims: TokenClaims, from_date: date | None, to_date: date | None
) -> SegregationOfDutiesReportOut:
    try:
        return segregation_of_duties_report(
            db, org_id=claims.org_id, from_date=from_date, to_date=to_date
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.get("", response_model=SegregationOfDutiesReportOut)
def get_segregation_of_duties_report(
    from_date: date | None = None,
    to_date: date | None = None,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_VIEW),
) -> SegregationOfDutiesReportOut:
    """Transactions where one login took two steps that should be split
    between two people, whose second step falls between from_date and
    to_date (Nigeria calendar days, inclusive; open-ended when omitted)."""
    return _report(db, claims, from_date, to_date)


@router.get("/export")
def export_segregation_of_duties_report(
    from_date: date | None = None,
    to_date: date | None = None,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_VIEW),
) -> Response:
    """The same findings as a CSV file."""
    report = _report(db, claims, from_date, to_date)
    period = (
        f"{from_date.isoformat() if from_date else 'the start'} to "
        f"{to_date.isoformat() if to_date else 'today'}"
    )
    table = export.ReportTable(
        title="Segregation of duties",
        filename="segregation-of-duties",
        subtitle=[f"Second step taken from {period}"],
        headers=[
            "Check",
            "Reference",
            "Login",
            "First step",
            "First step at",
            "Second step",
            "Second step at",
        ],
        rows=[
            [
                finding.rule_label,
                finding.reference or "",
                finding.account_email or str(finding.account_id),
                finding.first_step,
                finding.first_step_at.isoformat(),
                finding.second_step,
                finding.second_step_at.isoformat(),
            ]
            for finding in report.findings
        ],
    )
    record_audit_event(
        db,
        org_id=claims.org_id,
        account_id=claims.account_id,
        role=claims.role,
        action="report.segregation_of_duties.export",
        entity_type="report",
        metadata={"rows": len(table.rows), "period": period},
    )
    return Response(
        content=export.to_csv(table),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{table.filename}.csv"'},
    )
