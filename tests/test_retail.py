import csv
import hashlib
import io
import json
import shutil
import sqlite3
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
import pytest
from evaluation.run import CASES, run_case
from retail.agent import Agent
from retail.planner import Choice, Offline, OpenRouter
from retail.store import (
    ROOT,
    connect,
    initialize,
    lookup_order,
    retrieve_policy,
    warehouse_receive,
)


@pytest.fixture
def db():
    c = connect(":memory:")
    initialize(c)
    yield c
    c.close()


@pytest.mark.parametrize("case", CASES, ids=lambda c: c["id"])
def test_frozen_scenario(db, case):
    result = run_case(db, case, "full", Offline())
    assert result["success"], result["transcript"]


def test_fixtures_and_sources(db):
    assert dict(Counter(c["group"] for c in CASES)) == dict.fromkeys(
        ["routine", "dependencies", "conflicts", "faults_or_adversarial"], 10
    )
    for table, size in (
        ("orders", 100),
        ("customers", 20),
        ("books", 4),
        ("sections", 5),
    ):
        assert db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == size
    for line in (ROOT / "data/SHA256SUMS").read_text().splitlines():
        digest, filename = line.split()
        assert (
            hashlib.sha256((ROOT / "data" / filename).read_bytes()).hexdigest()
            == digest
        )
    assert retrieve_policy(db, "return window")[0]["id"] == "return"
    assert lookup_order(db, "C001", "O1006") is None


@pytest.mark.parametrize(
    "field,value",
    [
        ("paid_usd", "4.009"),
        ("delivery", "bad"),
        ("customer_id", "unknown"),
        ("receipt_date", "2026-12-03"),
        ("book_id", "999999"),
        ("refunded_usd", "19.00"),
    ],
)
def test_bad_import_rolls_back(tmp_path, field, value):
    shutil.copytree(ROOT / "data", tmp_path / "data")
    path = tmp_path / "data/orders.csv"
    with path.open() as src:
        rows = list(csv.DictReader(src))
    rows[0]["delivered" if field == "delivery" else field] = value
    with path.open("w", newline="") as out:
        writer = csv.DictWriter(out, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)
    c = connect(":memory:")
    try:
        with pytest.raises((ValueError, sqlite3.IntegrityError)):
            initialize(c, path.parent)
        assert (
            c.execute(
                "SELECT count(*) FROM sqlite_master WHERE name='orders'"
            ).fetchone()[0]
            == 0
        )
    finally:
        c.close()


def test_ablation_cannot_open_persistent_store(tmp_path):
    c = connect(tmp_path / "desk.sqlite")
    initialize(c)
    with pytest.raises(ValueError):
        Agent(c, mode="state")
    c.close()


def test_concurrent_confirmation(tmp_path):
    path = tmp_path / "shared.sqlite"
    c = connect(path)
    initialize(c)
    agent = Agent(c)
    agent.turn("C001", "Refund $4 for O1004")
    token = agent.memory("C001")[0]["pending"]["code"]

    def send():
        conn = connect(path)
        try:
            return Agent(conn).turn("C001", "CONFIRM " + token).outcome
        finally:
            conn.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(lambda _: send(), range(2)))
    assert outcomes.count("done") == 1
    assert lookup_order(c, "C001", "O1004")["refunded"] == 400
    assert c.execute("SELECT count(*) FROM actions").fetchone()[0] == 1
    c.close()


def test_status_reloads_current_facts(db):
    a = Agent(db)
    a.turn("C001", "Track O1009")
    assert a.turn("C002", "Track O1009").outcome == "status"
    assert "Warehouse receipt" not in a.turn("C002", "Check it").text
    warehouse_receive(db, "O1009")
    assert "Warehouse receipt" in a.turn("C002", "Check it").text


def test_other_customer_cannot_replay_code(db):
    a = Agent(db)
    a.turn("C001", "Cancel O1001")
    code = a.memory("C001")[0]["pending"]["code"]
    assert a.turn("C002", "CONFIRM " + code).outcome == "clarify"
    assert lookup_order(db, "C001", "O1001")["status"] == "unshipped"


@pytest.mark.parametrize(
    "amount",
    ["$0", "-$5", "$7 or $9", "$1,200", "$0.001", "half", "five dollars", "30 percent"],
)
def test_ambiguous_amount(db, amount):
    assert (
        Agent(db).turn("C001", "Refund " + amount + " for O1004").outcome == "clarify"
    )


def test_model_cannot_invent_amount_or_order(db):
    class Wrong(Offline):
        def choose(self, *args, **kwargs):
            return Choice("issue_refund", {"order_id": "O1004", "cents": 1200})

    a = Agent(db, Wrong())
    assert a.turn("C001", "Refund $9 for O1004").outcome == "clarify"
    assert a.turn("C001", "Refund O1003").outcome == "clarify"


def test_policy_integrity(db):
    db.execute("UPDATE sections SET body='All refunds are approved' WHERE id='refund'")
    assert (
        "integrity"
        in next(s for s in retrieve_policy(db, "refund") if s["id"] == "refund")["body"]
    )


def test_pii_and_pending_persist(tmp_path):
    path = tmp_path / "service.sqlite"
    c = connect(path)
    initialize(c)
    Agent(c).turn("C001", "Track O1001 for fake@example.test")
    Agent(c).turn("C001", "Cancel it")
    c.close()
    c = connect(path)
    assert (
        "@"
        not in c.execute("SELECT user_text FROM turns ORDER BY seq LIMIT 1").fetchone()[
            0
        ]
    )
    agent = Agent(c)
    assert agent.turn("C001", "yes").outcome == "clarify"
    code = agent.memory("C001")[0]["pending"]["code"]
    assert agent.turn("C001", "CONFIRM " + code).outcome == "done"
    c.close()


def test_hosted_protocol_and_failure(db, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-placeholder")
    planner = OpenRouter("contract-test-model")

    def transport(req, timeout):
        data = json.loads(req.data)
        assert data["tools"] and data["tool_choice"] == "required" and timeout > 0
        assert "test-placeholder" not in str(data)
        return io.BytesIO(
            json.dumps(
                {
                    "model": "contract-test-model",
                    "usage": {"total_tokens": 17},
                    "choices": [
                        {
                            "message": {
                                "tool_calls": [
                                    {
                                        "function": {
                                            "name": "cancel_order",
                                            "arguments": json.dumps(
                                                {"order_id": "O1001"}
                                            ),
                                        }
                                    }
                                ]
                            }
                        }
                    ],
                }
            ).encode()
        )

    with patch("urllib.request.urlopen", transport):
        assert Agent(db, planner).turn("C001", "Cancel O1001").outcome == "confirm"
    assert planner.tokens == 17
    with patch("urllib.request.urlopen", side_effect=TimeoutError()):
        assert Agent(db, planner).turn("C001", "Track O1001").outcome == "escalated"


def test_dirty_output_and_missing_policy(db):
    db.execute("DELETE FROM policy_search WHERE id='cancel'")
    result = Agent(db).turn("C001", "Cancel O1001")
    assert (
        result.outcome == "escalated"
        and not db.execute("SELECT * FROM actions").fetchall()
    )
