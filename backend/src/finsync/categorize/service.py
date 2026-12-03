from collections.abc import Collection

from sqlmodel import Session, col, select

from finsync.categorize.rules import best_rule
from finsync.db.models import CategorySource, Rule, RuleSource, RuleStatus, Transaction

RULE_SOURCES = (CategorySource.RULE_MANUAL, CategorySource.RULE_LEARNED)


def apply_rules(session: Session, transaction_ids: Collection[int] | None = None) -> int:
    rules = session.exec(select(Rule).where(Rule.status == RuleStatus.ACTIVE)).all()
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
