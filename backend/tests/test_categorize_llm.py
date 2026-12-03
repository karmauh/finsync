import json
from collections.abc import Iterator
from datetime import UTC, date, datetime

import pytest
from sqlalchemy import Engine
from sqlmodel import Session, col, select

from finsync.categorize.llm import (
    InvalidLlmResponseError,
    LlmError,
    LlmOutcome,
    categorize_with_llm,
)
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
from tests.fakes import FakeLlmClient

CREATED = datetime(2026, 12, 1, tzinfo=UTC)
NOW = datetime(2026, 12, 3, 8, 0, tzinfo=UTC)
SYSTEM = (
    "You categorize Polish bank transactions. Choose exactly one category for each "
    "transaction from the given list. Reply with JSON only, in the form "
    '{"transactions": [{"id": <transaction id>, "category": "<category name>", '
    '"merchant": "<short merchant name>"}]}. The merchant is a short name copied from '
    "the counterparty, or from the description when the counterparty is null. "
    "Use null for the merchant when there is no clear one."
)
CATEGORIES = [
    "Jedzenie",
    "Restauracje",
    "Transport",
    "Paliwo",
    "Mieszkanie",
    "Rachunki",
    "Subskrypcje",
    "Zdrowie",
    "Zakupy",
    "Rozrywka",
    "Zwierzęta",
    "Przelewy własne",
    "Przychody",
    "Inne",
]
EMPTY_REPLY = '{"transactions": []}'

RuleRow = tuple[str, RuleField, MatchType, int, int, RuleSource, RuleStatus, datetime]


@pytest.fixture
def session(engine: Engine) -> Iterator[Session]:
    with Session(engine) as db_session:
        yield db_session


@pytest.fixture
def account(session: Session) -> int:
    row = Account(
        provider="fake",
        iban_hash="hash-1",
        external_uid="uid-1",
        name="Main",
        iban_masked="****1234",
        currency="PLN",
        created_at=CREATED,
    )
    session.add(row)
    session.flush()
    assert row.id is not None
    return row.id


def category_id(session: Session, name: str) -> int:
    category = session.exec(select(Category).where(Category.name == name)).one()
    assert category.id is not None
    return category.id


def add_tx(
    session: Session,
    account_id: int,
    description: str,
    counterparty: str | None = None,
    amount_minor: int = -1000,
    category: str | None = None,
    source: CategorySource | None = None,
) -> None:
    session.add(
        Transaction(
            account_id=account_id,
            dedup_hash=f"{description}-{counterparty}",
            booking_date=date(2026, 11, 20),
            amount_minor=amount_minor,
            currency="PLN",
            description=description,
            counterparty=counterparty,
            category_id=None if category is None else category_id(session, category),
            category_source=source,
            raw_json="{}",
            created_at=CREATED,
        )
    )
    session.flush()


def add_txs(session: Session, account_id: int, descriptions: tuple[str, ...]) -> None:
    for description in descriptions:
        add_tx(session, account_id, description)


def add_rule(
    session: Session, pattern: str, category: str, field: RuleField, status: RuleStatus
) -> None:
    session.add(
        Rule(
            pattern=pattern,
            field=field,
            match_type=MatchType.CONTAINS,
            category_id=category_id(session, category),
            priority=0,
            source=RuleSource.LEARNED,
            status=status,
            created_at=CREATED,
        )
    )
    session.flush()


def reply(*items: dict[str, object]) -> str:
    return json.dumps({"transactions": list(items)})


def answer(transaction_id: int, category: str, merchant: str | None) -> dict[str, object]:
    return {"id": transaction_id, "category": category, "merchant": merchant}


def sent_ids(client: FakeLlmClient) -> list[list[int]]:
    return [
        [item["id"] for item in json.loads(prompt)["transactions"]]
        for _system, prompt in client.requests
    ]


def categories(session: Session) -> list[tuple[str, int | None, CategorySource | None]]:
    rows = session.exec(select(Transaction).order_by(col(Transaction.id))).all()
    return [(row.description, row.category_id, row.category_source) for row in rows]


def rules(session: Session) -> list[RuleRow]:
    rows = session.exec(select(Rule).order_by(col(Rule.id))).all()
    return [
        (
            row.pattern,
            row.field,
            row.match_type,
            row.priority,
            row.category_id,
            row.source,
            row.status,
            row.created_at,
        )
        for row in rows
    ]


def test_only_uncategorized_transactions_are_sent_anonymized_with_categories(
    session: Session, account: int
) -> None:
    add_tx(session, account, "Przelew na PL61109010140000071219812874", "Jan Nowak", -150000)
    add_tx(session, account, "ŻABKA Z1234 WARSZAWA", None, -1599)
    add_tx(session, account, "Zwrot", "Rachunek 61109010140000071219812874", 2000)
    add_tx(session, account, "BIEDRONKA 1", category="Jedzenie", source=CategorySource.RULE_MANUAL)
    add_tx(session, account, "PGE", category="Rachunki", source=CategorySource.RULE_LEARNED)
    add_tx(session, account, "SKLEP", category="Inne", source=CategorySource.LLM)
    add_tx(session, account, "Wypłata", category="Przychody", source=CategorySource.MANUAL)
    client = FakeLlmClient([EMPTY_REPLY])

    categorize_with_llm(session, client, NOW)

    assert [(system, json.loads(prompt)) for system, prompt in client.requests] == [
        (
            SYSTEM,
            {
                "categories": CATEGORIES,
                "transactions": [
                    {
                        "id": 1,
                        "description": "Przelew na [IBAN]",
                        "counterparty": "Jan Nowak",
                        "amount": "-1500.00 PLN",
                    },
                    {
                        "id": 2,
                        "description": "ŻABKA Z1234 WARSZAWA",
                        "counterparty": None,
                        "amount": "-15.99 PLN",
                    },
                    {
                        "id": 3,
                        "description": "Zwrot",
                        "counterparty": "Rachunek [ACCOUNT]",
                        "amount": "20.00 PLN",
                    },
                ],
            },
        )
    ]


def test_prompt_keeps_polish_characters_unescaped(session: Session, account: int) -> None:
    add_tx(session, account, "ŻABKA", None, -1599)
    client = FakeLlmClient([EMPTY_REPLY])

    categorize_with_llm(session, client, NOW)

    assert client.requests == [
        (
            SYSTEM,
            '{"categories": ["Jedzenie", "Restauracje", "Transport", "Paliwo", "Mieszkanie", '
            '"Rachunki", "Subskrypcje", "Zdrowie", "Zakupy", "Rozrywka", "Zwierzęta", '
            '"Przelewy własne", "Przychody", "Inne"], "transactions": [{"id": 1, '
            '"description": "ŻABKA", "counterparty": null, "amount": "-15.99 PLN"}]}',
        )
    ]


@pytest.mark.parametrize(
    ("descriptions", "expected"),
    [
        ((), []),
        (("A",), [[1]]),
        (("A", "B"), [[1, 2]]),
        (("A", "B", "C"), [[1, 2], [3]]),
    ],
)
def test_transactions_are_sent_in_batches(
    session: Session, account: int, descriptions: tuple[str, ...], expected: list[list[int]]
) -> None:
    add_txs(session, account, descriptions)
    client = FakeLlmClient([EMPTY_REPLY, EMPTY_REPLY])

    result = categorize_with_llm(session, client, NOW, batch_size=2)

    assert (sent_ids(client), result) == (expected, LlmOutcome(categorized=0, proposed_rules=0))


def test_answer_sets_llm_category_and_proposes_counterparty_rule(
    session: Session, account: int
) -> None:
    add_tx(session, account, "Faktura 11/2026", "PGE Obrót S.A.")
    client = FakeLlmClient([reply(answer(1, "Rachunki", "PGE Obrót"))])

    result = categorize_with_llm(session, client, NOW)

    bills = category_id(session, "Rachunki")
    assert (result, categories(session), rules(session)) == (
        LlmOutcome(categorized=1, proposed_rules=1),
        [("Faktura 11/2026", bills, CategorySource.LLM)],
        [
            (
                "PGE Obrót",
                RuleField.COUNTERPARTY,
                MatchType.CONTAINS,
                0,
                bills,
                RuleSource.LEARNED,
                RuleStatus.PROPOSED,
                NOW,
            )
        ],
    )


def test_transaction_without_counterparty_gets_trimmed_description_rule(
    session: Session, account: int
) -> None:
    add_tx(session, account, "ŻABKA Z1234 WARSZAWA")
    client = FakeLlmClient([reply(answer(1, "Jedzenie", " Żabka "))])

    result = categorize_with_llm(session, client, NOW)

    food = category_id(session, "Jedzenie")
    assert (result, categories(session), rules(session)) == (
        LlmOutcome(categorized=1, proposed_rules=1),
        [("ŻABKA Z1234 WARSZAWA", food, CategorySource.LLM)],
        [
            (
                "Żabka",
                RuleField.DESCRIPTION,
                MatchType.CONTAINS,
                0,
                food,
                RuleSource.LEARNED,
                RuleStatus.PROPOSED,
                NOW,
            )
        ],
    )


@pytest.mark.parametrize(
    "item",
    [
        {"id": 1, "category": "Zakupy", "merchant": None},
        {"id": 1, "category": "Zakupy"},
        {"id": 1, "category": "Zakupy", "merchant": ""},
        {"id": 1, "category": "Zakupy", "merchant": "   "},
        {"id": 1, "category": "Zakupy", "merchant": "Lidl"},
        {"id": 1, "category": "Zakupy", "merchant": "ab"},
        {"id": 1, "category": "Zakupy", "merchant": " ab "},
    ],
)
def test_answer_without_usable_merchant_sets_category_without_rule(
    session: Session, account: int, item: dict[str, object]
) -> None:
    add_tx(session, account, "AB SKLEP 12")
    client = FakeLlmClient([reply(item)])

    result = categorize_with_llm(session, client, NOW)

    assert (result, categories(session), rules(session)) == (
        LlmOutcome(categorized=1, proposed_rules=0),
        [("AB SKLEP 12", category_id(session, "Zakupy"), CategorySource.LLM)],
        [],
    )


def test_merchant_of_minimum_length_gets_rule(session: Session, account: int) -> None:
    add_tx(session, account, "ABC SKLEP 12")
    client = FakeLlmClient([reply(answer(1, "Zakupy", "abc"))])

    result = categorize_with_llm(session, client, NOW)

    assert (result, [rule[0] for rule in rules(session)]) == (
        LlmOutcome(categorized=1, proposed_rules=1),
        ["abc"],
    )


@pytest.mark.parametrize("status", [RuleStatus.PROPOSED, RuleStatus.REJECTED])
def test_rule_with_same_field_and_pattern_is_not_proposed_again(
    session: Session, account: int, status: RuleStatus
) -> None:
    add_rule(session, "zabka", "Inne", RuleField.DESCRIPTION, status)
    add_tx(session, account, "ŻABKA Z1234 WARSZAWA")
    client = FakeLlmClient([reply(answer(1, "Jedzenie", "Żabka"))])

    result = categorize_with_llm(session, client, NOW)

    assert (result, [(rule[0], rule[6]) for rule in rules(session)]) == (
        LlmOutcome(categorized=1, proposed_rules=0),
        [("zabka", status)],
    )


def test_rule_with_same_pattern_on_other_field_does_not_block_proposal(
    session: Session, account: int
) -> None:
    add_rule(session, "zabka", "Inne", RuleField.COUNTERPARTY, RuleStatus.REJECTED)
    add_tx(session, account, "ŻABKA Z1234 WARSZAWA")
    client = FakeLlmClient([reply(answer(1, "Jedzenie", "Żabka"))])

    result = categorize_with_llm(session, client, NOW)

    assert (result, [(rule[0], rule[1]) for rule in rules(session)]) == (
        LlmOutcome(categorized=1, proposed_rules=1),
        [("zabka", RuleField.COUNTERPARTY), ("Żabka", RuleField.DESCRIPTION)],
    )


def test_same_merchant_in_several_answers_gives_one_rule(session: Session, account: int) -> None:
    add_tx(session, account, "ŻABKA Z1 WARSZAWA")
    add_tx(session, account, "ZABKA Z2 KRAKOW")
    client = FakeLlmClient(
        [reply(answer(1, "Jedzenie", "Żabka")), reply(answer(2, "Jedzenie", "zabka"))]
    )

    result = categorize_with_llm(session, client, NOW, batch_size=1)

    assert (result, [rule[0] for rule in rules(session)]) == (
        LlmOutcome(categorized=2, proposed_rules=1),
        ["Żabka"],
    )


def test_answer_with_unknown_category_or_foreign_transaction_is_ignored(
    session: Session, account: int
) -> None:
    add_tx(session, account, "SKLEP X")
    add_tx(session, account, "BIEDRONKA 1", category="Jedzenie", source=CategorySource.RULE_MANUAL)
    client = FakeLlmClient(
        [
            reply(
                answer(1, "Kosmetyki", "sklep x"),
                answer(2, "Inne", "biedronka"),
                answer(99, "Inne", "obcy"),
            )
        ]
    )

    result = categorize_with_llm(session, client, NOW)

    assert (result, categories(session), rules(session)) == (
        LlmOutcome(categorized=0, proposed_rules=0),
        [
            ("SKLEP X", None, None),
            ("BIEDRONKA 1", category_id(session, "Jedzenie"), CategorySource.RULE_MANUAL),
        ],
        [],
    )


@pytest.mark.parametrize(
    "template",
    [
        "```json\n{}\n```",
        "Here is the result:\n{}\nGood luck.",
    ],
)
def test_json_surrounded_by_other_text_is_accepted(
    session: Session, account: int, template: str
) -> None:
    add_tx(session, account, "SKLEP X")
    client = FakeLlmClient([template.format(reply(answer(1, "Zakupy", None)))])

    result = categorize_with_llm(session, client, NOW)

    assert (result, categories(session)) == (
        LlmOutcome(categorized=1, proposed_rules=0),
        [("SKLEP X", category_id(session, "Zakupy"), CategorySource.LLM)],
    )


@pytest.mark.parametrize("text", ["not json", '{"transactions": [}', ""])
def test_invalid_json_raises_and_changes_nothing(session: Session, account: int, text: str) -> None:
    add_tx(session, account, "SKLEP X")
    add_tx(session, account, "SKLEP Y")
    client = FakeLlmClient([reply(answer(1, "Zakupy", "sklep x")), text])

    with pytest.raises(InvalidLlmResponseError, match=r"^LLM response is not valid JSON\.$"):
        categorize_with_llm(session, client, NOW, batch_size=1)

    assert (categories(session), rules(session)) == (
        [("SKLEP X", None, None), ("SKLEP Y", None, None)],
        [],
    )


@pytest.mark.parametrize(
    "text",
    [
        "[]",
        "{}",
        '{"transactions": {}}',
        '{"transactions": [1]}',
        '{"transactions": [{"category": "Inne", "merchant": null}]}',
        '{"transactions": [{"id": "1", "category": "Inne", "merchant": null}]}',
        '{"transactions": [{"id": 1, "merchant": null}]}',
        '{"transactions": [{"id": 1, "category": 5, "merchant": null}]}',
        '{"transactions": [{"id": 1, "category": "Inne", "merchant": 7}]}',
    ],
)
def test_reply_with_unexpected_shape_raises_and_changes_nothing(
    session: Session, account: int, text: str
) -> None:
    add_tx(session, account, "SKLEP X")
    client = FakeLlmClient([text])

    with pytest.raises(InvalidLlmResponseError, match=r"^LLM response has an unexpected shape\.$"):
        categorize_with_llm(session, client, NOW)

    assert (categories(session), rules(session)) == ([("SKLEP X", None, None)], [])


def test_client_error_is_passed_on_and_changes_nothing(session: Session, account: int) -> None:
    add_tx(session, account, "SKLEP X")
    client = FakeLlmClient(error=LlmError("Anthropic API error: overloaded."))

    with pytest.raises(LlmError, match=r"^Anthropic API error: overloaded\.$"):
        categorize_with_llm(session, client, NOW)

    assert (categories(session), rules(session)) == ([("SKLEP X", None, None)], [])


def test_each_answer_is_applied_independently(session: Session, account: int) -> None:
    add_tx(session, account, "SKLEP X")
    add_tx(session, account, "SKLEP Y")
    add_tx(session, account, "ŻABKA Z1 WARSZAWA")
    add_tx(session, account, "ORLEN STACJA 12")
    client = FakeLlmClient(
        [
            reply(
                answer(1, "Kosmetyki", "sklep x"),
                answer(2, "Zakupy", None),
                answer(3, "Jedzenie", "Żabka"),
                answer(4, "Paliwo", "Orlen"),
            )
        ]
    )

    result = categorize_with_llm(session, client, NOW)

    assert (result, categories(session), [rule[0] for rule in rules(session)]) == (
        LlmOutcome(categorized=3, proposed_rules=2),
        [
            ("SKLEP X", None, None),
            ("SKLEP Y", category_id(session, "Zakupy"), CategorySource.LLM),
            ("ŻABKA Z1 WARSZAWA", category_id(session, "Jedzenie"), CategorySource.LLM),
            ("ORLEN STACJA 12", category_id(session, "Paliwo"), CategorySource.LLM),
        ],
        ["Żabka", "Orlen"],
    )


def test_json_followed_directly_by_text_is_accepted(session: Session, account: int) -> None:
    add_tx(session, account, "SKLEP X")
    client = FakeLlmClient([f"Result: {reply(answer(1, 'Zakupy', None))}."])

    result = categorize_with_llm(session, client, NOW)

    assert (result, categories(session)) == (
        LlmOutcome(categorized=1, proposed_rules=0),
        [("SKLEP X", category_id(session, "Zakupy"), CategorySource.LLM)],
    )
