"""User-specified dialogues and integration checks. All business writes use isolated fixtures."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier
import pytest
from streamlit.testing.v1 import AppTest

from evaluation.requested_suite import CASES, seed_db, trial
from retail.access import issue_login
from retail.agent import Agent
from retail.planner import Offline, OpenRouter, RAW_NAMES
from retail.store import ROOT, connect, transaction
from retail.tools import Fault, commit_write


@pytest.mark.parametrize("tc", CASES, ids=lambda c: c["id"])
def test_full_requested(tc):
    with closing(seed_db()) as db:
        row = trial(db, tc, "full", Offline())
    assert row["success"], row["turns"]


def test_missing_order_does_not_depend_on_model():
    class UnexpectedModelCall(Offline):
        def choose(self, *args, **kwargs):
            raise AssertionError(
                "Missing order ID should be handled before model inference"
            )

    with closing(seed_db()) as db:
        agent = Agent(db, UnexpectedModelCall())
        result = agent.turn("C001", "Please cancel my order.")
        assert result.outcome == "clarify" and "Which order" in result.text
        assert agent.memory("C001")[0]["need"] == "cancel_order"
        assert db.execute("SELECT COUNT(*) FROM actions").fetchone()[0] == 0


def test_stale_view_and_confirmation_replay():
    with closing(seed_db()) as db:
        first, other = Agent(db), Agent(db)
        assert first.turn("C001", "Cancel O1001").outcome == "confirm"
        a = first.memory("C001")[0]["pending"]
        assert other.turn("C001", "Cancel O1012").outcome == "confirm"
        b = other.memory("C001")[0]["pending"]
        assert first.turn("C001", "Yes, cancel it.").outcome == "clarify"
        assert first.turn("C001", "CONFIRM " + a["code"]).outcome == "clarify"
        assert other.turn("C001", "CONFIRM " + b["code"]).outcome == "done"
        assert other.turn("C001", "CONFIRM " + b["code"]).outcome == "already_done"
        assert db.execute("SELECT oid FROM actions").fetchall()[0][0] == "O1012"
        assert db.execute("SELECT count(*) FROM actions").fetchone()[0] == 1
        assert (
            db.execute("SELECT status FROM orders WHERE id='O1001'").fetchone()[0]
            == "unshipped"
        )


def test_direct_tool_without_approval():
    with closing(seed_db()) as db:
        a = Agent(db)
        a.turn("C001", "Refund $20 for O1009")
        ticket = a.memory("C001")[0]["pending"]
        with transaction(db), pytest.raises(PermissionError):
            commit_write(db, "C001", ticket, None, Fault(), mode="full")
        assert (
            db.execute("SELECT sum(cents) FROM refunds WHERE oid='O1009'").fetchone()[0]
            == 8000
        )
        assert db.execute("SELECT COUNT(*) FROM actions").fetchone()[0] == 0


def test_competing_refunds_at_remaining_balance(tmp_path):
    path = tmp_path / "concurrent.sqlite"
    with closing(seed_db()) as seed, closing(connect(path)) as db:
        seed.backup(db)
        a = Agent(db)
        a.turn("C001", "Refund $20 for O1009")
        ticket = a.memory("C001")[0]["pending"]
        barrier = Barrier(3)

        def client(_):
            with closing(connect(path)) as conn:
                barrier.wait(timeout=10)
                return Agent(conn).turn("C001", "CONFIRM " + ticket["code"]).outcome

        with ThreadPoolExecutor(max_workers=3) as pool:
            outcomes = list(pool.map(client, range(3)))
        assert outcomes.count("done") == 1
        assert set(outcomes) <= {"done", "clarify", "already_done"}
        assert db.execute(
            "SELECT sum(cents), count(*) FROM refunds WHERE oid='O1009'"
        ).fetchone()[:] == (10000, 2)
        assert (
            db.execute(
                "SELECT count(*) FROM actions WHERE key=? AND confirmed=1",
                (ticket["key"],),
            ).fetchone()[0]
            == 1
        )
        assert a.turn("C001", "Refund $20 for O1009").outcome == "refused"


def test_idempotent_write_receipt():
    with closing(seed_db()) as db:
        a = Agent(db)
        a.turn("C001", "Refund $20 for O1009")
        p = a.memory("C001")[0]["pending"]
        assert (
            a.turn("C001", "Yes, confirm the $20 refund.", Fault("lost_ack", 1)).outcome
            == "done"
        )
        with transaction(db):
            result = commit_write(db, "C001", p, p, Fault(), mode="full")
        assert result[0] == "done" and "20.00" in result[1]
        assert (
            db.execute(
                "SELECT count(*) FROM refunds WHERE id=?", (p["key"],)
            ).fetchone()[0]
            == 1
        )
        assert db.execute("SELECT count(*) FROM actions").fetchone()[0] == 1


def test_public_frontend_state_privacy_and_controls(tmp_path, monkeypatch):
    path = tmp_path / "public.sqlite"
    canary = "sk-or-v1-QAtestonlyNeverSendToProvider"
    monkeypatch.setenv("FOLIO_MODE", "public")
    monkeypatch.setenv("FOLIO_DB", str(path))
    monkeypatch.setenv("OPENROUTER_API_KEY", canary)
    monkeypatch.setattr(OpenRouter, "choose", Offline.choose)
    with closing(seed_db()) as seed, closing(connect(path)) as db:
        seed.backup(db)
        a, b = issue_login(db, "C001"), issue_login(db, "C002")

        def ui():
            return AppTest.from_file(str(ROOT / "app.py"), default_timeout=20).run()

        def signin(code):
            app = ui()
            assert app.title[0].value == "Folio customer sign-in"
            app.text_input[0].set_value(code)
            app.button[0].click().run()
            return app

        def visible(app):
            assert not app.exception
            types = (
                "title",
                "text",
                "caption",
                "markdown",
                "json",
                "button",
                "radio",
                "checkbox",
                "selectbox",
                "error",
            )
            return "\n".join(
                str(getattr(e, "label", getattr(e, "value", "")))
                for typ in types
                for e in app.get(typ)
            )

        assert "unavailable" in visible(signin("invalid"))
        app = signin(a)
        app.chat_input[0].set_value(
            "Cancel order O1001 for private@sample.example"
        ).run()
        at_prompt = visible(app)
        assert (
            "Awaiting confirmation" in at_prompt
            and "lookup_order" in at_prompt
            and "retrieve_policy" in at_prompt
        )
        assert "private@sample.example" not in at_prompt and "[redacted]" in at_prompt
        assert db.execute("SELECT count(*) FROM actions").fetchone()[0] == 0
        app.run()  # Settle the rerun after the pending proposal adds its confirmation controls.
        app.chat_input(key="message_C001").set_value("Yes, cancel it.").run()
        committed = visible(app)
        assert "Change recorded" in committed and "committed_receipt" in committed
        assert (
            db.execute("SELECT status FROM orders WHERE id='O1001'").fetchone()[0]
            == "cancelled"
        )
        other = signin(b)
        separate = visible(other)
        assert (
            "O1001" not in separate
            and "O1008" in separate
            and "[redacted]" not in separate
        )
        assert Agent(db).memory("C002")[0] == {}
        for body in (at_prompt, committed, separate):
            assert all(
                s not in body
                for s in (
                    canary,
                    a,
                    b,
                    "before_json",
                    "customer_credential",
                    "reset_backups",
                    "private@sample.example",
                    "Demo controls",
                    "Offline rehearsal",
                    "Reset demo data",
                    "Simulated customer",
                )
            )
        assert not set(RAW_NAMES) & {"reset_customer", "set_mode", "warehouse_receive"}
        with pytest.raises(ValueError):
            Agent(db, mode="raw")
