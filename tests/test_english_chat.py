import json
from contextlib import closing

import pytest
from retail.agent import SCOPE_REDIRECT, Agent
from retail.planner import OUT_OF_SCOPE, Choice, Offline
from retail.store import connect, initialize


class ScopePlanner(Offline):
    supports_scope_filter = True

    def __init__(self):
        super().__init__()
        self.inputs = []

    def choose(self, text, context, *, raw=False):
        self.inputs.append((text, context))
        if "Track O1002" in text:
            return Choice("lookup_order", {"order_id": "O1002"})
        return Choice(OUT_OF_SCOPE)


@pytest.fixture
def desk():
    with closing(connect(":memory:")) as db:
        initialize(db)
        yield Agent(db, ScopePlanner())


def test_greetings_direct_the_customer_to_order_support(desk):
    assert "Folio order" in desk.turn("C001", "Hi!").text
    assert "Folio orders" in desk.turn("C001", "How are you?").text
    assert desk.turn("C001", "Thank you!").text == "You're welcome!"
    assert not desk.planner.inputs


@pytest.mark.parametrize("topic", ["calculus", "Astronomy?"])
def test_standalone_unrelated_topics_use_the_fixed_redirect(desk, topic):
    reply = desk.turn("C001", topic)
    assert reply.outcome == OUT_OF_SCOPE and reply.text == SCOPE_REDIRECT
    assert not desk.planner.inputs


@pytest.mark.parametrize(
    "topic", ["Do you know Taylor Swift?", "What is a derivative?"]
)
def test_model_flags_unrelated_questions_without_answering_them(desk, topic):
    reply = desk.turn("C001", topic)
    assert reply.outcome == OUT_OF_SCOPE and reply.text == SCOPE_REDIRECT
    assert desk.planner.inputs == [(topic, {})]
    assert any(e.get("selection") == OUT_OF_SCOPE for e in reply.trace)
    assert {e["tool"] for e in reply.trace} == {"memory", "planner", OUT_OF_SCOPE}


def test_mixed_request_executes_only_the_supported_lookup(desk):
    reply = desk.turn("C001", "Who is Taylor Swift? Track O1002, please.")
    assert reply.outcome == "status" and "O1002 is shipped" in reply.text
    assert "Taylor Swift" not in reply.text


def test_old_small_talk_is_not_given_to_the_scope_planner(desk):
    desk.db.execute(
        "UPDATE memory SET state=? WHERE owner=?",
        (
            json.dumps(
                {"small_talk": [{"user": "calculus", "assistant": "A subject"}]}
            ),
            "C001",
        ),
    )
    reply = desk.turn("C001", "What is a derivative?")
    assert reply.outcome == OUT_OF_SCOPE
    assert desk.planner.inputs[-1][1] == {}


def test_off_topic_questions_preserve_an_unresolved_refund(desk):
    assert desk.turn("C001", "Refund").outcome == "clarify"
    assert desk.turn("C001", "calculus").outcome == OUT_OF_SCOPE
    assert desk.turn("C001", "What is a derivative?").outcome == OUT_OF_SCOPE
    assert "need" not in desk.planner.inputs[-1][1]
    assert desk.memory("C001")[0]["need"] == "issue_refund"
    result = desk.turn("C001", "Prejudice")
    assert result.outcome == "refused" and "receipt" in result.text
    assert not any(e["tool"] == "planner" for e in result.trace)


def test_off_topic_question_preserves_a_refund_waiting_for_amount(desk):
    first = desk.turn("C001", "I'd like a partial refund for O1004.")
    assert first.outcome == "clarify"
    assert desk.turn("C001", "What is a derivative?").outcome == OUT_OF_SCOPE
    assert desk.turn("C001", "$8.00").outcome == "confirm"
    assert desk.memory("C001")[0]["pending"]["args"] == {
        "order_id": "O1004",
        "cents": 800,
    }
    assert desk.db.execute("SELECT count(*) FROM actions").fetchone()[0] == 0


def test_explicit_unmatched_title_keeps_order_clarification_open(desk):
    assert desk.turn("C001", "Refund").outcome == "clarify"
    result = desk.turn("C001", "The book is Calculus.")
    assert (
        result.outcome == "clarify" and "matching order in your account" in result.text
    )
    assert not desk.planner.inputs
    assert desk.memory("C001")[0]["need"] == "issue_refund"
    assert desk.turn("C001", "Prejudice").outcome == "refused"


def test_off_topic_question_neither_approves_nor_discards_the_proposal(desk):
    planner, desk.planner = desk.planner, Offline()
    assert desk.turn("C001", "Cancel order O1001.").outcome == "confirm"
    ticket = desk.memory("C001")[0]["pending"]
    desk.planner = planner
    assert desk.turn("C001", "Do you know Taylor Swift?").outcome == OUT_OF_SCOPE
    assert desk.memory("C001")[0]["pending"] == ticket
    assert desk.db.execute("SELECT count(*) FROM actions").fetchone()[0] == 0
    assert desk.turn("C001", "Yes, confirm the cancellation.").outcome == "done"
