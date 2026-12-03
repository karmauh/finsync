import re
import unicodedata
from collections.abc import Iterable

from finsync.db.models import CategorySource, MatchType, Rule, RuleField, RuleSource, RuleStatus

SOURCE_RANK: dict[CategorySource | None, int] = {
    None: 0,
    CategorySource.LLM: 1,
    CategorySource.RULE_LEARNED: 2,
    CategorySource.RULE_MANUAL: 3,
    CategorySource.MANUAL: 4,
}
_UNDECOMPOSED = str.maketrans({"ł": "l"})


class InvalidPatternError(ValueError):
    pass


def normalize(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text.casefold().translate(_UNDECOMPOSED))
    letters = "".join(char for char in decomposed if not unicodedata.combining(char))
    return " ".join(letters.split())


def validate_pattern(match_type: MatchType, pattern: str) -> str:
    if not pattern.strip():
        raise InvalidPatternError("Pattern must not be empty.")
    if match_type != MatchType.REGEX:
        return pattern.strip()
    try:
        re.compile(pattern)
    except re.error as error:
        raise InvalidPatternError(f"Invalid regular expression {pattern!r}: {error}.") from error
    return pattern


def rule_matches(rule: Rule, description: str, counterparty: str | None) -> bool:
    text = description if rule.field == RuleField.DESCRIPTION else counterparty
    if text is None:
        return False
    if rule.match_type == MatchType.REGEX:
        return re.search(rule.pattern, text, re.IGNORECASE) is not None
    return normalize(rule.pattern) in normalize(text)


def best_rule(rules: Iterable[Rule], description: str, counterparty: str | None) -> Rule | None:
    matching = [
        rule
        for rule in rules
        if rule.status == RuleStatus.ACTIVE and rule_matches(rule, description, counterparty)
    ]
    return min(matching, key=_precedence, default=None)


def may_replace(current: CategorySource | None, candidate: CategorySource) -> bool:
    return SOURCE_RANK[candidate] >= SOURCE_RANK[current]


def _precedence(rule: Rule) -> tuple[bool, int, int]:
    return (rule.source != RuleSource.MANUAL, -rule.priority, -(rule.id or 0))
