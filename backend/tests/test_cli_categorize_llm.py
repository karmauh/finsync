import json
from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
import typer
from sqlalchemy import Engine
from sqlmodel import Session, col, select
from typer.testing import CliRunner

from finsync.categorize.llm import LlmClient, LlmError
from finsync.cli import build_app
from finsync.config import Settings
from finsync.db.models import (
    Account,
    Category,
    CategorySource,
    Rule,
    RuleField,
    RuleSource,
    RuleStatus,
    Transaction,
)
from finsync.providers.base import BankAccount, BankBalance, BankTransaction
from tests.fakes import FakeBankProvider, FakeLlmClient, FixedClock, InMemorySecretStore

NOW = datetime(2026, 12, 3, 8, 0, tzinfo=UTC)
CREATED = datetime(2026, 12, 1, tzinfo=UTC)
MODEL = "claude-test-model"
MAIN = BankAccount(
    external_uid="uid-1",
    iban="PL00 1234 5678 9012 3456 7890 1234",
    name="Main",
    currency="PLN",
)

AppFactory = Callable[[FakeLlmClient | None], typer.Typer]


class RecordingLlmFactory:
    def __init__(self, client: FakeLlmClient | None) -> None:
        self.client = client
        self.calls: list[str] = []

    def __call__(self, model: str) -> LlmClient | None:
        self.calls.append(model)
        return self.client


@pytest.fixture
def runner() -> CliRunner:
    return CliRunner()


@pytest.fixture
def factories() -> list[RecordingLlmFactory]:
    return []


@pytest.fixture
def make_app(db_path: Path, factories: list[RecordingLlmFactory]) -> AppFactory:
    settings = Settings(database_path=db_path, demo_mode=True, llm_model=MODEL)
    provider = FakeBankProvider(
        accounts=[MAIN],
        transactions={
            "uid-1": [
                BankTransaction(None, date(2026, 12, 1), None, -1599, "PLN", "SKLEP U JANA", None)
            ]
        },
        balances={"uid-1": BankBalance(1_000_000, "PLN", date(2026, 12, 1))},
    )

    def factory(client: FakeLlmClient | None) -> typer.Typer:
        llm_factory = RecordingLlmFactory(client)
        factories.append(llm_factory)
        return build_app(
            InMemorySecretStore(),
            settings_factory=lambda: settings,
            clock=FixedClock(NOW),
            provider_factory=lambda _s, _c: provider,
            llm_factory=llm_factory,
        )

    return factory


def category_id(engine: Engine, name: str) -> int:
    with Session(engine) as session:
        category = session.exec(select(Category).where(Category.name == name)).one()
    assert category.id is not None
    return category.id


def add_transactions(engine: Engine, *descriptions: str) -> None:
    with Session(engine) as session:
        account = Account(
            provider="fake",
            iban_hash="hash-1",
            external_uid="uid-1",
            name="Main",
            iban_masked="****1234",
            currency="PLN",
            created_at=CREATED,
        )
        session.add(account)
        session.flush()
        assert account.id is not None
        session.add_all(
            Transaction(
                account_id=account.id,
                dedup_hash=f"tx-{number}",
                booking_date=date(2026, 11, number),
                amount_minor=-1000,
                currency="PLN",
                description=description,
                raw_json="{}",
                created_at=CREATED,
            )
            for number, description in enumerate(descriptions, start=1)
        )
        session.commit()


def categories(engine: Engine) -> list[tuple[str, int | None, CategorySource | None]]:
    with Session(engine) as session:
        rows = session.exec(select(Transaction).order_by(col(Transaction.id))).all()
    return [(row.description, row.category_id, row.category_source) for row in rows]


def proposed_rules(engine: Engine) -> list[tuple[str, RuleField, int, RuleSource]]:
    with Session(engine) as session:
        rows = session.exec(
            select(Rule).where(Rule.status == RuleStatus.PROPOSED).order_by(col(Rule.id))
        ).all()
    return [(row.pattern, row.field, row.category_id, row.source) for row in rows]


def sent_ids(client: FakeLlmClient) -> list[list[int]]:
    return [
        [item["id"] for item in json.loads(prompt)["transactions"]]
        for _system, prompt in client.requests
    ]


def answer(transaction_id: int, category: str, merchant: str | None) -> str:
    return json.dumps(
        {"transactions": [{"id": transaction_id, "category": category, "merchant": merchant}]}
    )


def test_categorize_asks_llm_about_what_rules_left_and_saves_answer(
    runner: CliRunner,
    make_app: AppFactory,
    factories: list[RecordingLlmFactory],
    engine: Engine,
) -> None:
    add_transactions(engine, "BIEDRONKA 1234", "SKLEP U JANA")
    client = FakeLlmClient([answer(2, "Zakupy", "Sklep u Jana")])
    app = make_app(client)

    result = runner.invoke(app, ["categorize", "--llm"])

    shopping = category_id(engine, "Zakupy")
    assert (
        result.exit_code,
        result.stdout,
        factories[0].calls,
        sent_ids(client),
        categories(engine),
        proposed_rules(engine),
    ) == (
        0,
        "Updated by rules: 1\nCategorized by LLM: 1\nProposed rules: 1\nUncategorized: 0 of 2\n",
        [MODEL],
        [[2]],
        [
            ("BIEDRONKA 1234", category_id(engine, "Jedzenie"), CategorySource.RULE_MANUAL),
            ("SKLEP U JANA", shopping, CategorySource.LLM),
        ],
        [("Sklep u Jana", RuleField.DESCRIPTION, shopping, RuleSource.LEARNED)],
    )


def test_categorize_without_llm_flag_does_not_ask_llm(
    runner: CliRunner,
    make_app: AppFactory,
    factories: list[RecordingLlmFactory],
    engine: Engine,
) -> None:
    add_transactions(engine, "BIEDRONKA 1234", "SKLEP U JANA")
    client = FakeLlmClient()
    app = make_app(client)

    result = runner.invoke(app, ["categorize"])

    assert (result.exit_code, result.stdout, factories[0].calls, client.requests) == (
        0,
        "Updated by rules: 1\nUncategorized: 1 of 2\n",
        [],
        [],
    )


def test_categorize_with_llm_flag_without_claude_code_fails_before_any_change(
    runner: CliRunner, make_app: AppFactory, engine: Engine
) -> None:
    add_transactions(engine, "BIEDRONKA 1234", "SKLEP U JANA")
    app = make_app(None)

    result = runner.invoke(app, ["categorize", "--llm"])

    assert (result.exit_code, result.stdout, result.stderr, categories(engine)) == (
        1,
        "",
        "Error: Claude Code CLI not found. Install Claude Code and log in, "
        "or run 'finsync categorize' without --llm.\n",
        [("BIEDRONKA 1234", None, None), ("SKLEP U JANA", None, None)],
    )


def test_categorize_with_nothing_left_after_rules_sends_nothing(
    runner: CliRunner, make_app: AppFactory, engine: Engine
) -> None:
    add_transactions(engine, "BIEDRONKA 1234")
    client = FakeLlmClient()
    app = make_app(client)

    result = runner.invoke(app, ["categorize", "--llm"])

    assert (result.exit_code, result.stdout, client.requests) == (
        0,
        "Updated by rules: 1\nCategorized by LLM: 0\nProposed rules: 0\nUncategorized: 0 of 1\n",
        [],
    )


def test_categorize_reports_llm_error_and_keeps_rule_results(
    runner: CliRunner, make_app: AppFactory, engine: Engine
) -> None:
    add_transactions(engine, "BIEDRONKA 1234", "SKLEP U JANA")
    client = FakeLlmClient(error=LlmError("Anthropic API error: overloaded."))
    app = make_app(client)

    result = runner.invoke(app, ["categorize", "--llm"])

    assert (result.exit_code, result.stdout, result.stderr, categories(engine)) == (
        1,
        "Updated by rules: 1\n",
        "Error: Anthropic API error: overloaded.\n",
        [
            ("BIEDRONKA 1234", category_id(engine, "Jedzenie"), CategorySource.RULE_MANUAL),
            ("SKLEP U JANA", None, None),
        ],
    )


def test_sync_never_asks_llm(
    runner: CliRunner,
    make_app: AppFactory,
    factories: list[RecordingLlmFactory],
    engine: Engine,
) -> None:
    client = FakeLlmClient()
    app = make_app(client)

    result = runner.invoke(app, ["sync"])

    assert (result.exit_code, factories[0].calls, client.requests) == (0, [], [])
