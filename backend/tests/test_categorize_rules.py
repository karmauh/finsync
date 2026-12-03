from datetime import UTC, datetime

import pytest

from finsync.categorize.rules import (
    InvalidPatternError,
    best_rule,
    may_replace,
    normalize,
    rule_matches,
    validate_pattern,
)
from finsync.db.models import CategorySource, MatchType, Rule, RuleField, RuleSource, RuleStatus

CREATED = datetime(2026, 12, 1, tzinfo=UTC)


def make_rule(
    pattern: str,
    rule_id: int = 1,
    field: RuleField = RuleField.DESCRIPTION,
    match_type: MatchType = MatchType.CONTAINS,
    category_id: int = 1,
    priority: int = 0,
    source: RuleSource = RuleSource.MANUAL,
    status: RuleStatus = RuleStatus.ACTIVE,
) -> Rule:
    return Rule(
        id=rule_id,
        pattern=pattern,
        field=field,
        match_type=match_type,
        category_id=category_id,
        priority=priority,
        source=source,
        status=status,
        created_at=CREATED,
    )


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("ŻABKA", "zabka"),
        ("Łódź Kaliska", "lodz kaliska"),
        ("  Café   Nero ", "cafe nero"),
        ("ĄĆĘŁŃÓŚŹŻ ąćęłńóśźż", "acelnoszz acelnoszz"),
        ("", ""),
    ],
)
def test_normalize_folds_case_polish_characters_and_spaces(text: str, expected: str) -> None:
    result = normalize(text)

    assert result == expected


@pytest.mark.parametrize(
    ("pattern", "description"),
    [
        ("żabka", "ZABKA Z1234 K.1 WARSZAWA"),
        ("zabka", "Żabka Polska"),
        ("Łódź", "PKP LODZ FABRYCZNA"),
        ("costa coffee", "COSTA   COFFEE 12"),
    ],
)
def test_contains_rule_ignores_case_and_polish_characters(pattern: str, description: str) -> None:
    rule = make_rule(pattern)

    result = rule_matches(rule, description, None)

    assert result is True


def test_contains_rule_without_the_pattern_does_not_match() -> None:
    rule = make_rule("biedronka")

    result = rule_matches(rule, "LIDL SP. Z O.O.", None)

    assert result is False


@pytest.mark.parametrize(
    ("description", "counterparty", "expected"),
    [
        ("PGE OBROT", None, False),
        ("Faktura 11/2026", "PGE Obrót S.A.", True),
        ("PGE OBROT", "Tauron", False),
    ],
)
def test_counterparty_rule_checks_only_the_counterparty(
    description: str, counterparty: str | None, expected: bool
) -> None:
    rule = make_rule("pge", field=RuleField.COUNTERPARTY)

    result = rule_matches(rule, description, counterparty)

    assert result is expected


@pytest.mark.parametrize(
    ("description", "expected"),
    [
        ("BP STACJA 1234", True),
        ("stacja bp", True),
        ("BPH LEASING", False),
    ],
)
def test_regex_rule_searches_case_insensitively(description: str, expected: bool) -> None:
    rule = make_rule(r"\bbp\b", match_type=MatchType.REGEX)

    result = rule_matches(rule, description, None)

    assert result is expected


def test_regex_rule_with_polish_characters_matches_other_case() -> None:
    rule = make_rule("żabka", match_type=MatchType.REGEX)

    result = rule_matches(rule, "ŻABKA Z1234", None)

    assert result is True


def test_best_rule_prefers_higher_priority() -> None:
    uber = make_rule("uber", rule_id=1, category_id=3)
    eats = make_rule("uber eats", rule_id=2, category_id=2, priority=10)

    result = best_rule([uber, eats], "UBER EATS WARSZAWA", None)

    assert result == eats


def test_best_rule_with_equal_priority_prefers_the_newer_rule() -> None:
    older = make_rule("allegro", rule_id=1, category_id=9)
    newer = make_rule("allegro", rule_id=2, category_id=10)

    result = best_rule([older, newer], "ALLEGRO.PL", None)

    assert result == newer


def test_best_rule_prefers_manual_rule_over_learned_rule_with_higher_priority() -> None:
    manual = make_rule("orlen", rule_id=1, category_id=4)
    learned = make_rule("orlen", rule_id=2, category_id=9, priority=50, source=RuleSource.LEARNED)

    result = best_rule([learned, manual], "ORLEN STACJA 12", None)

    assert result == manual


@pytest.mark.parametrize("status", [RuleStatus.PROPOSED, RuleStatus.REJECTED])
def test_best_rule_ignores_rules_that_are_not_active(status: RuleStatus) -> None:
    rule = make_rule("netflix", status=status)

    result = best_rule([rule], "NETFLIX.COM", None)

    assert result is None


def test_best_rule_without_matching_rule_is_none() -> None:
    rule = make_rule("netflix")

    result = best_rule([rule], "SPOTIFY", None)

    assert result is None


def test_best_rule_of_no_rules_is_none() -> None:
    result = best_rule([], "SPOTIFY", None)

    assert result is None


@pytest.mark.parametrize("match_type", [MatchType.CONTAINS, MatchType.REGEX])
@pytest.mark.parametrize("pattern", ["", "   "])
def test_empty_pattern_is_rejected(match_type: MatchType, pattern: str) -> None:
    with pytest.raises(InvalidPatternError, match=r"^Pattern must not be empty\.$"):
        validate_pattern(match_type, pattern)


def test_invalid_regular_expression_is_rejected() -> None:
    with pytest.raises(
        InvalidPatternError,
        match=r"^Invalid regular expression '\(': "
        r"missing \), unterminated subpattern at position 0\.$",
    ):
        validate_pattern(MatchType.REGEX, "(")


@pytest.mark.parametrize(
    ("match_type", "pattern", "expected"),
    [
        (MatchType.CONTAINS, "(", "("),
        (MatchType.CONTAINS, "  zabka ", "zabka"),
        (MatchType.REGEX, r" uber\s*eats", r" uber\s*eats"),
    ],
)
def test_valid_pattern_is_returned_with_contains_pattern_trimmed(
    match_type: MatchType, pattern: str, expected: str
) -> None:
    result = validate_pattern(match_type, pattern)

    assert result == expected


@pytest.mark.parametrize(
    ("current", "candidate", "expected"),
    [
        (None, CategorySource.LLM, True),
        (CategorySource.LLM, CategorySource.LLM, True),
        (CategorySource.LLM, CategorySource.RULE_LEARNED, True),
        (CategorySource.RULE_LEARNED, CategorySource.LLM, False),
        (CategorySource.RULE_LEARNED, CategorySource.RULE_MANUAL, True),
        (CategorySource.RULE_MANUAL, CategorySource.RULE_LEARNED, False),
        (CategorySource.RULE_MANUAL, CategorySource.RULE_MANUAL, True),
        (CategorySource.RULE_MANUAL, CategorySource.MANUAL, True),
        (CategorySource.MANUAL, CategorySource.RULE_MANUAL, False),
        (CategorySource.MANUAL, CategorySource.LLM, False),
        (CategorySource.MANUAL, CategorySource.MANUAL, True),
    ],
)
def test_lower_category_source_never_replaces_higher_one(
    current: CategorySource | None, candidate: CategorySource, expected: bool
) -> None:
    result = may_replace(current, candidate)

    assert result is expected
