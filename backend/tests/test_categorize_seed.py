from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from sqlalchemy import Engine
from sqlmodel import Session, col, select

from finsync.categorize.rules import best_rule
from finsync.categorize.seed import (
    InvalidSeedRulesError,
    SeedRule,
    UnknownCategoryError,
    default_seed_rules,
    load_seed_rules,
    parse_seed_rules,
)
from finsync.db.models import Category, MatchType, Rule, RuleField, RuleStatus

CREATED = datetime(2026, 12, 1, tzinfo=UTC)
SEED_TEXT = """
- category: Jedzenie
  patterns: [biedronka, lidl]
- category: Paliwo
  field: counterparty
  match: regex
  priority: 5
  patterns: ['\\bbp\\b']
"""


@pytest.fixture
def session(engine: Engine) -> Iterator[Session]:
    with Session(engine) as db_session:
        yield db_session


def stored_rules(session: Session) -> list[tuple[str, str, RuleField, MatchType, int, str, str]]:
    rows = session.exec(
        select(Rule, Category.name)
        .join(Category, col(Rule.category_id) == col(Category.id))
        .order_by(col(Rule.id))
    ).all()
    return [
        (name, rule.pattern, rule.field, rule.match_type, rule.priority, rule.source, rule.status)
        for rule, name in rows
    ]


def test_seed_entries_are_flattened_with_defaults() -> None:
    result = parse_seed_rules(SEED_TEXT)

    assert result == [
        SeedRule("Jedzenie", RuleField.DESCRIPTION, MatchType.CONTAINS, "biedronka", 0),
        SeedRule("Jedzenie", RuleField.DESCRIPTION, MatchType.CONTAINS, "lidl", 0),
        SeedRule("Paliwo", RuleField.COUNTERPARTY, MatchType.REGEX, r"\bbp\b", 5),
    ]


def test_seed_entry_with_unknown_field_is_rejected() -> None:
    text = "- category: Jedzenie\n  field: amount\n  patterns: [lidl]\n"

    with pytest.raises(InvalidSeedRulesError, match=r"^Entry 1: unknown field 'amount'\.$"):
        parse_seed_rules(text)


def test_seed_entry_with_invalid_pattern_is_rejected() -> None:
    text = "- category: Jedzenie\n  patterns: [lidl]\n- category: Inne\n  patterns: ['  ']\n"

    with pytest.raises(InvalidSeedRulesError, match=r"^Entry 2: Pattern must not be empty\.$"):
        parse_seed_rules(text)


def test_seed_entry_with_invalid_regular_expression_is_rejected() -> None:
    text = "- category: Paliwo\n  match: regex\n  patterns: ['(']\n"

    with pytest.raises(
        InvalidSeedRulesError,
        match=r"^Entry 1: Invalid regular expression '\(': "
        r"missing \), unterminated subpattern at position 0\.$",
    ):
        parse_seed_rules(text)


def test_seed_rules_are_stored_as_active_manual_rules(session: Session) -> None:
    seeds = parse_seed_rules(SEED_TEXT)

    result = load_seed_rules(session, seeds, CREATED)

    assert (result, stored_rules(session)) == (
        3,
        [
            (
                "Jedzenie",
                "biedronka",
                RuleField.DESCRIPTION,
                MatchType.CONTAINS,
                0,
                "manual",
                "active",
            ),
            ("Jedzenie", "lidl", RuleField.DESCRIPTION, MatchType.CONTAINS, 0, "manual", "active"),
            ("Paliwo", r"\bbp\b", RuleField.COUNTERPARTY, MatchType.REGEX, 5, "manual", "active"),
        ],
    )


def test_loading_seed_rules_again_adds_nothing_and_keeps_rejected_rules(
    session: Session,
) -> None:
    seeds = parse_seed_rules(SEED_TEXT)
    load_seed_rules(session, seeds, CREATED)
    lidl = session.exec(select(Rule).where(Rule.pattern == "lidl")).one()
    lidl.status = RuleStatus.REJECTED
    session.add(lidl)
    session.flush()

    result = load_seed_rules(session, seeds, CREATED)

    assert (result, [row[1:] for row in stored_rules(session)]) == (
        0,
        [
            ("biedronka", RuleField.DESCRIPTION, MatchType.CONTAINS, 0, "manual", "active"),
            ("lidl", RuleField.DESCRIPTION, MatchType.CONTAINS, 0, "manual", "rejected"),
            (r"\bbp\b", RuleField.COUNTERPARTY, MatchType.REGEX, 5, "manual", "active"),
        ],
    )


def test_seed_rule_with_unknown_category_is_rejected_without_storing_rules(
    session: Session,
) -> None:
    seeds = [
        SeedRule("Jedzenie", RuleField.DESCRIPTION, MatchType.CONTAINS, "lidl"),
        SeedRule("Kosmetyki", RuleField.DESCRIPTION, MatchType.CONTAINS, "hebe"),
    ]

    with pytest.raises(UnknownCategoryError, match=r"^Unknown category 'Kosmetyki'\.$"):
        load_seed_rules(session, seeds, CREATED)

    assert stored_rules(session) == []


def test_shipped_seed_rules_load_once(session: Session) -> None:
    first = load_seed_rules(session, default_seed_rules(), CREATED)

    result = load_seed_rules(session, default_seed_rules(), CREATED)

    assert (first, result, len(stored_rules(session))) == (90, 0, 90)


@pytest.mark.parametrize(
    ("description", "category"),
    [
        ("ŻABKA Z1234 K.1 WARSZAWA", "Jedzenie"),
        ("Uber Eats Warszawa", "Restauracje"),
        ("UBER *TRIP HELP.UBER.COM", "Transport"),
        ("BP STACJA 1234 KRAKOW", "Paliwo"),
        ("ORLEN STACJA NR 112", "Paliwo"),
        ("NETFLIX.COM", "Subskrypcje"),
        ("AMAZON PRIME PL", "Subskrypcje"),
        ("AMAZON.PL MARKETPLACE", "Zakupy"),
        ("APTEKA DOZ 12", "Zdrowie"),
        ("MULTIKINO ZLOTE TARASY", "Rozrywka"),
        ("ZOOPLUS.PL", "Zwierzęta"),
    ],
)
def test_shipped_seed_rules_recognise_typical_merchants(
    session: Session, description: str, category: str
) -> None:
    load_seed_rules(session, default_seed_rules(), CREATED)
    rules = session.exec(select(Rule)).all()
    names = dict(session.exec(select(Category.id, Category.name)).all())

    result = best_rule(rules, description, None)

    assert result is not None
    assert names[result.category_id] == category


def test_loading_seed_rules_adds_only_new_rules_once(session: Session) -> None:
    lidl = SeedRule("Jedzenie", RuleField.DESCRIPTION, MatchType.CONTAINS, "lidl")
    biedronka = SeedRule("Jedzenie", RuleField.DESCRIPTION, MatchType.CONTAINS, "biedronka")
    load_seed_rules(session, [lidl], CREATED)

    result = load_seed_rules(session, [lidl, biedronka, biedronka], CREATED)

    assert (result, [row[1] for row in stored_rules(session)]) == (1, ["lidl", "biedronka"])
