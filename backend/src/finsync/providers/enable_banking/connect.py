from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from urllib.parse import parse_qs, urlsplit

from sqlalchemy import Engine
from sqlmodel import Session, col, select

from finsync.clock import Clock
from finsync.db.models import Account, Consent, ConsentStatus
from finsync.providers.base import BankAccount
from finsync.providers.enable_banking.client import EnableBankingClient
from finsync.providers.enable_banking.provider import PROVIDER_NAME
from finsync.secrets import Secrets
from finsync.sync.dedup import hash_iban, mask_iban

DEFAULT_ASPSP_NAME = "Bank Millennium"
DEFAULT_COUNTRY = "PL"


class AuthorizationError(Exception):
    pass


class AspspNotFoundError(AuthorizationError):
    def __init__(self, name: str, country: str) -> None:
        super().__init__(f"Bank '{name}' ({country}) is not available in Enable Banking.")


class StateMismatchError(AuthorizationError):
    def __init__(self) -> None:
        super().__init__("Authorization response state does not match the request.")


class BankDeniedError(AuthorizationError):
    def __init__(self, error: str, description: str) -> None:
        super().__init__(f"Bank authorization failed: {error}: {description}")


class MissingCodeError(AuthorizationError):
    def __init__(self) -> None:
        super().__init__("Authorization response has no code.")


@dataclass(frozen=True)
class ConnectResult:
    valid_until: datetime
    accounts: tuple[BankAccount, ...]


def connect_bank(
    client: EnableBankingClient,
    engine: Engine,
    secrets: Secrets,
    clock: Clock,
    receive_redirect: Callable[[str], str],
    state_factory: Callable[[], str],
    redirect_url: str,
    aspsp_name: str = DEFAULT_ASPSP_NAME,
    country: str = DEFAULT_COUNTRY,
) -> ConnectResult:
    aspsp = next((item for item in client.list_aspsps(country) if item.name == aspsp_name), None)
    if aspsp is None:
        raise AspspNotFoundError(aspsp_name, country)
    now = clock.now()
    valid_until = now + timedelta(seconds=aspsp.maximum_consent_validity)
    state = state_factory()
    start = client.start_authorization(
        aspsp_name=aspsp.name,
        country=country,
        valid_until=valid_until,
        redirect_url=redirect_url,
        state=state,
    )
    code = _authorization_code(receive_redirect(start.url), state)
    bank_session = client.create_session(code)
    secrets.save_bank_session(bank_session.session_id, bank_session.accounts)
    _store(
        engine,
        secrets,
        bank_session.session_id,
        aspsp.name,
        valid_until,
        now,
        bank_session.accounts,
    )
    return ConnectResult(valid_until=valid_until, accounts=bank_session.accounts)


def _authorization_code(redirect: str, state: str) -> str:
    query = parse_qs(urlsplit(redirect).query)
    if query.get("state", [None])[0] != state:
        raise StateMismatchError
    error = query.get("error", [None])[0]
    if error is not None:
        raise BankDeniedError(error, query.get("error_description", ["no description"])[0])
    code = query.get("code", [""])[0]
    if not code:
        raise MissingCodeError
    return code


def _store(
    engine: Engine,
    secrets: Secrets,
    session_id: str,
    aspsp_name: str,
    valid_until: datetime,
    now: datetime,
    accounts: Sequence[BankAccount],
) -> None:
    salt = secrets.get_or_create_iban_salt()
    with Session(engine) as session:
        active = session.exec(
            select(Consent).where(col(Consent.status) == ConsentStatus.ACTIVE)
        ).all()
        for previous in active:
            previous.status = ConsentStatus.REVOKED
            session.add(previous)
        consent = Consent(
            provider=PROVIDER_NAME,
            session_id=session_id,
            aspsp_name=aspsp_name,
            valid_until=valid_until,
            status=ConsentStatus.ACTIVE,
            created_at=now,
        )
        session.add(consent)
        session.flush()
        for bank_account in accounts:
            iban_hash = hash_iban(bank_account.iban, salt)
            stored = session.exec(
                select(Account).where(col(Account.iban_hash) == iban_hash)
            ).first()
            if stored is None:
                stored = Account(
                    provider=PROVIDER_NAME,
                    iban_hash=iban_hash,
                    external_uid=bank_account.external_uid,
                    name=bank_account.name,
                    iban_masked=mask_iban(bank_account.iban),
                    currency=bank_account.currency,
                    created_at=now,
                )
            else:
                stored.external_uid = bank_account.external_uid
                stored.name = bank_account.name
            stored.consent_id = consent.id
            session.add(stored)
        session.commit()
