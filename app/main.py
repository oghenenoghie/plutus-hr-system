import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from apscheduler.schedulers.background import BackgroundScheduler
from fastapi import FastAPI, Request, status
from fastapi.dependencies.models import Dependant
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from fastapi.routing import APIRoute, iter_route_contexts
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware
from sqlalchemy.exc import OperationalError

from app.api.v1.accounting_categories import router as accounting_categories_router
from app.api.v1.accounting_periods import router as accounting_periods_router
from app.api.v1.accounting_settings import router as accounting_settings_router
from app.api.v1.analytics import router as analytics_router
from app.api.v1.api_keys import router as api_keys_router
from app.api.v1.approval_instances import router as approval_instances_router
from app.api.v1.approval_workflows import router as approval_workflows_router
from app.api.v1.attendance import router as attendance_router
from app.api.v1.audit_log import router as audit_log_router
from app.api.v1.auth import router as auth_router
from app.api.v1.bank_reconciliation import router as bank_reconciliation_router
from app.api.v1.benefits import router as benefits_router
from app.api.v1.bills import router as bills_router
from app.api.v1.branches import router as branches_router
from app.api.v1.budgets import router as budgets_router
from app.api.v1.candidates import router as candidates_router
from app.api.v1.chart_accounts import router as chart_accounts_router
from app.api.v1.company_bank_accounts import router as company_bank_accounts_router
from app.api.v1.compliance import router as compliance_router
from app.api.v1.contractors import router as contractors_router
from app.api.v1.credit_notes import router as credit_notes_router
from app.api.v1.customers import router as customers_router
from app.api.v1.dashboard import router as dashboard_router
from app.api.v1.departments import router as departments_router
from app.api.v1.direct_expenditures import router as direct_expenditures_router
from app.api.v1.direct_receipts import router as direct_receipts_router
from app.api.v1.disciplinary_cases import router as disciplinary_cases_router
from app.api.v1.document_generation import router as document_generation_router
from app.api.v1.employee_checklists import router as employee_checklists_router
from app.api.v1.employee_documents import router as employee_documents_router
from app.api.v1.employees import router as employees_router
from app.api.v1.expenses import router as expenses_router
from app.api.v1.final_settlement import router as final_settlement_router
from app.api.v1.financial_statements import router as financial_statements_router
from app.api.v1.fixed_assets import router as fixed_assets_router
from app.api.v1.general_ledger import router as general_ledger_router
from app.api.v1.health import router as health_router
from app.api.v1.inventory import router as inventory_router
from app.api.v1.inventory_accounting import router as inventory_accounting_router
from app.api.v1.inventory_control import router as inventory_control_router
from app.api.v1.inventory_operations import router as inventory_operations_router
from app.api.v1.invoices import router as invoices_router
from app.api.v1.job_grades import router as job_grades_router
from app.api.v1.job_postings import router as job_postings_router
from app.api.v1.leave import router as leave_router
from app.api.v1.leave_encashment import router as leave_encashment_router
from app.api.v1.loans import router as loans_router
from app.api.v1.notifications import router as notifications_router
from app.api.v1.object_storage import router as object_storage_router
from app.api.v1.org_chart import router as org_chart_router
from app.api.v1.organisation import router as organisation_router
from app.api.v1.overtime import router as overtime_router
from app.api.v1.pay_runs import router as pay_runs_router
from app.api.v1.payroll_reports import router as payroll_reports_router
from app.api.v1.performance_reviews import router as performance_reviews_router
from app.api.v1.permissions import router as permissions_router
from app.api.v1.policies import router as policies_router
from app.api.v1.posting_account_mappings import router as posting_account_mappings_router
from app.api.v1.probation import router as probation_router
from app.api.v1.public_holidays import router as public_holidays_router
from app.api.v1.quizzes import router as quizzes_router
from app.api.v1.recurring_bills import router as recurring_bills_router
from app.api.v1.recurring_invoices import router as recurring_invoices_router
from app.api.v1.reminders import router as reminders_router
from app.api.v1.reports import router as reports_router
from app.api.v1.segregation_of_duties import router as segregation_of_duties_router
from app.api.v1.shift_roster import router as shift_roster_router
from app.api.v1.shifts import router as shifts_router
from app.api.v1.simulation import router as simulation_router
from app.api.v1.statutory_liabilities import router as statutory_liabilities_router
from app.api.v1.subscriptions import router as subscriptions_router
from app.api.v1.tasks import router as tasks_router
from app.api.v1.tax_codes import router as tax_codes_router
from app.api.v1.tax_settings import router as tax_settings_router
from app.api.v1.training_course_attachments import router as training_course_attachments_router
from app.api.v1.training_courses import router as training_courses_router
from app.api.v1.training_enrollments import router as training_enrollments_router
from app.api.v1.union_memberships import router as union_memberships_router
from app.api.v1.vendors import router as vendors_router
from app.compliance.engine.calculate import MissingEmployeeDataError
from app.compliance.multicountry import TaxConfigurationError
from app.core.config import get_settings
from app.core.db import get_engine
from app.core.db_roles import check_app_connection
from app.core.deps import get_tenant_db, get_untenanted_db
from app.core.logging import configure_logging
from app.core.middleware import RequestIdMiddleware
from app.core.rate_limit import limiter
from app.workers.scheduler import build_scheduler


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    # Tenant isolation at the database: warn (or, with
    # REQUIRE_RLS_ENFORCED, refuse to start) when the application's role
    # ignores row-level security.
    settings = get_settings()
    settings.assert_production_safe()
    enforce = settings.require_rls_enforced
    try:
        with get_engine().connect() as connection:
            check_app_connection(connection, enforce=enforce)
    except OperationalError:
        # The database isn't reachable yet; requests will fail on their own
        # until it is. Only a deployment that demands the check stops here.
        if enforce:
            raise
        logging.getLogger("app.db").warning("could not verify row-level security at startup")
    scheduler: BackgroundScheduler | None = None
    if get_settings().scheduler_enabled:
        scheduler = build_scheduler()
        scheduler.start()
    try:
        yield
    finally:
        if scheduler is not None:
            scheduler.shutdown(wait=False)


def _handle_rate_limit_exceeded(request: Request, exc: Exception) -> Response:
    # Starlette's add_exception_handler wants a Callable[[Request, Exception],
    # Response]; slowapi's own handler is typed against the concrete
    # RateLimitExceeded it's only ever registered for. This is always that
    # exception in practice — add_exception_handler only calls the handler
    # it was registered against — so the narrowing is safe.
    assert isinstance(exc, RateLimitExceeded)
    return _rate_limit_exceeded_handler(request, exc)


def _handle_tax_configuration_error(_request: Request, exc: Exception) -> Response:
    # Wherever statutory rules are resolved (payroll, settlement, simulation,
    # bills, contractors), a country without approved rules fails closed
    # (app/services/jurisdiction.py). That is a refused request, not a fault.
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, content={"detail": str(exc)}
    )


def _handle_missing_employee_data(_request: Request, exc: Exception) -> Response:
    # A country's rules need a figure the employee's record doesn't hold
    # (app/compliance/engine/calculate.py never assumes one): the record
    # needs completing before the run can calculate.
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, content={"detail": str(exc)}
    )


def create_app() -> FastAPI:
    configure_logging()
    settings = get_settings()
    app = FastAPI(title=settings.app_name, lifespan=_lifespan)
    app.state.limiter = limiter
    app.add_exception_handler(RateLimitExceeded, _handle_rate_limit_exceeded)
    app.add_exception_handler(TaxConfigurationError, _handle_tax_configuration_error)
    app.add_exception_handler(MissingEmployeeDataError, _handle_missing_employee_data)
    # Added first (outermost) per FastAPI's own recommended ordering, so a
    # CORS preflight OPTIONS is answered before rate limiting or auth ever
    # runs, and every response (including an error) still carries CORS
    # headers for the browser to accept.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_allowed_origins_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.add_middleware(SlowAPIMiddleware)
    app.add_middleware(RequestIdMiddleware)
    app.include_router(health_router, prefix="/api/v1")
    app.include_router(auth_router, prefix="/api/v1")
    app.include_router(employees_router, prefix="/api/v1")
    app.include_router(employee_checklists_router, prefix="/api/v1")
    app.include_router(employee_documents_router, prefix="/api/v1")
    app.include_router(probation_router, prefix="/api/v1")
    app.include_router(public_holidays_router, prefix="/api/v1")
    app.include_router(pay_runs_router, prefix="/api/v1")
    app.include_router(loans_router, prefix="/api/v1")
    app.include_router(leave_router, prefix="/api/v1")
    app.include_router(final_settlement_router, prefix="/api/v1")
    app.include_router(statutory_liabilities_router, prefix="/api/v1")
    app.include_router(subscriptions_router, prefix="/api/v1")
    app.include_router(tasks_router, prefix="/api/v1")
    app.include_router(simulation_router, prefix="/api/v1")
    app.include_router(expenses_router, prefix="/api/v1")
    app.include_router(benefits_router, prefix="/api/v1")
    app.include_router(dashboard_router, prefix="/api/v1")
    app.include_router(contractors_router, prefix="/api/v1")
    app.include_router(audit_log_router, prefix="/api/v1")
    app.include_router(bank_reconciliation_router, prefix="/api/v1")
    app.include_router(attendance_router, prefix="/api/v1")
    app.include_router(departments_router, prefix="/api/v1")
    app.include_router(direct_expenditures_router, prefix="/api/v1")
    app.include_router(direct_receipts_router, prefix="/api/v1")
    app.include_router(branches_router, prefix="/api/v1")
    app.include_router(job_grades_router, prefix="/api/v1")
    app.include_router(policies_router, prefix="/api/v1")
    app.include_router(shifts_router, prefix="/api/v1")
    app.include_router(shift_roster_router, prefix="/api/v1")
    app.include_router(job_postings_router, prefix="/api/v1")
    app.include_router(candidates_router, prefix="/api/v1")
    app.include_router(performance_reviews_router, prefix="/api/v1")
    app.include_router(permissions_router, prefix="/api/v1")
    app.include_router(training_courses_router, prefix="/api/v1")
    app.include_router(training_course_attachments_router, prefix="/api/v1")
    app.include_router(quizzes_router, prefix="/api/v1")
    app.include_router(training_enrollments_router, prefix="/api/v1")
    app.include_router(disciplinary_cases_router, prefix="/api/v1")
    app.include_router(document_generation_router, prefix="/api/v1")
    app.include_router(notifications_router, prefix="/api/v1")
    app.include_router(object_storage_router, prefix="/api/v1")
    app.include_router(org_chart_router, prefix="/api/v1")
    app.include_router(organisation_router, prefix="/api/v1")
    app.include_router(union_memberships_router, prefix="/api/v1")
    app.include_router(api_keys_router, prefix="/api/v1")
    app.include_router(accounting_categories_router, prefix="/api/v1")
    app.include_router(accounting_periods_router, prefix="/api/v1")
    app.include_router(accounting_settings_router, prefix="/api/v1")
    app.include_router(posting_account_mappings_router, prefix="/api/v1")
    app.include_router(chart_accounts_router, prefix="/api/v1")
    app.include_router(general_ledger_router, prefix="/api/v1")
    app.include_router(vendors_router, prefix="/api/v1")
    app.include_router(bills_router, prefix="/api/v1")
    app.include_router(customers_router, prefix="/api/v1")
    app.include_router(invoices_router, prefix="/api/v1")
    app.include_router(credit_notes_router, prefix="/api/v1")
    app.include_router(recurring_bills_router, prefix="/api/v1")
    app.include_router(recurring_invoices_router, prefix="/api/v1")
    app.include_router(reminders_router, prefix="/api/v1")
    app.include_router(financial_statements_router, prefix="/api/v1")
    app.include_router(fixed_assets_router, prefix="/api/v1")
    app.include_router(budgets_router, prefix="/api/v1")
    app.include_router(reports_router, prefix="/api/v1")
    app.include_router(segregation_of_duties_router, prefix="/api/v1")
    app.include_router(payroll_reports_router, prefix="/api/v1")
    app.include_router(overtime_router, prefix="/api/v1")
    app.include_router(leave_encashment_router, prefix="/api/v1")
    app.include_router(company_bank_accounts_router, prefix="/api/v1")
    app.include_router(approval_workflows_router, prefix="/api/v1")
    app.include_router(approval_instances_router, prefix="/api/v1")
    app.include_router(compliance_router, prefix="/api/v1")
    app.include_router(tax_codes_router, prefix="/api/v1")
    app.include_router(tax_settings_router, prefix="/api/v1")
    app.include_router(analytics_router, prefix="/api/v1")
    app.include_router(inventory_router, prefix="/api/v1")
    app.include_router(inventory_operations_router, prefix="/api/v1")
    app.include_router(inventory_accounting_router, prefix="/api/v1")
    app.include_router(inventory_control_router, prefix="/api/v1")
    _scope_db_dependencies_to_function(app)
    return app


def _scope_db_dependencies_to_function(app: FastAPI) -> None:
    """Force DB session yield-dependencies onto FastAPI's function exit stack so
    session.commit() always completes before the HTTP response is sent to the
    client (preventing read-after-write 404 races on immediate follow-up calls).
    """
    db_deps = {get_tenant_db, get_untenanted_db}

    def _visit(dependant: Dependant) -> None:
        if dependant.call in db_deps:
            dependant.scope = "function"
        for sub in dependant.dependencies:
            _visit(sub)

    for context in iter_route_contexts(app.routes):
        if isinstance(context.original_route, APIRoute):
            _visit(context.dependant)
            _visit(context.original_route.dependant)


app = create_app()
