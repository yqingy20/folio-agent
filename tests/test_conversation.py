from contextlib import closing

import pytest
from retail.agent import Agent
from retail.planner import Choice
from retail.store import connect, initialize


@pytest.fixture
def desk():
    with closing(connect(":memory:")) as db:
        initialize(db)
        yield Agent(db)


def test_order_reply_completes_prior_request_without_guessing(desk):
    assert desk.turn("C001", "Please cancel my order.").outcome == "clarify"
    bad = desk.turn("C001", "100000000")
    assert bad.outcome == "clarify" and "wrong format" in bad.text
    proposal = desk.turn("C001", "It's O1001.")
    assert proposal.outcome == "confirm" and "O1001" in proposal.text
    assert all(e["tool"] != "planner" for e in proposal.trace)
    assert desk.db.execute("SELECT count(*) FROM actions").fetchone()[0] == 0


@pytest.mark.parametrize("responses", [("$8.00",), ("$0.00", "$8.00")])
def test_partial_refund_retains_order_while_asking_for_amount(desk, responses):
    first = desk.turn("C001", "I want a partial refund for O1004.")
    assert first.outcome == "clarify" and "amount" in first.text
    for value in responses:
        next_reply = desk.turn("C001", value)
    assert next_reply.outcome == "confirm"
    assert desk.memory("C001")[0]["pending"]["args"] == {
        "order_id": "O1004",
        "cents": 800,
    }
    assert desk.db.execute("SELECT count(*) FROM actions").fetchone()[0] == 0


@pytest.mark.parametrize("answers", [("$8.00", "O1004"), ("O1004", "$8.00")])
def test_refund_can_collect_amount_and_order_in_either_sequence(desk, answers):
    first = desk.turn("C001", "I want a partial refund.")
    assert first.outcome == "clarify"
    assert desk.turn("C001", answers[0]).outcome == "clarify"
    assert desk.turn("C001", answers[1]).outcome == "confirm"
    assert desk.memory("C001")[0]["pending"]["args"] == {
        "order_id": "O1004",
        "cents": 800,
    }


def test_corrected_order_is_rechecked_and_original_approval_is_invalid(desk):
    assert desk.turn("C001", "Cancel order O1001.").outcome == "confirm"
    code = desk.memory("C001")[0]["pending"]["code"]
    corrected = desk.turn("C001", "Actually, I meant O1002.")
    assert corrected.outcome == "refused" and "shipped" in corrected.text
    assert desk.turn("C001", f"CONFIRM {code}").outcome == "clarify"
    assert desk.db.execute("SELECT count(*) FROM actions").fetchone()[0] == 0


def test_implicit_yes_and_help_preserve_pending_review(desk):
    assert desk.turn("C001", "Cancel order O1001.").outcome == "confirm"
    ticket = desk.memory("C001")[0]["pending"]
    assert desk.turn("C001", "Yes.").outcome == "clarify"
    intro = desk.turn("C001", "Hi, what can you do?")
    assert intro.outcome == "help" and "simulated refund" in intro.text
    assert desk.memory("C001")[0]["pending"] == ticket
    assert desk.db.execute("SELECT count(*) FROM actions").fetchone()[0] == 0
    assert desk.turn("C001", "Yes, confirm the cancellation.").outcome == "done"


def test_repeated_request_does_not_count_as_confirmation(desk):
    assert desk.turn("C001", "Cancel order O1001.").outcome == "confirm"
    assert desk.turn("C001", "Please cancel it.").outcome == "confirm"
    assert desk.db.execute("SELECT count(*) FROM actions").fetchone()[0] == 0


def test_sentence_from_unrelated_request_clears_incomplete_refund(desk):
    assert desk.turn("C001", "I want a partial refund for O1004.").outcome == "clarify"
    assert desk.turn("C001", "Track O1002").outcome == "status"
    assert desk.turn("C001", "$8.00").outcome == "clarify"
    assert "pending" not in desk.memory("C001")[0]


@pytest.mark.parametrize("answer", ["Prejudice", "It's Pride and Prejudice."])
def test_refund_follow_up_resolves_a_book_title_before_small_talk(desk, answer):
    assert desk.turn("C001", "Refund").outcome == "clarify"
    result = desk.turn("C001", answer)
    assert result.outcome == "refused"
    assert any(row.get("order") == "O1002" for row in result.trace)
    assert not any(row["tool"] == "planner" for row in result.trace)
    assert desk.db.execute("SELECT count(*) FROM actions").fetchone()[0] == 0


def test_title_shared_by_two_orders_keeps_the_refund_open(desk):
    assert desk.turn("C001", "I want a partial refund.").outcome == "clarify"
    assert desk.turn("C001", "$8.00").outcome == "clarify"
    result = desk.turn("C001", "Alice")
    assert result.outcome == "clarify"
    assert "O1001, O1005" in result.text
    assert "O1009" not in result.text
    assert desk.memory("C001")[0]["need_cents"] == 800
    result = desk.turn("C001", "The Adventures of Sherlock Holmes")
    assert result.outcome == "confirm"
    assert desk.memory("C001")[0]["pending"]["args"] == {
        "order_id": "O1004",
        "cents": 800,
    }
    assert desk.db.execute("SELECT count(*) FROM actions").fetchone()[0] == 0


@pytest.mark.parametrize(
    "prompt",
    [
        "Return Pride and Prejudice",
        "Could you start a return for my copy of “Pride and Prejudice”?",
    ],
)
def test_return_with_title_checks_recorded_delivery(desk, prompt):
    result = desk.turn("C001", prompt)
    assert result.outcome == "refused"
    assert "O1002" in result.text and "recorded delivery" in result.text
    assert any(e["tool"] == "match_order_title" for e in result.trace)
    assert desk.db.execute("SELECT count(*) FROM actions").fetchone()[0] == 0


def test_direct_title_match_can_ground_a_request_for_which_model_asked_to_clarify(
    desk, monkeypatch
):
    monkeypatch.setattr(
        desk.planner, "choose", lambda *args, **kwargs: Choice("clarify")
    )
    result = desk.turn("C001", "Return A Tale of Two Cities")
    assert result.outcome == "confirm" and "O1003" in result.text
    assert any(e["stage"] == "WAIT" for e in result.trace)
    assert desk.db.execute("SELECT count(*) FROM actions").fetchone()[0] == 0


def test_direct_title_with_multiple_matches_preserves_the_return_task(desk):
    result = desk.turn("C001", "Return Alice")
    assert result.outcome == "clarify"
    assert "O1001, O1005" in result.text and "O1009" not in result.text
    result = desk.turn("C001", "O1005")
    assert result.outcome == "refused" and "return window" in result.text


def test_unknown_inline_title_does_not_use_recent_order(desk):
    assert desk.turn("C001", "Track O1003").outcome == "status"
    result = desk.turn("C001", "Return This Unowned Book")
    assert result.outcome == "clarify" and "matching order" in result.text
    assert "pending" not in desk.memory("C001")[0]


def test_refund_with_title_keeps_explicit_amount(desk):
    result = desk.turn("C001", "Refund $8.00 for Sherlock Holmes")
    assert result.outcome == "confirm"
    assert desk.memory("C001")[0]["pending"]["args"] == {
        "order_id": "O1004",
        "cents": 800,
    }
    assert desk.db.execute("SELECT count(*) FROM actions").fetchone()[0] == 0


@pytest.mark.parametrize("policy_between_turns", [False, True])
@pytest.mark.parametrize(
    "prompt",
    [
        "cancel that order for me",
        "Please cancel it for me.",
        "Could you cancel that order for me, please?",
        "Cancel the same order for me please.",
        "Cancel that same order, thanks.",
    ],
)
def test_polite_order_reference_uses_saved_focus(desk, prompt, policy_between_turns):
    assert desk.turn("C001", "Track O1001").outcome == "status"
    if policy_between_turns:
        assert desk.turn("C001", "What is your cancellation policy?").outcome == "policy"
    result = desk.turn("C001", prompt)
    assert result.outcome == "confirm"
    assert desk.memory("C001")[0]["pending"]["args"] == {"order_id": "O1001"}
    assert not any(e["tool"] == "match_order_title" for e in result.trace)
    assert desk.db.execute("SELECT status FROM orders WHERE id='O1001'").fetchone()[0] == "unshipped"
    assert desk.db.execute("SELECT count(*) FROM actions").fetchone()[0] == 0


@pytest.mark.parametrize(
    "oid,prompt,outcome,args",
    [
        ("O1003", "Return that book for me, please.", "confirm", {"order_id": "O1003"}),
        ("O1004", "Refund $8.00 for that order for me.", "confirm", {"order_id": "O1004", "cents": 800}),
        ("O1002", "Track that order for me please.", "status", None),
        ("O1002", "Cancel that order for me.", "refused", None),
    ],
)
def test_polite_references_keep_task_amount_and_policy(desk, oid, prompt, outcome, args):
    assert desk.turn("C001", "Track " + oid).outcome == "status"
    result = desk.turn("C001", prompt)
    assert result.outcome == outcome
    assert not any(e["tool"] == "match_order_title" for e in result.trace)
    if args:
        assert desk.memory("C001")[0]["pending"]["args"] == args
    assert desk.db.execute("SELECT count(*) FROM actions").fetchone()[0] == 0


def test_polite_reference_without_focus_asks_for_an_order(desk):
    result = desk.turn("C001", "Cancel that order for me.")
    assert result.outcome == "clarify" and "Which order" in result.text
    assert not any(e["tool"] == "match_order_title" for e in result.trace)
    assert "pending" not in desk.memory("C001")[0]


def test_polite_reference_cannot_accept_a_different_model_order(desk, monkeypatch):
    assert desk.turn("C001", "Track O1001").outcome == "status"
    monkeypatch.setattr(desk.planner, "choose", lambda *a, **k: Choice("cancel_order", {"order_id": "O1006"}))
    result = desk.turn("C001", "Cancel that order for me.")
    assert result.outcome == "clarify"
    assert "pending" not in desk.memory("C001")[0]
    assert desk.db.execute("SELECT count(*) FROM actions").fetchone()[0] == 0


def test_explicit_title_that_looks_like_a_reference_still_matches_the_book(desk):
    desk.db.execute("UPDATE books SET title='That Order for Me' WHERE id=(SELECT book FROM orders WHERE id='O1003')")
    assert desk.turn("C001", "Track O1001").outcome == "status"
    result = desk.turn("C001", "Return my copy of That Order for Me")
    assert result.outcome == "confirm"
    assert desk.memory("C001")[0]["pending"]["args"] == {"order_id": "O1003"}
    assert any(e["tool"] == "match_order_title" for e in result.trace)
