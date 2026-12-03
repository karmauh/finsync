from collections.abc import Iterator
from datetime import UTC, date, datetime

import pytest
from sqlalchemy import Engine
from sqlmodel import Session, col, select

from finsync.categorize.rules import InvalidPatternError
from finsync.categorize.service import (
    CategoryChange,
    RuleNotFoundError,
    RuleReview,
    RuleStatusError,
    TransactionNotFoundError,
    review_rule,
    set_category,
)
from finsync.db.models import (
    CategorySource,
    MatchType,
    Rule,
    RuleField,
    RuleSource,
    RuleStatus,
    Transaction,
)
from finsync.reports.queries import UnknownCategoryError
from tests.fakes import FixedClock
from tests.query_data import add_account, add_tx

FOOD = 1
RESTAURANTS = 2
FUEL = 4
CREATED = datetime(2026, 11, 1, tzinfo=UTC)
NOW = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
DAY = date(2026, 11, 20)

TxState = tuple[int | None, int | None, CategorySource | None]
RuleState = tuple[int | None, str, RuleField, MatchType, int, int, RuleSource, RuleStatus, datetime]


@pytest.fixture
def session(engine: Engine) -> Iterator[Session]:
    with Session(engine) as db_session:
        yield db_session


def add_categorized(
    session: Session,
    account_id: int,
    counterparty: str | None,
    category_id: int,
    source: CategorySource,
    description: str = "x",
) -> int:
    transaction_id = add_tx(
        session,
        account_id,
        DAY,
        -1000,
        category_id=category_id,
        description=description,
        counterparty=counterparty,
    )
    transaction = session.get(Transaction, transaction_id)
    assert transaction is not None
    transaction.category_source = source
    session.add(transaction)
    session.flush()
    return transaction_id


def add_rule(
    session: Session,
    pattern: str,
    category_id: int,
    status: RuleStatus,
    field: RuleField = RuleField.COUNTERPARTY,
    source: RuleSource = RuleSource.LEARNED,
) -> int:
    rule = Rule(
        pattern=pattern,
        field=field,
        match_type=MatchType.CONTAINS,
        category_id=category_id,
        priority=0,
        source=source,
        status=status,
        created_at=CREATED,
    )
    session.add(rule)
    session.flush()
    assert rule.id is not None
    return rule.id


def tx_states(session: Session) -> list[TxState]:
    transactions = session.exec(select(Transaction).order_by(col(Transaction.id))).all()
    return [(tx.id, tx.category_id, tx.category_source) for tx in transactions]


def rule_states(session: Session) -> list[RuleState]:
    rules = session.exec(select(Rule).order_by(col(Rule.id))).all()
    return [
        (
            rule.id,
            rule.pattern,
            rule.field,
            rule.match_type,
            rule.category_id,
            rule.priority,
            rule.source,
            rule.status,
            rule.created_at,
        )
        for rule in rules
    ]


def test_approving_proposed_rule_activates_it_and_applies_it(session: Session) -> None:
    account = add_account(session)
    add_rule(session, "orlen", FUEL, RuleStatus.PROPOSED)
    add_tx(session, account, DAY, -1000, counterparty="ORLEN S.A.")
    add_tx(session, account, DAY, -1000, counterparty="Lidl")

    result = review_rule(session, 1, approve=True)

    assert (result, tx_states(session)) == (
        RuleReview(rule_id=1, status=RuleStatus.ACTIVE, updated=1),
        [(1, FUEL, CategorySource.RULE_LEARNED), (2, None, None)],
    )


@pytest.mark.parametrize(
    ("status", "message"),
    [
        (RuleStatus.ACTIVE, r"^Rule 1 is active, not proposed\.$"),
        (RuleStatus.REJECTED, r"^Rule 1 is rejected, not proposed\.$"),
    ],
)
def test_approving_rule_that_is_not_proposed_is_refused_without_changes(
    session: Session, status: RuleStatus, message: str
) -> None:
    account = add_account(session)
    add_rule(session, "orlen", FUEL, status)
    add_tx(session, account, DAY, -1000, counterparty="ORLEN S.A.")

    with pytest.raises(RuleStatusError, match=message):
        review_rule(session, 1, approve=True)

    assert (rule_states(session)[0][7], tx_states(session)) == (status, [(1, None, None)])


def test_rejecting_proposed_rule_marks_it_rejected(session: Session) -> None:
    account = add_account(session)
    add_rule(session, "orlen", FUEL, RuleStatus.PROPOSED)
    add_tx(session, account, DAY, -1000, counterparty="ORLEN S.A.")

    result = review_rule(session, 1, approve=False)

    assert (result, rule_states(session)[0][7], tx_states(session)) == (
        RuleReview(rule_id=1, status=RuleStatus.REJECTED, updated=0),
        RuleStatus.REJECTED,
        [(1, None, None)],
    )


def test_rejecting_active_rule_clears_categories_it_assigned(session: Session) -> None:
    account = add_account(session)
    add_rule(session, "orlen", FUEL, RuleStatus.ACTIVE)
    add_categorized(session, account, "ORLEN S.A.", FUEL, CategorySource.RULE_LEARNED)
    add_categorized(session, account, "ORLEN S.A.", RESTAURANTS, CategorySource.MANUAL)

    result = review_rule(session, 1, approve=False)

    assert (result, tx_states(session)) == (
        RuleReview(rule_id=1, status=RuleStatus.REJECTED, updated=1),
        [(1, None, None), (2, RESTAURANTS, CategorySource.MANUAL)],
    )


def test_rejecting_rejected_rule_is_refused(session: Session) -> None:
    add_rule(session, "orlen", FUEL, RuleStatus.REJECTED)

    with pytest.raises(RuleStatusError, match=r"^Rule 1 is already rejected\.$"):
        review_rule(session, 1, approve=False)


@pytest.mark.parametrize("approve", [True, False])
def test_reviewing_missing_rule_is_refused(session: Session, approve: bool) -> None:
    with pytest.raises(RuleNotFoundError, match=r"^Rule 99 not found\.$"):
        review_rule(session, 99, approve=approve)


def test_set_category_marks_transaction_as_manual_without_rule(session: Session) -> None:
    account = add_account(session)
    add_tx(session, account, DAY, -1000, counterparty="Żabka Polska")
    add_tx(session, account, DAY, -1000, counterparty="Żabka Polska")

    result = set_category(session, FixedClock(NOW), 1, FOOD)

    assert (result, tx_states(session), rule_states(session)) == (
        CategoryChange(transaction_id=1, category_id=FOOD, rule_id=None, updated=0),
        [(1, FOOD, CategorySource.MANUAL), (2, None, None)],
        [],
    )


def test_set_category_without_rule_leaves_other_transactions_unchanged(
    session: Session,
) -> None:
    account = add_account(session)
    add_rule(session, "orlen", FUEL, RuleStatus.ACTIVE)
    add_tx(session, account, DAY, -1000, counterparty="Shop")
    add_tx(session, account, DAY, -1000, counterparty="ORLEN S.A.")

    result = set_category(session, FixedClock(NOW), 1, FOOD)

    assert (result, tx_states(session)) == (
        CategoryChange(transaction_id=1, category_id=FOOD, rule_id=None, updated=0),
        [(1, FOOD, CategorySource.MANUAL), (2, None, None)],
    )


@pytest.mark.parametrize(
    "source", [CategorySource.LLM, CategorySource.RULE_LEARNED, CategorySource.MANUAL]
)
def test_set_category_replaces_category_from_any_source(
    session: Session, source: CategorySource
) -> None:
    account = add_account(session)
    add_categorized(session, account, "Shop", RESTAURANTS, source)

    result = set_category(session, FixedClock(NOW), 1, FOOD)

    assert (result, tx_states(session)) == (
        CategoryChange(transaction_id=1, category_id=FOOD, rule_id=None, updated=0),
        [(1, FOOD, CategorySource.MANUAL)],
    )


def test_set_category_with_rule_creates_counterparty_rule_and_applies_it(
    session: Session,
) -> None:
    account = add_account(session)
    add_tx(session, account, DAY, -1000, description="Card 1234", counterparty="Żabka Polska")
    add_tx(session, account, DAY, -1000, counterparty="ŻABKA POLSKA")
    add_categorized(session, account, "Żabka Polska", RESTAURANTS, CategorySource.MANUAL)
    add_categorized(session, account, "Żabka Polska", RESTAURANTS, CategorySource.LLM)
    add_tx(session, account, DAY, -1000, counterparty="Lidl")

    result = set_category(session, FixedClock(NOW), 1, FOOD, create_rule=True)

    assert (result, rule_states(session), tx_states(session)) == (
        CategoryChange(transaction_id=1, category_id=FOOD, rule_id=1, updated=2),
        [
            (
                1,
                "Żabka Polska",
                RuleField.COUNTERPARTY,
                MatchType.CONTAINS,
                FOOD,
                0,
                RuleSource.MANUAL,
                RuleStatus.ACTIVE,
                NOW,
            )
        ],
        [
            (1, FOOD, CategorySource.MANUAL),
            (2, FOOD, CategorySource.RULE_MANUAL),
            (3, RESTAURANTS, CategorySource.MANUAL),
            (4, FOOD, CategorySource.RULE_MANUAL),
            (5, None, None),
        ],
    )


@pytest.mark.parametrize("counterparty", [None, "", "   "])
def test_set_category_with_rule_uses_description_without_counterparty(
    session: Session, counterparty: str | None
) -> None:
    account = add_account(session)
    add_tx(session, account, DAY, -1000, description="NETFLIX.COM 123", counterparty=counterparty)

    result = set_category(session, FixedClock(NOW), 1, FOOD, create_rule=True)

    assert (result, rule_states(session)) == (
        CategoryChange(transaction_id=1, category_id=FOOD, rule_id=1, updated=0),
        [
            (
                1,
                "NETFLIX.COM 123",
                RuleField.DESCRIPTION,
                MatchType.CONTAINS,
                FOOD,
                0,
                RuleSource.MANUAL,
                RuleStatus.ACTIVE,
                NOW,
            )
        ],
    )


def test_set_category_with_rule_trims_pattern(session: Session) -> None:
    account = add_account(session)
    add_tx(session, account, DAY, -1000, counterparty="  Orlen  ")

    set_category(session, FixedClock(NOW), 1, FUEL, create_rule=True)

    assert [state[1] for state in rule_states(session)] == ["Orlen"]


def test_set_category_with_rule_reuses_rule_with_same_normalized_pattern(
    session: Session,
) -> None:
    account = add_account(session)
    add_rule(session, "zabka  polska", RESTAURANTS, RuleStatus.REJECTED)
    add_rule(session, "Żabka Polska", RESTAURANTS, RuleStatus.ACTIVE, field=RuleField.DESCRIPTION)
    add_tx(session, account, DAY, -1000, counterparty="Żabka Polska")
    add_tx(session, account, DAY, -1000, counterparty="ŻABKA POLSKA")

    result = set_category(session, FixedClock(NOW), 1, FOOD, create_rule=True)

    assert (result, rule_states(session), tx_states(session)) == (
        CategoryChange(transaction_id=1, category_id=FOOD, rule_id=1, updated=1),
        [
            (
                1,
                "zabka  polska",
                RuleField.COUNTERPARTY,
                MatchType.CONTAINS,
                FOOD,
                0,
                RuleSource.MANUAL,
                RuleStatus.ACTIVE,
                CREATED,
            ),
            (
                2,
                "Żabka Polska",
                RuleField.DESCRIPTION,
                MatchType.CONTAINS,
                RESTAURANTS,
                0,
                RuleSource.LEARNED,
                RuleStatus.ACTIVE,
                CREATED,
            ),
        ],
        [(1, FOOD, CategorySource.MANUAL), (2, FOOD, CategorySource.RULE_MANUAL)],
    )


def test_set_category_of_missing_transaction_is_refused(session: Session) -> None:
    with pytest.raises(TransactionNotFoundError, match=r"^Transaction 99 not found\.$"):
        set_category(session, FixedClock(NOW), 99, FOOD)


def test_set_unknown_category_is_refused_without_changes(session: Session) -> None:
    account = add_account(session)
    add_tx(session, account, DAY, -1000, counterparty="Shop")

    with pytest.raises(UnknownCategoryError, match=r"^Unknown category id 99\.$"):
        set_category(session, FixedClock(NOW), 1, 99, create_rule=True)

    assert (tx_states(session), rule_states(session)) == ([(1, None, None)], [])


def test_set_category_with_rule_from_empty_text_is_refused_without_changes(
    session: Session,
) -> None:
    account = add_account(session)
    add_tx(session, account, DAY, -1000, description="  ", counterparty=None)

    with pytest.raises(InvalidPatternError, match=r"^Pattern must not be empty\.$"):
        set_category(session, FixedClock(NOW), 1, FOOD, create_rule=True)

    assert (tx_states(session), rule_states(session)) == ([(1, None, None)], [])


def new_counterparty_rule(rule_id: int, pattern: str) -> RuleState:
    return (
        rule_id,
        pattern,
        RuleField.COUNTERPARTY,
        MatchType.CONTAINS,
        FOOD,
        0,
        RuleSource.MANUAL,
        RuleStatus.ACTIVE,
        NOW,
    )


def test_set_category_with_rule_does_not_reuse_rule_on_other_field(session: Session) -> None:
    account = add_account(session)
    add_rule(session, "Żabka Polska", RESTAURANTS, RuleStatus.ACTIVE, field=RuleField.DESCRIPTION)
    add_tx(session, account, DAY, -1000, counterparty="Żabka Polska")

    result = set_category(session, FixedClock(NOW), 1, FOOD, create_rule=True)

    assert (result, rule_states(session)[1:]) == (
        CategoryChange(transaction_id=1, category_id=FOOD, rule_id=2, updated=0),
        [new_counterparty_rule(2, "Żabka Polska")],
    )


def test_set_category_with_rule_does_not_reuse_regex_rule(session: Session) -> None:
    account = add_account(session)
    session.add(
        Rule(
            pattern="Orlen",
            field=RuleField.COUNTERPARTY,
            match_type=MatchType.REGEX,
            category_id=RESTAURANTS,
            priority=0,
            source=RuleSource.LEARNED,
            status=RuleStatus.ACTIVE,
            created_at=CREATED,
        )
    )
    add_tx(session, account, DAY, -1000, counterparty="Orlen")

    result = set_category(session, FixedClock(NOW), 1, FOOD, create_rule=True)

    assert (result, rule_states(session)) == (
        CategoryChange(transaction_id=1, category_id=FOOD, rule_id=2, updated=0),
        [
            (
                1,
                "Orlen",
                RuleField.COUNTERPARTY,
                MatchType.REGEX,
                RESTAURANTS,
                0,
                RuleSource.LEARNED,
                RuleStatus.ACTIVE,
                CREATED,
            ),
            new_counterparty_rule(2, "Orlen"),
        ],
    )
