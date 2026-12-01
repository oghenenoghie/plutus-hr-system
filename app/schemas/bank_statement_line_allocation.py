import uuid

from pydantic import BaseModel, Field, model_validator


class BankStatementLineAllocationItem(BaseModel):
    ledger_entry_id: uuid.UUID
    allocated_minor: int


class BankStatementLineAllocate(BaseModel):
    allocations: list[BankStatementLineAllocationItem] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def unique_ledger_entries(self) -> "BankStatementLineAllocate":
        ids = [item.ledger_entry_id for item in self.allocations]
        if len(ids) != len(set(ids)):
            raise ValueError("each ledger entry may appear only once")
        return self
