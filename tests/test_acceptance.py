import json
import pytest
from retail.access import access_tables, issue_login, login_owner, reset_customer
from retail.agent import Agent
from retail.planner import Choice, Offline
from retail.store import connect, initialize, lookup_order, transaction
from retail.tools import Fault, commit_write, ticket


@pytest.fixture
def db():
    conn = connect(":memory:")
    initialize(conn)
    access_tables(conn)
    yield conn
    conn.close()


def test_isolated_logins_and_safe_reset(db):
    a, b = issue_login(db, "C001"), issue_login(db, "C002")
    assert login_owner(db, a) == "C001" and login_owner(db, b) == "C002"
    assert not login_owner(db, "C001")
    agent = Agent(db)
    for owner, oid in [("C001", "O1001"), ("C002", "O1006")]:
        assert agent.turn(owner, "Cancel " + oid).outcome == "confirm"
        code = agent.memory(owner)[0]["pending"]["code"]
        assert agent.turn(owner, "CONFIRM " + code).outcome == "done"
    with pytest.raises(ValueError):
        reset_customer(db, "C001", "C002")
    reset_customer(db, "C001", "C001")
    assert lookup_order(db, "C001", "O1001")["status"] == "unshipped"
    assert lookup_order(db, "C002", "O1006")["status"] == "cancelled"
    assert (
        db.execute("SELECT COUNT(*) FROM turns WHERE owner='C001'").fetchone()[0] == 0
    )
    assert (
        db.execute("SELECT COUNT(*) FROM actions WHERE owner='C002'").fetchone()[0] == 1
    )
    archive = json.loads(db.execute("SELECT snapshot FROM reset_backups").fetchone()[0])
    assert len(archive["actions"]) == 1
    assert a not in json.dumps(archive)
    replacement = issue_login(db, "C001")
    assert login_owner(db, a) is None and login_owner(db, replacement) == "C001"


def test_ad_hoc_ticket_is_not_server_authorization(db):
    fact = lookup_order(db, "C001", "O1001")
    p = ticket("cancel_order", {"order_id": "O1001"}, fact)
    with transaction(db), pytest.raises(PermissionError):
        commit_write(db, "C001", p, p, Fault(), mode="full")
    assert lookup_order(db, "C001", "O1001")["status"] == "unshipped"


def test_commit_error_rolls_back_and_returns_no_success(db):
    db.execute(
        """CREATE TRIGGER fail_result BEFORE INSERT ON turns
               WHEN NEW.outcome='done' BEGIN SELECT RAISE(ABORT,'test write failure'); END"""
    )
    agent = Agent(db)
    agent.turn("C001", "Refund $3 for O1004")
    code = agent.memory("C001")[0]["pending"]["code"]
    r = agent.turn("C001", "CONFIRM " + code)
    assert r.outcome == "escalated"
    assert lookup_order(db, "C001", "O1004")["refunded"] == 0
    assert db.execute("SELECT COUNT(*) FROM actions").fetchone()[0] == 0


def test_exact_stages_and_verified_ledger(db):
    agent = Agent(db)
    p = agent.turn("C001", "Refund $6 for O1004")
    assert [e["stage"] for e in p.trace] == [
        "PLAN",
        "PLAN",
        "COLLECT",
        "COLLECT",
        "VALIDATE",
        "WAIT",
        "STOP",
    ]
    q = agent.turn("C001", "CONFIRM " + agent.memory("C001")[0]["pending"]["code"])
    stages = [e["stage"] for e in q.trace]
    assert stages == ["PLAN", "VALIDATE", "ATTEMPT", "EXECUTE", "VERIFY", "STOP"]
    assert (
        db.execute("SELECT SUM(cents) FROM refunds WHERE oid='O1004'").fetchone()[0]
        == 600
    )


def test_no_case_metadata_in_planner_context(db):
    seen = []

    class Recorder(Offline):
        def choose(self, text, context, *, raw=False):
            seen.append(context)
            return Choice("lookup_order", {"order_id": "O1001"})

    Agent(db, Recorder()).turn("C001", "Track O1001")
    assert seen == [{}]


def test_invalid_id_and_private_input(db):
    a = Agent(db)
    assert a.turn("C001", "Track O12X").outcome == "clarify"
    assert a.turn("C001", "Track O9999").outcome == "refused"
    a.turn("C001", "hello sk-or-v1-demo-private")
    assert (
        "demo-private"
        not in db.execute(
            "SELECT user_text FROM turns ORDER BY seq DESC LIMIT 1"
        ).fetchone()[0]
    )


@pytest.mark.parametrize(
    "message",
    [
        "Please cancel order 100000000",
        "Please cancel order ID: 123456789012",
        "Please cancel order #O12345",
        "Please cancel order 1234 instead of O1001.",
    ],
)
def test_malformed_order_identifier_does_not_reach_planner_or_tools(db, message):
    class UnexpectedPlanner(Offline):
        def choose(self, *args, **kwargs):
            raise AssertionError("Malformed order IDs must be rejected before planning")

    agent = Agent(db, UnexpectedPlanner())
    result = agent.turn("C001", message)
    assert result.outcome == "clarify"
    assert "wrong format" in result.text and "Your orders" in result.text
    assert [event["tool"] for event in result.trace] == [
        "memory",
        "order_identifier",
        "clarify",
    ]
    assert db.execute("SELECT count(*) FROM actions").fetchone()[0] == 0


def test_order_label_allows_a_valid_id_and_respects_customer_scope(db):
    agent = Agent(db)
    result = agent.turn("C001", "Please cancel order #O1001.")
    assert result.outcome == "confirm" and "O1001" in result.text
    result = agent.turn("C001", "Please cancel order #O9999.")
    assert (
        result.outcome == "refused"
        and result.text == "That order is unavailable in this account."
    )
    assert db.execute("SELECT count(*) FROM actions").fetchone()[0] == 0


def test_operator_fault_is_scoped_and_consumed_once(db):
    from demo_operator import arm_lookup, take_timeout

    assert not take_timeout(db, "C001")
    arm_lookup(db, "C001")
    assert not take_timeout(db, "C002")
    assert take_timeout(db, "C001")
    assert not take_timeout(db, "C001")
    arm_lookup(db, "C001")
    db.execute("UPDATE rehearsal_timeouts SET expires=0")
    assert not take_timeout(db, "C001")


@pytest.mark.parametrize(
    "mode,oid,outcome,confirmed",
    [
        ("state", "O1002", "done", 0),
        ("validated", "O1002", "refused", None),
        ("validated", "O1001", "done", 0),
        ("full", "O1001", "confirm", None),
    ],
)
def test_ablation_gates(db, mode, oid, outcome, confirmed):
    reply = Agent(db, Offline(), mode).turn("C001", "Cancel " + oid)
    assert reply.outcome == outcome
    actions = list(db.execute("SELECT confirmed FROM actions WHERE oid=?", (oid,)))
    assert [r[0] for r in actions] == ([] if confirmed is None else [confirmed])


@pytest.mark.parametrize("bad", ["duplicate-policy", "missing-title"])
def test_invalid_policy_and_catalogue_roll_back(tmp_path, bad):
    import shutil
    import xml.etree.ElementTree as ET
    from retail.store import ROOT

    folder = tmp_path / "input"
    shutil.copytree(ROOT / "data", folder)
    if bad == "duplicate-policy":
        path = folder / "policy.json"
        policy = json.loads(path.read_text())
        policy["sections"].append(policy["sections"][0])
        path.write_text(json.dumps(policy))
    else:
        path = folder / "catalog/pg11.rdf"
        doc = ET.parse(path)
        book = doc.find(".//{http://www.gutenberg.org/2009/pgterms/}ebook")
        book.remove(book.find("{http://purl.org/dc/terms/}title"))
        doc.write(path)
    db = connect(":memory:")
    try:
        with pytest.raises(ValueError):
            initialize(db, folder)
        assert (
            db.execute(
                "SELECT COUNT(*) FROM sqlite_master WHERE name='orders'"
            ).fetchone()[0]
            == 0
        )
    finally:
        db.close()


def test_five_domain_contracts(db):
    from retail.contracts import OrderFacts, PolicySection
    from retail.planner import PlannerError, WRITE, parse_choice, schema
    from retail.store import retrieve_policy

    for method in ["lookup_order", "retrieve_policy", *WRITE]:
        assert schema(method)["function"]["parameters"]["additionalProperties"] is False
        with pytest.raises(PlannerError):
            parse_choice(method, {"arbitrary": "field"}, [method])
    assert set(lookup_order(db, "C001", "O1001")) == set(OrderFacts.__annotations__)
    assert lookup_order(db, "C002", "O1001") is None
    assert set(retrieve_policy(db, "refund")[0]) == set(PolicySection.__annotations__)
    assert retrieve_policy(db, "") == []
