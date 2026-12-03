import json
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from sqlalchemy import Engine
from sqlmodel import Session, col, select

from finsync.clock import LOCAL_TIMEZONE, Clock, local_date
from finsync.db.models import Account, Balance, SyncRun, SyncStatus, Transaction
from finsync.providers.base import BankAccount, BankProvider, BankTransaction, ProviderError
from finsync.sync.api_calls import ApiCallRecorder
from finsync.sync.budget import AccessBudget, BudgetExhaustedError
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
        budget: AccessBudget | None = None,
        call_recorder: ApiCallRecorder | None = None,
        balance_once_per_day: bool = False,
    ) -> None:
        self._engine = engine
        self._provider = provider
        self._clock = clock
        self._iban_salt = iban_salt
        self._lookback_days = lookback_days
        self._overlap_days = overlap_days
        self._budget = budget
        self._call_recorder = call_recorder
        self._balance_once_per_day = balance_once_per_day

    def run(self) -> SyncResult:
        started_at = self._clock.now()
        try:
            bank_accounts = self._provider.list_accounts()
        except ProviderError as error:
            self._log_run(None, started_at, SyncStatus.FAILED, error=str(error))
            return SyncResult(accounts=(), error=str(error))
        own = {hash_iban(account.iban, self._iban_salt) for account in bank_accounts}
        with Session(self._engine) as session:
            own.update(session.exec(select(Account.iban_hash)))
        return SyncResult(
            accounts=tuple(self._sync_account(account, own) for account in bank_accounts)
        )

    def _sync_account(self, bank_account: BankAccount, own: set[str]) -> AccountSyncResult:
        started_at = self._clock.now()
        account_id = self._upsert_account(bank_account)
        today = local_date(started_at)
        date_from = self._date_from(account_id, today)
        masked = mask_iban(bank_account.iban)
        if self._budget is not None:
            try:
                self._budget.ensure_available(account_id, masked)
            except BudgetExhaustedError as error:
                self._log_run(account_id, started_at, SyncStatus.FAILED, error=str(error))
                return AccountSyncResult(masked, bank_account.currency, 0, 0, str(error))
        if self._call_recorder is not None:
            self._call_recorder.start(account_id)
        fetched = 0
        try:
            transactions = self._provider.fetch_transactions(bank_account, date_from, today)
            fetched = len(transactions)
            balance = (
                None
                if self._balance_once_per_day and self._has_balance(account_id, today)
                else self._provider.fetch_balance(bank_account)
            )
        except ProviderError as error:
            self._log_run(
                account_id,
                started_at,
                SyncStatus.FAILED,
                fetched=fetched,
                api_calls=self._finish_calls(),
                error=str(error),
            )
            return AccountSyncResult(masked, bank_account.currency, fetched, 0, str(error))
        api_calls = self._finish_calls()
        iban_hash = hash_iban(bank_account.iban, self._iban_salt)
        hashes = transaction_hashes(iban_hash, transactions)
        with Session(self._engine) as session:
            existing = set(
                session.exec(
                    select(Transaction.dedup_hash).where(col(Transaction.dedup_hash).in_(hashes))
                )
            )
            new_rows = [
                self._to_row(account_id, transaction, dedup_hash, started_at, own)
                for transaction, dedup_hash in zip(transactions, hashes, strict=True)
                if dedup_hash not in existing
            ]
            session.add_all(new_rows)
            if balance is not None:
                self._upsert_balance(
                    session, account_id, balance.amount_minor, balance.currency, balance.as_of
                )
            session.commit()
        self._log_run(
            account_id,
            started_at,
            SyncStatus.SUCCESS,
            fetched=fetched,
            inserted=len(new_rows),
            api_calls=api_calls,
        )
        return AccountSyncResult(masked, bank_account.currency, fetched, len(new_rows))

    def _finish_calls(self) -> int:
        if self._call_recorder is None:
            return 0
        return self._call_recorder.finish()

    def _has_balance(self, account_id: int, today: date) -> bool:
        with Session(self._engine) as session:
            existing = session.exec(
                select(Balance.id).where(
                    Balance.account_id == account_id,
                    col(Balance.created_at) >= datetime.combine(today, time(), LOCAL_TIMEZONE),
                )
            ).first()
        return existing is not None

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
        self,
        account_id: int,
        transaction: BankTransaction,
        dedup_hash: str,
        now: datetime,
        own: set[str],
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
            is_internal_transfer=transaction.counterparty_account is not None
            and hash_iban(transaction.counterparty_account, self._iban_salt) in own,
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
        api_calls: int = 0,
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
                    api_calls=api_calls,
                    error=error,
                )
            )
            session.commit()
