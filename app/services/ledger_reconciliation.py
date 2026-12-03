import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.ledger import LedgerEntry
from app.models.ledger_statement_line import LedgerStatementLine


@dataclass(frozen=True)
class LedgerStatementLineImport:
    transaction_date: date
    description: str
    amount_minor: int
    external_reference: str | None = None


def _is_duplicate(
    db: Session, *, org_id: uuid.UUID, account_code: str, line: LedgerStatementLineImport
) -> bool:
    query = select(LedgerStatementLine.id).where(
        LedgerStatementLine.org_id == org_id,
        LedgerStatementLine.account_code == account_code,
        LedgerStatementLine.transaction_date == line.transaction_date,
        LedgerStatementLine.amount_minor == line.amount_minor,
    )
    if line.external_reference:
        query = query.where(LedgerStatementLine.external_reference == line.external_reference)
    else:
        query = query.where(
            LedgerStatementLine.description == line.description,
            LedgerStatementLine.external_reference.is_(None),
        )
    return db.scalar(query.limit(1)) is not None


def import_statement_lines(
    db: Session, *, org_id: uuid.UUID, account_code: str, lines: list[LedgerStatementLineImport]
) -> list[LedgerStatementLine]:
    rows: list[LedgerStatementLine] = []
    seen: set[tuple[date, int, str, str | None]] = set()
    for item in lines:
        fingerprint = (
            item.transaction_date,
            item.amount_minor,
            item.description.strip().casefold(),
            item.external_reference.strip() if item.external_reference else None,
        )
        if fingerprint in seen or _is_duplicate(
            db, org_id=org_id, account_code=account_code, line=item
        ):
            continue
        seen.add(fingerprint)
        rows.append(
            LedgerStatementLine(
                org_id=org_id,
                account_code=account_code,
                transaction_date=item.transaction_date,
                description=item.description.strip(),
                amount_minor=item.amount_minor,
                external_reference=item.external_reference.strip()
                if item.external_reference
                else None,
            )
        )
    db.add_all(rows)
    db.flush()
    return rows


def match_statement_line(
    db: Session,
    line: LedgerStatementLine,
    *,
    ledger_entry_id: uuid.UUID,
    matched_by: uuid.UUID | None,
) -> LedgerStatementLine:
    if line.matched_ledger_entry_id is not None:
        raise ValueError("this statement line is already matched")

    ledger_entry = db.get(LedgerEntry, ledger_entry_id)
    if ledger_entry is None or ledger_entry.org_id != line.org_id:
        raise ValueError("ledger entry not found")
    if ledger_entry.account != line.account_code:
        raise ValueError(
            f"ledger entry is on account {ledger_entry.account!r}, not {line.account_code!r}"
        )
    already_matched = db.scalar(
        select(LedgerStatementLine).where(
            LedgerStatementLine.matched_ledger_entry_id == ledger_entry_id
        )
    )
    if already_matched is not None:
        raise ValueError("this ledger entry is already matched to another statement line")

    ledger_contribution = ledger_entry.debit_minor - ledger_entry.credit_minor
    if ledger_contribution != line.amount_minor:
        raise ValueError(
            f"amount mismatch: statement line is {line.amount_minor}, "
            f"ledger entry is {ledger_contribution}"
        )

    line.matched_ledger_entry_id = ledger_entry_id
    line.matched_at = datetime.now(UTC)
    line.matched_by = matched_by
    db.add(line)
    db.flush()
    return line


def auto_match_statement_lines(
    db: Session, *, org_id: uuid.UUID, account_code: str, matched_by: uuid.UUID | None
) -> dict[str, int]:
    """Match only unambiguous exact-amount candidates within a three-day window.

    Ambiguous and unmatched rows are deliberately left for human review.
    """
    lines = list(
        db.scalars(
            select(LedgerStatementLine)
            .where(
                LedgerStatementLine.org_id == org_id,
                LedgerStatementLine.account_code == account_code,
                LedgerStatementLine.matched_ledger_entry_id.is_(None),
            )
            .order_by(LedgerStatementLine.transaction_date, LedgerStatementLine.id)
        )
    )
    matched = ambiguous = unmatched = 0
    for line in lines:
        candidates = list(
            db.scalars(
                select(LedgerEntry).where(
                    LedgerEntry.org_id == org_id,
                    LedgerEntry.account == account_code,
                    (LedgerEntry.debit_minor - LedgerEntry.credit_minor) == line.amount_minor,
                    LedgerEntry.id.not_in(
                        select(LedgerStatementLine.matched_ledger_entry_id).where(
                            LedgerStatementLine.matched_ledger_entry_id.is_not(None)
                        )
                    ),
                )
            )
        )
        candidates = [
            entry
            for entry in candidates
            if abs((entry.created_at.date() - line.transaction_date).days) <= 3
        ]
        if len(candidates) == 1:
            match_statement_line(db, line, ledger_entry_id=candidates[0].id, matched_by=matched_by)
            matched += 1
        elif len(candidates) > 1:
            ambiguous += 1
        else:
            unmatched += 1
    return {"matched": matched, "ambiguous": ambiguous, "unmatched": unmatched}


def unmatch_statement_line(db: Session, line: LedgerStatementLine) -> LedgerStatementLine:
    if line.matched_ledger_entry_id is None:
        raise ValueError("this statement line is not matched")
    line.matched_ledger_entry_id = None
    line.matched_at = None
    line.matched_by = None
    db.add(line)
    db.flush()
    return line


@dataclass(frozen=True)
class LedgerReconciliationStatus:
    unmatched_statement_lines: list[LedgerStatementLine]
    unmatched_ledger_entries: list[LedgerEntry]


def reconciliation_status(
    db: Session, org_id: uuid.UUID, account_code: str
) -> LedgerReconciliationStatus:
    unmatched_statement_lines = list(
        db.scalars(
            select(LedgerStatementLine)
            .where(
                LedgerStatementLine.org_id == org_id,
                LedgerStatementLine.account_code == account_code,
                LedgerStatementLine.matched_ledger_entry_id.is_(None),
            )
            .order_by(LedgerStatementLine.transaction_date)
        )
    )
    matched_ledger_entry_ids = select(LedgerStatementLine.matched_ledger_entry_id).where(
        LedgerStatementLine.matched_ledger_entry_id.is_not(None)
    )
    unmatched_ledger_entries = list(
        db.scalars(
            select(LedgerEntry)
            .where(
                LedgerEntry.org_id == org_id,
                LedgerEntry.account == account_code,
                LedgerEntry.id.not_in(matched_ledger_entry_ids),
            )
            .order_by(LedgerEntry.created_at)
        )
    )
    return LedgerReconciliationStatus(
        unmatched_statement_lines=unmatched_statement_lines,
        unmatched_ledger_entries=unmatched_ledger_entries,
    )
