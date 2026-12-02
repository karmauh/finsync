import json
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from sqlalchemy import Engine
from sqlmodel import Session, col, select

from finsync.clock import Clock, local_date
from finsync.db.models import Account, Balance, SyncRun, SyncStatus, Transaction
from finsync.providers.base import BankAccount, BankProvider, BankTransaction, ProviderError
from finsync.sync.dedup import hash_iban, mask_iban, transaction_hashes

DEFAULT_LOOKBACK_DAYS = 183
OVERLAP_DAYS = 7


@dataclass(frozen=True)
class AccountSyncResult:
    iban_masked: str
    currency: str
    fetched: int
    inserted: int
    error: str | None = None


@dataclass(frozen=True)
class SyncResult:
    accounts: tuple[AccountSyncResult, ...]
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.error is None and all(account.error is None for account in self.accounts)


class SyncRunner:
    def __init__(
        self,
        engine: Engine,
        provider: BankProvider,
        clock: Clock,
        iban_salt: str,
        lookback_days: int = DEFAULT_LOOKBACK_DAYS,
        overlap_days: int = OVERLAP_DAYS,
    ) -> None:
        self._engine = engine
        self._provider = provider
        self._clock = clock
        self._iban_salt = iban_salt
        self._lookback_days = lookback_days
        self._overlap_days = overlap_days

    def run(self) -> SyncResult:
        started_at = self._clock.now()
        try:
            bank_accounts = self._provider.list_accounts()
        except ProviderError as error:
            self._log_run(None, started_at, SyncStatus.FAILED, error=str(error))
            return SyncResult(accounts=(), error=str(error))
        return SyncResult(accounts=tuple(self._sync_account(account) for account in bank_accounts))

    def _sync_account(self, bank_account: BankAccount) -> AccountSyncResult:
        started_at = self._clock.now()
        account_id = self._upsert_account(bank_account)
        today = local_date(started_at)
        date_from = self._date_from(account_id, today)
        masked = mask_iban(bank_account.iban)
        fetched = 0
        try:
            transactions = self._provider.fetch_transactions(bank_account, date_from, today)
            fetched = len(transactions)
            balance = self._provider.fetch_balance(bank_account)
        except ProviderError as error:
            self._log_run(
                account_id, started_at, SyncStatus.FAILED, fetched=fetched, error=str(error)
            )
            return AccountSyncResult(masked, bank_account.currency, fetched, 0, str(error))
        iban_hash = hash_iban(bank_account.iban, self._iban_salt)
        hashes = transaction_hashes(iban_hash, transactions)
        with Session(self._engine) as session:
            existing = set(
                session.exec(
                    select(Transaction.dedup_hash).where(col(Transaction.dedup_hash).in_(hashes))
                )
            )
            new_rows = [
                self._to_row(account_id, transaction, dedup_hash, started_at)
                for transaction, dedup_hash in zip(transactions, hashes, strict=True)
                if dedup_hash not in existing
            ]
            session.add_all(new_rows)
            self._upsert_balance(
                session, account_id, balance.amount_minor, balance.currency, balance.as_of
            )
            session.commit()
        self._log_run(
            account_id, started_at, SyncStatus.SUCCESS, fetched=fetched, inserted=len(new_rows)
        )
        return AccountSyncResult(masked, bank_account.currency, fetched, len(new_rows))

    def _upsert_account(self, bank_account: BankAccount) -> int:
        iban_hash = hash_iban(bank_account.iban, self._iban_salt)
        with Session(self._engine) as session:
            account = session.exec(select(Account).where(Account.iban_hash == iban_hash)).first()
            if account is None:
                account = Account(
                    provider=self._provider.name,
                    iban_hash=iban_hash,
                    external_uid=bank_account.external_uid,
                    name=bank_account.name,
                    iban_masked=mask_iban(bank_account.iban),
                    currency=bank_account.currency,
                    created_at=self._clock.now(),
                )
            else:
                account.external_uid = bank_account.external_uid
                account.name = bank_account.name
            session.add(account)
            session.commit()
            session.refresh(account)
            if account.id is None:
                raise RuntimeError("Account was not persisted.")
            return account.id

    def _date_from(self, account_id: int, today: date) -> date:
        with Session(self._engine) as session:
            last_success = session.exec(
                select(SyncRun.started_at)
                .where(SyncRun.account_id == account_id, SyncRun.status == SyncStatus.SUCCESS)
                .order_by(col(SyncRun.started_at).desc())
            ).first()
        if last_success is None:
            return today - timedelta(days=self._lookback_days)
        return local_date(last_success) - timedelta(days=self._overlap_days)

    def _to_row(
        self, account_id: int, transaction: BankTransaction, dedup_hash: str, now: datetime
    ) -> Transaction:
        return Transaction(
            account_id=account_id,
            external_id=transaction.external_id,
            dedup_hash=dedup_hash,
            booking_date=transaction.booking_date,
            value_date=transaction.value_date,
            amount_minor=transaction.amount_minor,
            currency=transaction.currency,
            description=transaction.description,
            counterparty=transaction.counterparty,
            raw_json=json.dumps(dict(transaction.raw), ensure_ascii=False),
            created_at=now,
        )

    def _upsert_balance(
        self, session: Session, account_id: int, amount_minor: int, currency: str, as_of: date
    ) -> None:
        balance = session.exec(
            select(Balance).where(Balance.account_id == account_id, Balance.as_of == as_of)
        ).first()
        if balance is None:
            balance = Balance(
                account_id=account_id,
                amount_minor=amount_minor,
                currency=currency,
                as_of=as_of,
                created_at=self._clock.now(),
            )
        else:
            balance.amount_minor = amount_minor
            balance.currency = currency
        session.add(balance)

    def _log_run(
        self,
        account_id: int | None,
        started_at: datetime,
        status: SyncStatus,
        fetched: int = 0,
        inserted: int = 0,
        error: str | None = None,
    ) -> None:
        with Session(self._engine) as session:
            session.add(
                SyncRun(
                    account_id=account_id,
                    started_at=started_at,
                    finished_at=self._clock.now(),
                    status=status,
                    fetched=fetched,
                    inserted=inserted,
                    error=error,
                )
            )
            session.commit()
