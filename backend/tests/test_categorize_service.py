from collections.abc import Iterator
from datetime import UTC, date, datetime

import pytest
from sqlalchemy import Engine
from sqlmodel import Session, col, select

from finsync.categorize.service import apply_rules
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

CREATED = datetime(2026, 12, 1, tzinfo=UTC)


@pytest.fixture
def session(engine: Engine) -> Iterator[Session]:
    with Session(engine) as db_session:
        yield db_session


def category_id(session: Session, name: str) -> int:
    category = session.exec(select(Category).where(Category.name == name)).one()
    assert category.id is not None
    return category.id


def add_account(session: Session) -> int:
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
    return account.id


def add_tx(
    session: Session,
    account_id: int,
    description: str,
    counterparty: str | None = None,
    category: int | None = None,
    source: CategorySource | None = None,
    amount: int = -1000,
    internal: bool = False,
) -> int:
    transaction = Transaction(
        account_id=account_id,
        dedup_hash=f"{description}-{counterparty}",
        booking_date=date(2026, 11, 20),
        amount_minor=amount,
        currency="PLN",
        description=description,
        counterparty=counterparty,
        is_internal_transfer=internal,
        category_id=category,
        category_source=source,
        raw_json="{}",
        created_at=CREATED,
    )
    session.add(transaction)
    session.flush()
    assert transaction.id is not None
    return transaction.id


def add_rule(
    session: Session,
    pattern: str,
    category: int,
    source: RuleSource = RuleSource.MANUAL,
    status: RuleStatus = RuleStatus.ACTIVE,
    field: RuleField = RuleField.DESCRIPTION,
) -> None:
    session.add(
        Rule(
            pattern=pattern,
            field=field,
            match_type=MatchType.CONTAINS,
            category_id=category,
            priority=0,
            source=source,
            status=status,
            created_at=CREATED,
        )
    )
    session.flush()


def categories(session: Session) -> list[tuple[str, int | None, CategorySource | None]]:
    rows = session.exec(select(Transaction).order_by(col(Transaction.id))).all()
    return [(row.description, row.category_id, row.category_source) for row in rows]


def test_matching_manual_rule_categorizes_transaction(session: Session) -> None:
    food = category_id(session, "Jedzenie")
    account = add_account(session)
    add_tx(session, account, "ŻABKA Z1234 WARSZAWA")
    add_tx(session, account, "PRZELEW WEWNETRZNY")
    add_rule(session, "zabka", food)

    result = apply_rules(session)

    assert (result, categories(session)) == (
        1,
        [
            ("ŻABKA Z1234 WARSZAWA", food, CategorySource.RULE_MANUAL),
            ("PRZELEW WEWNETRZNY", None, None),
        ],
    )


def test_matching_learned_rule_marks_category_as_learned(session: Session) -> None:
    bills = category_id(session, "Rachunki")
    account = add_account(session)
    add_tx(session, account, "Faktura 11/2026", counterparty="PGE Obrót S.A.")
    add_rule(session, "pge", bills, source=RuleSource.LEARNED, field=RuleField.COUNTERPARTY)

    result = apply_rules(session)

    assert (result, categories(session)) == (
        1,
        [("Faktura 11/2026", bills, CategorySource.RULE_LEARNED)],
    )


def test_manual_category_is_never_changed_by_rules(session: Session) -> None:
    food = category_id(session, "Jedzenie")
    other = category_id(session, "Inne")
    account = add_account(session)
    add_tx(session, account, "BIEDRONKA 12", category=other, source=CategorySource.MANUAL)
    add_rule(session, "biedronka", food)

    result = apply_rules(session)

    assert (result, categories(session)) == (
        0,
        [("BIEDRONKA 12", other, CategorySource.MANUAL)],
    )


def test_rule_replaces_category_suggested_by_llm(session: Session) -> None:
    food = category_id(session, "Jedzenie")
    other = category_id(session, "Inne")
    account = add_account(session)
    add_tx(session, account, "LIDL 4410", category=other, source=CategorySource.LLM)
    add_rule(session, "lidl", food)

    result = apply_rules(session)

    assert (result, categories(session)) == (
        1,
        [("LIDL 4410", food, CategorySource.RULE_MANUAL)],
    )


def test_llm_category_stays_when_no_rule_matches(session: Session) -> None:
    other = category_id(session, "Inne")
    account = add_account(session)
    add_tx(session, account, "SKLEP 77", category=other, source=CategorySource.LLM)

    result = apply_rules(session)

    assert (result, categories(session)) == (
        0,
        [("SKLEP 77", other, CategorySource.LLM)],
    )


@pytest.mark.parametrize("status", [RuleStatus.PROPOSED, RuleStatus.REJECTED])
def test_rule_category_is_cleared_when_no_active_rule_matches_any_more(
    session: Session, status: RuleStatus
) -> None:
    food = category_id(session, "Jedzenie")
    account = add_account(session)
    add_tx(session, account, "DINO 123", category=food, source=CategorySource.RULE_LEARNED)
    add_rule(session, "dino", food, source=RuleSource.LEARNED, status=status)

    result = apply_rules(session)

    assert (result, categories(session)) == (1, [("DINO 123", None, None)])


def test_new_rule_is_applied_back_to_earlier_rule_categories(session: Session) -> None:
    food = category_id(session, "Jedzenie")
    shopping = category_id(session, "Zakupy")
    account = add_account(session)
    add_tx(session, account, "ROSSMANN 55", category=food, source=CategorySource.RULE_LEARNED)
    add_rule(session, "rossmann", food, source=RuleSource.LEARNED)
    add_rule(session, "rossmann", shopping)

    result = apply_rules(session)

    assert (result, categories(session)) == (
        1,
        [("ROSSMANN 55", shopping, CategorySource.RULE_MANUAL)],
    )


def test_rules_are_applied_only_to_selected_transactions(session: Session) -> None:
    food = category_id(session, "Jedzenie")
    account = add_account(session)
    add_tx(session, account, "BIEDRONKA 1")
    second = add_tx(session, account, "BIEDRONKA 2")
    add_rule(session, "biedronka", food)

    result = apply_rules(session, [second])

    assert (result, categories(session)) == (
        1,
        [("BIEDRONKA 1", None, None), ("BIEDRONKA 2", food, CategorySource.RULE_MANUAL)],
    )


def test_second_run_without_changes_updates_nothing(session: Session) -> None:
    food = category_id(session, "Jedzenie")
    account = add_account(session)
    add_tx(session, account, "BIEDRONKA 1")
    add_rule(session, "biedronka", food)
    apply_rules(session)

    result = apply_rules(session)

    assert (result, categories(session)) == (
        0,
        [("BIEDRONKA 1", food, CategorySource.RULE_MANUAL)],
    )


def test_transactions_without_matching_rule_do_not_stop_later_ones(session: Session) -> None:
    food = category_id(session, "Jedzenie")
    account = add_account(session)
    add_tx(session, account, "SKLEP 77")
    add_tx(session, account, "BIEDRONKA 1")
    add_tx(session, account, "BIEDRONKA 2")
    add_rule(session, "biedronka", food)

    result = apply_rules(session)

    assert (result, categories(session)) == (
        2,
        [
            ("SKLEP 77", None, None),
            ("BIEDRONKA 1", food, CategorySource.RULE_MANUAL),
            ("BIEDRONKA 2", food, CategorySource.RULE_MANUAL),
        ],
    )


def test_incoming_payment_without_rule_becomes_income(session: Session) -> None:
    income = category_id(session, "Przychody")
    account = add_account(session)
    add_tx(session, account, "WYNAGRODZENIE", amount=850000)
    add_tx(session, account, "SKLEP", amount=-1000)
    add_tx(session, account, "ZERO", amount=0)

    result = apply_rules(session)

    assert (result, categories(session)) == (
        1,
        [
            ("WYNAGRODZENIE", income, CategorySource.RULE_MANUAL),
            ("SKLEP", None, None),
            ("ZERO", None, None),
        ],
    )


def test_matching_rule_wins_over_income_for_refunds(session: Session) -> None:
    shopping = category_id(session, "Zakupy")
    account = add_account(session)
    add_tx(session, account, "ZWROT ALLEGRO", amount=4999)
    add_rule(session, "allegro", shopping)

    apply_rules(session)

    assert categories(session) == [("ZWROT ALLEGRO", shopping, CategorySource.RULE_MANUAL)]


def test_transfer_between_own_accounts_is_not_income(session: Session) -> None:
    account = add_account(session)
    add_tx(session, account, "PRZELEW WLASNY", amount=50000, internal=True)

    result = apply_rules(session)

    assert (result, categories(session)) == (0, [("PRZELEW WLASNY", None, None)])


def test_llm_and_manual_categories_of_incoming_payments_stay(session: Session) -> None:
    other = category_id(session, "Inne")
    account = add_account(session)
    add_tx(session, account, "LLM", category=other, source=CategorySource.LLM, amount=100)
    add_tx(session, account, "MANUAL", category=other, source=CategorySource.MANUAL, amount=100)

    result = apply_rules(session)

    assert (result, categories(session)) == (
        0,
        [("LLM", other, CategorySource.LLM), ("MANUAL", other, CategorySource.MANUAL)],
    )


def test_income_replaces_rule_category_that_no_longer_matches(session: Session) -> None:
    income = category_id(session, "Przychody")
    food = category_id(session, "Jedzenie")
    account = add_account(session)
    add_tx(session, account, "ZWROT", category=food, source=CategorySource.RULE_LEARNED, amount=500)

    result = apply_rules(session)

    assert (result, categories(session)) == (
        1,
        [("ZWROT", income, CategorySource.RULE_MANUAL)],
    )


def test_income_is_not_set_twice(session: Session) -> None:
    account = add_account(session)
    add_tx(session, account, "WYNAGRODZENIE", amount=850000)
    apply_rules(session)

    result = apply_rules(session)

    assert result == 0


def test_incoming_payment_stays_uncategorized_without_income_category(session: Session) -> None:
    session.delete(session.exec(select(Category).where(Category.name == "Przychody")).one())
    session.flush()
    account = add_account(session)
    add_tx(session, account, "WYNAGRODZENIE", amount=850000)

    result = apply_rules(session)

    assert (result, categories(session)) == (0, [("WYNAGRODZENIE", None, None)])


def test_smallest_incoming_payment_is_income(session: Session) -> None:
    income = category_id(session, "Przychody")
    account = add_account(session)
    add_tx(session, account, "ODSETKI", amount=1)

    apply_rules(session)

    assert categories(session) == [("ODSETKI", income, CategorySource.RULE_MANUAL)]
