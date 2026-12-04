from datetime import UTC, date, datetime
from pathlib import Path

import pytest
import typer
from sqlalchemy import Engine
from sqlmodel import Session, col, func, select
from typer.testing import CliRunner

from finsync.cli import build_app
from finsync.config import Settings
from finsync.db.models import (
    Account,
    Category,
    CategorySource,
    MatchType,
    Rule,
    RuleField,
    RuleSource,
    RuleStatus,
    Transaction,
)
from finsync.providers.base import BankAccount, BankBalance, BankTransaction
from tests.fakes import FakeBankProvider, FixedClock, InMemorySecretStore

NOW = datetime(2026, 12, 3, 8, 0, tzinfo=UTC)
CREATED = datetime(2026, 12, 1, tzinfo=UTC)
MAIN = BankAccount(
    external_uid="uid-1",
    iban="PL00 1234 5678 9012 3456 7890 1234",
    name="Main",
    currency="PLN",
)
CATEGORY_NAMES = (
    "Jedzenie, Restauracje, Transport, Paliwo, Mieszkanie, Rachunki, Subskrypcje, Zdrowie, "
    "Zakupy, Rozrywka, Zwierzęta, Przelewy własne, Przychody, Inne"
)
HEADER = "  ID  Status    Source   Field         Match     Prio  Category          Pattern"
ZABKA_ROW = "   1  active    manual   description   contains     0  Jedzenie          zabka"
PGE_ROW = "   2  proposed  learned  counterparty  contains     0  Rachunki          pge"
UBER_ROW = r"   3  rejected  manual   description   regex       10  Restauracje       uber\s*eats"


def make_provider() -> FakeBankProvider:
    return FakeBankProvider(
        accounts=[MAIN],
        transactions={
            "uid-1": [
                BankTransaction(
                    None, date(2026, 12, 1), None, -1599, "PLN", "ŻABKA Z1234 WARSZAWA", None
                ),
                BankTransaction(
                    None, date(2026, 12, 2), None, 20000, "PLN", "Przelew od Jana", None
                ),
            ]
        },
        balances={"uid-1": BankBalance(1_000_000, "PLN", date(2026, 12, 2))},
    )


@pytest.fixture
def runner() -> CliRunner:
    return CliRunner()


@pytest.fixture
def app(db_path: Path) -> typer.Typer:
    settings = Settings(database_path=db_path, demo_mode=True)
    provider = make_provider()
    return build_app(
        InMemorySecretStore(),
        settings_factory=lambda: settings,
        clock=FixedClock(NOW),
        provider_factory=lambda _s, _c: provider,
    )


def category_id(engine: Engine, name: str) -> int:
    with Session(engine) as session:
        category = session.exec(select(Category).where(Category.name == name)).one()
    assert category.id is not None
    return category.id


def add_transactions(engine: Engine, *rows: tuple[str, str | None, CategorySource | None]) -> None:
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
                counterparty=counterparty,
                category_id=None if source is None else 14,
                category_source=source,
                raw_json="{}",
                created_at=CREATED,
            )
            for number, (description, counterparty, source) in enumerate(rows, start=1)
        )
        session.commit()


def add_rule(
    engine: Engine,
    pattern: str,
    category: str,
    source: RuleSource = RuleSource.MANUAL,
    status: RuleStatus = RuleStatus.ACTIVE,
    field: RuleField = RuleField.DESCRIPTION,
    match_type: MatchType = MatchType.CONTAINS,
    priority: int = 0,
) -> None:
    category_value = category_id(engine, category)
    with Session(engine) as session:
        session.add(
            Rule(
                pattern=pattern,
                field=field,
                match_type=match_type,
                category_id=category_value,
                priority=priority,
                source=source,
                status=status,
                created_at=CREATED,
            )
        )
        session.commit()


def add_listed_rules(engine: Engine) -> None:
    add_rule(engine, "zabka", "Jedzenie")
    add_rule(
        engine,
        "pge",
        "Rachunki",
        source=RuleSource.LEARNED,
        status=RuleStatus.PROPOSED,
        field=RuleField.COUNTERPARTY,
    )
    add_rule(
        engine,
        r"uber\s*eats",
        "Restauracje",
        status=RuleStatus.REJECTED,
        match_type=MatchType.REGEX,
        priority=10,
    )


def categories(engine: Engine) -> list[tuple[str, int | None, CategorySource | None]]:
    with Session(engine) as session:
        rows = session.exec(select(Transaction).order_by(col(Transaction.description))).all()
    return [(row.description, row.category_id, row.category_source) for row in rows]


def rules(engine: Engine) -> list[tuple[str, RuleField, MatchType, int, int, str, str]]:
    with Session(engine) as session:
        rows = session.exec(select(Rule).order_by(col(Rule.id))).all()
    return [
        (
            row.pattern,
            row.field,
            row.match_type,
            row.priority,
            row.category_id,
            row.source,
            row.status,
        )
        for row in rows
    ]


def rule_count(engine: Engine) -> int:
    with Session(engine) as session:
        return session.exec(select(func.count()).select_from(Rule)).one()


def test_init_db_loads_seed_rules(
    runner: CliRunner, app: typer.Typer, engine: Engine, db_path: Path
) -> None:
    result = runner.invoke(app, ["init-db"])

    assert (result.exit_code, result.stdout, rule_count(engine)) == (
        0,
        f"Database ready: {db_path}\n",
        90,
    )


def test_sync_categorizes_new_transactions_with_rules(
    runner: CliRunner, app: typer.Typer, engine: Engine, db_path: Path
) -> None:
    backup = db_path.parent / "backups" / "finsync-20261203T080000Z.db"

    result = runner.invoke(app, ["sync"])

    assert (result.exit_code, result.stdout, categories(engine)) == (
        0,
        f"****1234 PLN: fetched 2, new 2\nBackup: {backup}\n",
        [
            ("Przelew od Jana", category_id(engine, "Przychody"), CategorySource.RULE_MANUAL),
            ("ŻABKA Z1234 WARSZAWA", category_id(engine, "Jedzenie"), CategorySource.RULE_MANUAL),
        ],
    )


@pytest.mark.parametrize(
    "command",
    [["categorize"], ["coverage"], ["rules", "list"], ["rules", "approve", "1"]],
)
def test_commands_reading_rules_require_database(
    runner: CliRunner, app: typer.Typer, db_path: Path, command: list[str]
) -> None:
    result = runner.invoke(app, command)

    assert (result.exit_code, result.stderr) == (
        1,
        f"Error: Database not found at {db_path}. Run 'finsync init-db' first.\n",
    )


def test_categorize_applies_seed_rules_and_reports_what_is_left(
    runner: CliRunner, app: typer.Typer, engine: Engine
) -> None:
    add_transactions(engine, ("BIEDRONKA 1234", None, None), ("SKLEP U JANA", None, None))

    result = runner.invoke(app, ["categorize"])

    assert (result.exit_code, result.stdout, categories(engine)) == (
        0,
        "Updated by rules: 1\nUncategorized: 1 of 2\n",
        [
            ("BIEDRONKA 1234", category_id(engine, "Jedzenie"), CategorySource.RULE_MANUAL),
            ("SKLEP U JANA", None, None),
        ],
    )


def test_rules_list_shows_every_rule(runner: CliRunner, app: typer.Typer, engine: Engine) -> None:
    add_listed_rules(engine)

    result = runner.invoke(app, ["rules", "list"])

    assert (result.exit_code, result.stdout) == (
        0,
        f"{HEADER}\n{ZABKA_ROW}\n{PGE_ROW}\n{UBER_ROW}\n",
    )


def test_rules_list_filters_by_status(runner: CliRunner, app: typer.Typer, engine: Engine) -> None:
    add_listed_rules(engine)

    result = runner.invoke(app, ["rules", "list", "--status", "proposed"])

    assert (result.exit_code, result.stdout) == (0, f"{HEADER}\n{PGE_ROW}\n")


def test_rules_list_without_rules_says_so(
    runner: CliRunner, app: typer.Typer, engine: Engine
) -> None:
    result = runner.invoke(app, ["rules", "list"])

    assert (result.exit_code, result.stdout) == (0, "No rules.\n")


def test_rules_add_stores_trimmed_manual_rule_and_applies_it(
    runner: CliRunner, app: typer.Typer, engine: Engine
) -> None:
    add_transactions(engine, ("ŻABKA Z1234", None, None), ("SKLEP U JANA", None, None))

    result = runner.invoke(app, ["rules", "add", "  Żabka ", "--category", "Jedzenie"])

    food = category_id(engine, "Jedzenie")
    assert (result.exit_code, result.stdout, rules(engine), categories(engine)) == (
        0,
        "Added rule 1: description contains 'Żabka' -> Jedzenie.\nUpdated by rules: 1\n",
        [("Żabka", RuleField.DESCRIPTION, MatchType.CONTAINS, 0, food, "manual", "active")],
        [("SKLEP U JANA", None, None), ("ŻABKA Z1234", food, CategorySource.RULE_MANUAL)],
    )


def test_rules_add_accepts_field_regex_and_priority(
    runner: CliRunner, app: typer.Typer, engine: Engine
) -> None:
    command = [
        "rules",
        "add",
        r"pge\s+obr",
        "-c",
        "Rachunki",
        "--field",
        "counterparty",
        "--regex",
        "--priority",
        "5",
    ]

    result = runner.invoke(app, command)

    assert (result.exit_code, result.stdout, rules(engine)) == (
        0,
        "Added rule 1: counterparty regex 'pge\\s+obr' -> Rachunki.\nUpdated by rules: 0\n",
        [
            (
                r"pge\s+obr",
                RuleField.COUNTERPARTY,
                MatchType.REGEX,
                5,
                category_id(engine, "Rachunki"),
                "manual",
                "active",
            )
        ],
    )


def test_rules_add_with_unknown_category_lists_categories(
    runner: CliRunner, app: typer.Typer, engine: Engine
) -> None:
    result = runner.invoke(app, ["rules", "add", "hebe", "-c", "Kosmetyki"])

    assert (result.exit_code, result.stderr, rule_count(engine)) == (
        1,
        f"Error: Unknown category 'Kosmetyki'. Choose one of: {CATEGORY_NAMES}.\n",
        0,
    )


def test_rules_add_with_invalid_regex_is_rejected(
    runner: CliRunner, app: typer.Typer, engine: Engine
) -> None:
    result = runner.invoke(app, ["rules", "add", "(", "-c", "Jedzenie", "--regex"])

    assert (result.exit_code, result.stderr, rule_count(engine)) == (
        1,
        "Error: Invalid regular expression '(': missing ), unterminated subpattern "
        "at position 0.\n",
        0,
    )


def test_rules_approve_activates_proposed_rule_and_applies_it(
    runner: CliRunner, app: typer.Typer, engine: Engine
) -> None:
    add_transactions(engine, ("Faktura 11/2026", "PGE Obrót S.A.", None))
    add_rule(
        engine,
        "pge",
        "Rachunki",
        source=RuleSource.LEARNED,
        status=RuleStatus.PROPOSED,
        field=RuleField.COUNTERPARTY,
    )

    result = runner.invoke(app, ["rules", "approve", "1"])

    bills = category_id(engine, "Rachunki")
    assert (result.exit_code, result.stdout, rules(engine), categories(engine)) == (
        0,
        "Approved rule 1.\nUpdated by rules: 1\n",
        [("pge", RuleField.COUNTERPARTY, MatchType.CONTAINS, 0, bills, "learned", "active")],
        [("Faktura 11/2026", bills, CategorySource.RULE_LEARNED)],
    )


def test_rules_approve_of_active_rule_fails(
    runner: CliRunner, app: typer.Typer, engine: Engine
) -> None:
    add_rule(engine, "zabka", "Jedzenie")

    result = runner.invoke(app, ["rules", "approve", "1"])

    assert (result.exit_code, result.stderr) == (1, "Error: Rule 1 is active, not proposed.\n")


@pytest.mark.parametrize("action", ["approve", "reject"])
def test_rules_action_on_missing_rule_fails(
    runner: CliRunner, app: typer.Typer, engine: Engine, action: str
) -> None:
    result = runner.invoke(app, ["rules", action, "99"])

    assert (result.exit_code, result.stderr) == (1, "Error: Rule 99 not found.\n")


def test_rules_reject_of_active_rule_clears_its_categories(
    runner: CliRunner, app: typer.Typer, engine: Engine
) -> None:
    add_transactions(engine, ("ŻABKA Z1234", None, CategorySource.RULE_MANUAL))
    add_rule(engine, "zabka", "Inne")

    result = runner.invoke(app, ["rules", "reject", "1"])

    assert (result.exit_code, result.stdout, rules(engine), categories(engine)) == (
        0,
        "Rejected rule 1.\nUpdated by rules: 1\n",
        [("zabka", RuleField.DESCRIPTION, MatchType.CONTAINS, 0, 14, "manual", "rejected")],
        [("ŻABKA Z1234", None, None)],
    )


def test_rules_reject_of_proposed_rule_changes_no_transactions(
    runner: CliRunner, app: typer.Typer, engine: Engine
) -> None:
    add_rule(engine, "pge", "Rachunki", source=RuleSource.LEARNED, status=RuleStatus.PROPOSED)

    result = runner.invoke(app, ["rules", "reject", "1"])

    assert (result.exit_code, result.stdout) == (0, "Rejected rule 1.\nUpdated by rules: 0\n")


def test_rules_reject_of_rejected_rule_fails(
    runner: CliRunner, app: typer.Typer, engine: Engine
) -> None:
    add_rule(engine, "zabka", "Jedzenie", status=RuleStatus.REJECTED)

    result = runner.invoke(app, ["rules", "reject", "1"])

    assert (result.exit_code, result.stderr) == (1, "Error: Rule 1 is already rejected.\n")


def test_coverage_shows_share_of_each_category_source(
    runner: CliRunner, app: typer.Typer, engine: Engine
) -> None:
    add_transactions(
        engine,
        ("BIEDRONKA 1", None, CategorySource.RULE_MANUAL),
        ("SKLEP 2", None, CategorySource.LLM),
        ("SKLEP 3", None, None),
    )

    result = runner.invoke(app, ["coverage"])

    assert (result.exit_code, result.stdout) == (
        0,
        "Transactions: 3\n"
        "Rules: 1 (33.3%)\n"
        "LLM: 1 (33.3%)\n"
        "Manual: 0 (0.0%)\n"
        "Uncategorized: 1 (33.3%)\n",
    )


def test_coverage_without_transactions_says_so(
    runner: CliRunner, app: typer.Typer, engine: Engine
) -> None:
    result = runner.invoke(app, ["coverage"])

    assert (result.exit_code, result.stdout) == (0, "No transactions.\n")


def test_rules_group_without_subcommand_shows_its_help(runner: CliRunner, app: typer.Typer) -> None:
    result = runner.invoke(app, ["rules"])

    assert (
        result.exit_code,
        "Manage categorization rules." in [line.strip() for line in result.output.splitlines()],
        ("list" in result.output, "add" in result.output),
        ("approve" in result.output, "reject" in result.output),
    ) == (2, True, (True, True), (True, True))
