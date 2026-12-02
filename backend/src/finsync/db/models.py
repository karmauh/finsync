from datetime import date, datetime
from enum import StrEnum

from sqlalchemy import Column, UniqueConstraint
from sqlalchemy import Enum as SAEnum
from sqlmodel import Field, SQLModel

from finsync.db.types import UTCDateTime


class ConsentStatus(StrEnum):
    ACTIVE = "active"
    EXPIRED = "expired"
    REVOKED = "revoked"


class CategorySource(StrEnum):
    MANUAL = "manual"
    RULE_MANUAL = "rule_manual"
    RULE_LEARNED = "rule_learned"
    LLM = "llm"


class RuleField(StrEnum):
    DESCRIPTION = "description"
    COUNTERPARTY = "counterparty"


class MatchType(StrEnum):
    CONTAINS = "contains"
    REGEX = "regex"


class RuleSource(StrEnum):
    MANUAL = "manual"
    LEARNED = "learned"


class RuleStatus(StrEnum):
    ACTIVE = "active"
    PROPOSED = "proposed"
    REJECTED = "rejected"


class SyncStatus(StrEnum):
    SUCCESS = "success"
    FAILED = "failed"


def enum_column[E: StrEnum](enum_class: type[E], *, nullable: bool = False) -> Column[E]:
    return Column(
        SAEnum(
            enum_class,
            native_enum=False,
            length=32,
            values_callable=lambda members: [member.value for member in members],
        ),
        nullable=nullable,
    )


class Consent(SQLModel, table=True):
    __tablename__ = "consents"

    id: int | None = Field(default=None, primary_key=True)
    provider: str
    session_id: str
    aspsp_name: str
    valid_until: datetime = Field(sa_type=UTCDateTime)
    status: ConsentStatus = Field(sa_column=enum_column(ConsentStatus))
    created_at: datetime = Field(sa_type=UTCDateTime)


class Account(SQLModel, table=True):
    __tablename__ = "accounts"

    id: int | None = Field(default=None, primary_key=True)
    provider: str
    iban_hash: str = Field(unique=True)
    external_uid: str
    consent_id: int | None = Field(default=None, foreign_key="consents.id")
    name: str
    iban_masked: str
    currency: str
    created_at: datetime = Field(sa_type=UTCDateTime)


class Balance(SQLModel, table=True):
    __tablename__ = "balances"
    __table_args__ = (UniqueConstraint("account_id", "as_of"),)

    id: int | None = Field(default=None, primary_key=True)
    account_id: int = Field(foreign_key="accounts.id", index=True)
    amount_minor: int
    currency: str
    as_of: date
    created_at: datetime = Field(sa_type=UTCDateTime)


class Category(SQLModel, table=True):
    __tablename__ = "categories"

    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(unique=True)
    parent_id: int | None = Field(default=None, foreign_key="categories.id")
    color: str
    monthly_budget_minor: int | None = None


class Transaction(SQLModel, table=True):
    __tablename__ = "transactions"
    __table_args__ = (UniqueConstraint("account_id", "external_id"),)

    id: int | None = Field(default=None, primary_key=True)
    account_id: int = Field(foreign_key="accounts.id", index=True)
    external_id: str | None = None
    dedup_hash: str = Field(unique=True)
    booking_date: date = Field(index=True)
    value_date: date | None = None
    amount_minor: int
    currency: str
    description: str
    counterparty: str | None = None
    is_internal_transfer: bool = False
    category_id: int | None = Field(default=None, foreign_key="categories.id")
    category_source: CategorySource | None = Field(
        default=None, sa_column=enum_column(CategorySource, nullable=True)
    )
    raw_json: str
    created_at: datetime = Field(sa_type=UTCDateTime)


class Rule(SQLModel, table=True):
    __tablename__ = "rules"

    id: int | None = Field(default=None, primary_key=True)
    pattern: str
    field: RuleField = Field(sa_column=enum_column(RuleField))
    match_type: MatchType = Field(sa_column=enum_column(MatchType))
    category_id: int = Field(foreign_key="categories.id")
    priority: int = 0
    source: RuleSource = Field(sa_column=enum_column(RuleSource))
    status: RuleStatus = Field(sa_column=enum_column(RuleStatus))
    created_at: datetime = Field(sa_type=UTCDateTime)


class SyncRun(SQLModel, table=True):
    __tablename__ = "sync_runs"

    id: int | None = Field(default=None, primary_key=True)
    account_id: int | None = Field(default=None, foreign_key="accounts.id", index=True)
    started_at: datetime = Field(sa_type=UTCDateTime)
    finished_at: datetime | None = Field(default=None, sa_type=UTCDateTime)
    status: SyncStatus = Field(sa_column=enum_column(SyncStatus))
    fetched: int = 0
    inserted: int = 0
    api_calls: int = 0
    error: str | None = None


class ApiCall(SQLModel, table=True):
    __tablename__ = "api_calls"

    id: int | None = Field(default=None, primary_key=True)
    account_id: int | None = Field(default=None, foreign_key="accounts.id", index=True)
    endpoint: str
    called_at: datetime = Field(sa_type=UTCDateTime)
    status_code: int | None = None


metadata = SQLModel.metadata
