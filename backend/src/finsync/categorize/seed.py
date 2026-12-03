from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from importlib import resources
from typing import Any

import yaml
from sqlmodel import Session, select

from finsync.categorize.rules import InvalidPatternError, validate_pattern
from finsync.db.models import Category, MatchType, Rule, RuleField, RuleSource, RuleStatus

SEED_RULES_FILE = "seed_rules.yaml"


@dataclass(frozen=True)
class SeedRule:
    category: str
    field: RuleField
    match_type: MatchType
    pattern: str
    priority: int = 0


class InvalidSeedRulesError(ValueError):
    pass


class UnknownCategoryError(ValueError):
    def __init__(self, name: str) -> None:
        super().__init__(f"Unknown category '{name}'.")


def parse_seed_rules(text: str) -> list[SeedRule]:
    entries: list[Mapping[str, Any]] = yaml.safe_load(text)
    seeds: list[SeedRule] = []
    for number, entry in enumerate(entries, start=1):
        seeds.extend(_entry_rules(number, entry))
    return seeds


def default_seed_rules() -> list[SeedRule]:
    source = resources.files(__package__).joinpath(SEED_RULES_FILE)
    return parse_seed_rules(source.read_text(encoding="utf-8"))


def load_seed_rules(session: Session, seeds: Sequence[SeedRule], created_at: datetime) -> int:
    categories = dict(session.exec(select(Category.name, Category.id)).all())
    existing = set(session.exec(select(Rule.field, Rule.match_type, Rule.pattern)).all())
    added: list[Rule] = []
    for seed in seeds:
        category_id = categories.get(seed.category)
        if category_id is None:
            raise UnknownCategoryError(seed.category)
        key = (seed.field, seed.match_type, seed.pattern)
        if key in existing:
            continue
        existing.add(key)
        added.append(
            Rule(
                pattern=seed.pattern,
                field=seed.field,
                match_type=seed.match_type,
                category_id=category_id,
                priority=seed.priority,
                source=RuleSource.MANUAL,
                status=RuleStatus.ACTIVE,
                created_at=created_at,
            )
        )
    session.add_all(added)
    session.flush()
    return len(added)


def _entry_rules(number: int, entry: Mapping[str, Any]) -> list[SeedRule]:
    field_name = entry.get("field", RuleField.DESCRIPTION)
    if field_name not in set(RuleField):
        raise InvalidSeedRulesError(f"Entry {number}: unknown field '{field_name}'.")
    match_type = MatchType(entry.get("match", MatchType.CONTAINS))
    try:
        patterns = [validate_pattern(match_type, pattern) for pattern in entry["patterns"]]
    except InvalidPatternError as error:
        raise InvalidSeedRulesError(f"Entry {number}: {error}") from error
    return [
        SeedRule(
            category=entry["category"],
            field=RuleField(field_name),
            match_type=match_type,
            pattern=pattern,
            priority=entry.get("priority", 0),
        )
        for pattern in patterns
    ]
