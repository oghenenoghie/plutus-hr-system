import csv
import io

from sqlalchemy import select\nfrom sqlalchemy.orm import Session

from app.models.company_bank_account import CompanyBankAccount
from app.models.bank_statement_line_allocation import BankStatementLineAllocation
from sqlalchemy import select
from app.services.bank_reconciliation import list_statement_lines, reconciliation_summary


def build_reconciliation_csv(db: Session, bank_account: CompanyBankAccount) -> str:
    summary = reconciliation_summary(db, bank_account)
    lines = list_statement_lines(db, bank_account)
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(["Bank Reconciliation Report"])
    writer.writerow(["Bank", bank_account.bank_name])
    writer.writerow(["Account Name", bank_account.account_name])
    writer.writerow(["Account Number", bank_account.account_number])
    writer.writerow(["Ledger Account", bank_account.chart_account_code])
    writer.writerow(["Bank Balance (minor units)", summary.bank_balance_minor])
    writer.writerow(["Ledger Balance (minor units)", summary.ledger_balance_minor])
    writer.writerow(["Difference (minor units)", summary.difference_minor])
    writer.writerow([])
    writer.writerow(
        [
            "Transaction Date",
            "Description",
            "Amount (minor units)",
            "Status",
            "Matched Ledger Entry IDs",
        ]
    )
    allocations = list(
        db.scalars(
            select(BankStatementLineAllocation).where(
                BankStatementLineAllocation.org_id == bank_account.org_id,
                BankStatementLineAllocation.statement_line_id.in_([line.id for line in lines]),
            )
        )
    )
    allocations_by_line: dict[object, list[BankStatementLineAllocation]] = {}
    for allocation in allocations:
        allocations_by_line.setdefault(allocation.statement_line_id, []).append(allocation)
    for line in lines:
        matched_ids = [
            str(item.ledger_entry_id) for item in allocations_by_line.get(line.id, [])
        ]
        if not matched_ids and line.matched_ledger_entry_id is not None:
            matched_ids = [str(line.matched_ledger_entry_id)]
        writer.writerow(
            [
                line.statement_date.isoformat(),
                line.description,
                line.amount_minor,
                "Matched" if matched_ids else "Unmatched",
                ";".join(matched_ids),
            ]
        )
    writer.writerow([])
    writer.writerow(["Unmatched Ledger Entries"])
    writer.writerow(
        [
            "Created At",
            "Description",
            "Account",
            "Debit (minor units)",
            "Credit (minor units)",
            "Ledger Entry ID",
        ]
    )
    for entry in summary.unmatched_ledger_entries:
        writer.writerow(
            [
                entry.created_at.isoformat(),
                entry.description or "",
                entry.account,
                entry.debit_minor,
                entry.credit_minor,
                str(entry.id),
            ]
        )
    return output.getvalue()
