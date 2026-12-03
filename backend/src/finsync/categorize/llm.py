import json
import shutil
import subprocess
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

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
CLAUDE_TIMEOUT_SECONDS = 600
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


class ClaudeCodeLlmClient:
    def __init__(self, executable: str, model: str) -> None:
        self._executable = executable
        self._model = model

    def complete(self, system: str, prompt: str) -> str:
        command = [
            self._executable,
            "-p",
            "--output-format",
            "json",
            "--model",
            self._model,
            "--system-prompt",
            system,
            "--tools",
            "",
            "--no-session-persistence",
            "--strict-mcp-config",
        ]
        try:
            with tempfile.TemporaryDirectory() as workdir:
                completed = subprocess.run(
                    command,
                    input=prompt,
                    capture_output=True,
                    text=True,
                    cwd=workdir,
                    check=False,
                    timeout=CLAUDE_TIMEOUT_SECONDS,
                )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise LlmError(f"Claude Code could not be run: {error}") from error
        if completed.returncode != 0:
            raise LlmError(f"Claude Code exited with code {completed.returncode}.")
        try:
            output = json.loads(completed.stdout)
        except json.JSONDecodeError as error:
            raise LlmError("Claude Code returned output that is not JSON.") from error
        if not isinstance(output, dict):
            raise LlmError("Claude Code returned output that is not a JSON object.")
        result = output.get("result")
        if output.get("is_error") or not isinstance(result, str):
            raise LlmError(f"Claude Code reported an error: {result}")
        return result


def claude_code_client(model: str) -> LlmClient | None:
    executable = shutil.which("claude")
    if executable is None:
        return None
    return ClaudeCodeLlmClient(executable, model)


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
