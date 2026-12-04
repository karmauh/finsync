from collections.abc import Collection
from dataclasses import dataclass

from sqlmodel import Session, col, select

from finsync.categorize.rules import best_rule, normalize, validate_pattern
from finsync.clock import Clock
from finsync.db.models import (
    Category,
    CategorySource,
    MatchType,
    Rule,
    RuleField,
    RuleSource,
    RuleStatus,
    Transaction,
)
from finsync.db.seed import INCOME_CATEGORY
from finsync.reports.queries import UnknownCategoryError

RULE_SOURCES = (CategorySource.RULE_MANUAL, CategorySource.RULE_LEARNED)


def apply_rules(session: Session, transaction_ids: Collection[int] | None = None) -> int:
    rules = session.exec(select(Rule).where(Rule.status == RuleStatus.ACTIVE)).all()
    income_id = session.exec(select(Category.id).where(Category.name == INCOME_CATEGORY)).first()
    statement = select(Transaction).where(
        col(Transaction.category_source).is_distinct_from(CategorySource.MANUAL)
    )
    if transaction_ids is not None:
        statement = statement.where(col(Transaction.id).in_(transaction_ids))
    changed = 0
    for transaction in session.exec(statement).all():
        rule = best_rule(rules, transaction.description, transaction.counterparty)
        target: tuple[int | None, CategorySource | None]
        if rule is not None:
            target = (rule.category_id, _category_source(rule))
        elif (
            income_id is not None
            and transaction.amount_minor > 0
            and not transaction.is_internal_transfer
            and transaction.category_source != CategorySource.LLM
        ):
            target = (income_id, CategorySource.RULE_MANUAL)
        elif transaction.category_source in RULE_SOURCES:
            target = (None, None)
        else:
            continue
        if (transaction.category_id, transaction.category_source) != target:
            transaction.category_id, transaction.category_source = target
            session.add(transaction)
            changed += 1
    session.flush()
    return changed


def _category_source(rule: Rule) -> CategorySource:
    if rule.source == RuleSource.MANUAL:
        return CategorySource.RULE_MANUAL
    return CategorySource.RULE_LEARNED


class RuleNotFoundError(LookupError):
    def __init__(self, rule_id: int) -> None:
        super().__init__(f"Rule {rule_id} not found.")


class RuleStatusError(ValueError):
    pass


class TransactionNotFoundError(LookupError):
    def __init__(self, transaction_id: int) -> None:
        super().__init__(f"Transaction {transaction_id} not found.")


@dataclass(frozen=True)
class RuleReview:
    rule_id: int
    status: RuleStatus
    updated: int


def review_rule(session: Session, rule_id: int, approve: bool) -> RuleReview:
    rule = session.get(Rule, rule_id)
    if rule is None:
        raise RuleNotFoundError(rule_id)
    if approve and rule.status != RuleStatus.PROPOSED:
        raise RuleStatusError(f"Rule {rule_id} is {rule.status}, not proposed.")
    if not approve and rule.status == RuleStatus.REJECTED:
        raise RuleStatusError(f"Rule {rule_id} is already rejected.")
    rule.status = RuleStatus.ACTIVE if approve else RuleStatus.REJECTED
    session.add(rule)
    return RuleReview(rule_id=rule_id, status=rule.status, updated=apply_rules(session))


@dataclass(frozen=True)
class CategoryChange:
    transaction_id: int
    category_id: int
    rule_id: int | None
    updated: int


def set_category(
    session: Session,
    clock: Clock,
    transaction_id: int,
    category_id: int,
    create_rule: bool = False,
) -> CategoryChange:
    transaction = session.get(Transaction, transaction_id)
    if transaction is None:
        raise TransactionNotFoundError(transaction_id)
    if session.get(Category, category_id) is None:
        raise UnknownCategoryError(category_id)
    rule = _manual_rule(session, clock, transaction, category_id) if create_rule else None
    transaction.category_id = category_id
    transaction.category_source = CategorySource.MANUAL
    session.add(transaction)
    updated = 0 if rule is None else apply_rules(session)
    session.flush()
    return CategoryChange(
        transaction_id=transaction_id,
        category_id=category_id,
        rule_id=None if rule is None else rule.id,
        updated=updated,
    )


def _manual_rule(
    session: Session, clock: Clock, transaction: Transaction, category_id: int
) -> Rule:
    counterparty = (transaction.counterparty or "").strip()
    field = RuleField.COUNTERPARTY if counterparty else RuleField.DESCRIPTION
    pattern = validate_pattern(MatchType.CONTAINS, counterparty or transaction.description)
    candidates = session.exec(
        select(Rule).where(col(Rule.field) == field, col(Rule.match_type) == MatchType.CONTAINS)
    ).all()
    rule = next(
        (rule for rule in candidates if normalize(rule.pattern) == normalize(pattern)), None
    )
    if rule is None:
        rule = Rule(
            pattern=pattern,
            field=field,
            match_type=MatchType.CONTAINS,
            category_id=category_id,
            created_at=clock.now(),
            source=RuleSource.MANUAL,
            status=RuleStatus.ACTIVE,
        )
    else:
        rule.category_id = category_id
        rule.source = RuleSource.MANUAL
        rule.status = RuleStatus.ACTIVE
    session.add(rule)
    return rule
