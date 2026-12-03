import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

import anthropic
from sqlmodel import Session, col, select

from finsync.categorize.rules import (
    InvalidPatternError,
    normalize,
    rule_matches,
    validate_pattern,
)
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
from finsync.reports.anonymize import anonymize
from finsync.reports.formatting import format_minor

BATCH_SIZE = 50
MIN_PATTERN_LENGTH = 3
MAX_TOKENS = 16000
SYSTEM_PROMPT = (
    "You categorize Polish bank transactions. Choose exactly one category for each "
    "transaction from the given list. Reply with JSON only, in the form "
    '{"transactions": [{"id": <transaction id>, "category": "<category name>", '
    '"merchant": "<short merchant name>"}]}. The merchant is a short name copied from '
    "the counterparty, or from the description when the counterparty is null. "
    "Use null for the merchant when there is no clear one."
)
NOT_JSON = "LLM response is not valid JSON."
UNEXPECTED_SHAPE = "LLM response has an unexpected shape."


class LlmError(Exception):
    pass


class InvalidLlmResponseError(LlmError):
    pass


class LlmClient(Protocol):
    def complete(self, system: str, prompt: str) -> str: ...


class AnthropicLlmClient:
    def __init__(self, api_key: str, model: str) -> None:
        self._client = anthropic.Anthropic(api_key=api_key)
        self._model = model

    def complete(self, system: str, prompt: str) -> str:
        try:
            response = self._client.messages.create(
                model=self._model,
                max_tokens=MAX_TOKENS,
                system=system,
                output_config={"effort": "low"},
                messages=[{"role": "user", "content": prompt}],
            )
        except anthropic.APIError as error:
            raise LlmError(f"Anthropic API error: {error}") from error
        if response.stop_reason != "end_turn":
            raise LlmError(f"Anthropic API stopped early: {response.stop_reason}.")
        return "".join(block.text for block in response.content if block.type == "text")


@dataclass(frozen=True)
class LlmOutcome:
    categorized: int
    proposed_rules: int


@dataclass(frozen=True)
class _Answer:
    transaction_id: int
    category: str
    merchant: str | None


def categorize_with_llm(
    session: Session, client: LlmClient, created_at: datetime, batch_size: int = BATCH_SIZE
) -> LlmOutcome:
    pending = session.exec(
        select(Transaction)
        .where(col(Transaction.category_source).is_(None))
        .order_by(col(Transaction.id))
    ).all()
    categories = session.exec(select(Category).order_by(col(Category.id))).all()
    names = [category.name for category in categories]
    answers: dict[int | None, _Answer] = {}
    for start in range(0, len(pending), batch_size):
        batch = pending[start : start + batch_size]
        in_batch = {transaction.id for transaction in batch}
        reply = client.complete(SYSTEM_PROMPT, _prompt(names, batch))
        answers.update(
            (answer.transaction_id, answer)
            for answer in _parse(reply)
            if answer.transaction_id in in_batch
        )
    category_ids = {category.name: category.id for category in categories}
    known = {
        (rule.field, normalize(rule.pattern))
        for rule in session.exec(select(Rule).where(Rule.match_type == MatchType.CONTAINS))
    }
    categorized = 0
    proposed = 0
    for transaction in pending:
        answer = answers.get(transaction.id)
        category_id = None if answer is None else category_ids.get(answer.category)
        if answer is None or category_id is None:
            continue
        transaction.category_id = category_id
        transaction.category_source = CategorySource.LLM
        session.add(transaction)
        categorized += 1
        rule = _proposed_rule(transaction, category_id, answer.merchant, created_at)
        if rule is None or (rule.field, normalize(rule.pattern)) in known:
            continue
        known.add((rule.field, normalize(rule.pattern)))
        session.add(rule)
        proposed += 1
    session.flush()
    return LlmOutcome(categorized=categorized, proposed_rules=proposed)


def _prompt(names: Sequence[str], batch: Sequence[Transaction]) -> str:
    payload = {
        "categories": list(names),
        "transactions": [
            {
                "id": transaction.id,
                "description": anonymize(transaction.description),
                "counterparty": None
                if transaction.counterparty is None
                else anonymize(transaction.counterparty),
                "amount": f"{format_minor(transaction.amount_minor)} {transaction.currency}",
            }
            for transaction in batch
        ],
    }
    return json.dumps(payload, ensure_ascii=False)


def _parse(reply: str) -> list[_Answer]:
    start = reply.find("{")
    body = reply[start : reply.rfind("}") + 1] if start != -1 else reply
    try:
        data = json.loads(body)
    except json.JSONDecodeError as error:
        raise InvalidLlmResponseError(NOT_JSON) from error
    items = data.get("transactions") if isinstance(data, dict) else None
    if not isinstance(items, list):
        raise InvalidLlmResponseError(UNEXPECTED_SHAPE)
    return [_answer(item) for item in items]


def _answer(item: object) -> _Answer:
    if not isinstance(item, dict):
        raise InvalidLlmResponseError(UNEXPECTED_SHAPE)
    transaction_id = item.get("id")
    category = item.get("category")
    merchant = item.get("merchant")
    if (
        type(transaction_id) is not int
        or not isinstance(category, str)
        or not (merchant is None or isinstance(merchant, str))
    ):
        raise InvalidLlmResponseError(UNEXPECTED_SHAPE)
    return _Answer(transaction_id, category, merchant)


def _proposed_rule(
    transaction: Transaction, category_id: int, merchant: str | None, created_at: datetime
) -> Rule | None:
    if merchant is None:
        return None
    try:
        pattern = validate_pattern(MatchType.CONTAINS, merchant)
    except InvalidPatternError:
        return None
    if len(pattern) < MIN_PATTERN_LENGTH:
        return None
    rule = Rule(
        pattern=pattern,
        field=RuleField.DESCRIPTION if transaction.counterparty is None else RuleField.COUNTERPARTY,
        match_type=MatchType.CONTAINS,
        category_id=category_id,
        source=RuleSource.LEARNED,
        status=RuleStatus.PROPOSED,
        created_at=created_at,
    )
    if not rule_matches(rule, transaction.description, transaction.counterparty):
        return None
    return rule
