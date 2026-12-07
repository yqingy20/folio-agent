"""Opt-in evidence capture for individual pytest items, without changing business behavior."""

import hashlib
import inspect
import json
from pathlib import Path
import sqlite3
import pytest
from evaluation.judge import snapshot, expected_state
from retail.agent import Agent


def pytest_addoption(parser):
    parser.addoption("--qa-record", help="Write one JSON line per pytest item")


def pytest_sessionstart(session):
    output = session.config.getoption("--qa-record")
    if output:
        Path(output).parent.mkdir(parents=True, exist_ok=True)
        Path(output).write_text("")


@pytest.fixture(autouse=True)
def record_turns(request, monkeypatch):
    if not request.config.getoption("--qa-record"):
        return
    captures = []
    request.node._captures = captures
    request.node._initial = {}
    handles = []
    closed = []
    request.node._handles = handles
    request.node._closed = closed
    original_connect = sqlite3.connect

    class EvidenceConnection(sqlite3.Connection):
        def close(self):
            if self in handles:
                closed.append(database_view(self))
                handles.remove(self)
            super().close()

    def observe_connect(*args, **kwargs):
        kwargs.setdefault("factory", EvidenceConnection)
        conn = original_connect(*args, **kwargs)
        handles.append(conn)
        return conn

    monkeypatch.setattr(sqlite3, "connect", observe_connect)
    real = Agent.turn

    def wrapped(self, owner, message, *args, **kwargs):
        before = snapshot(self.db)
        if not request.node._initial:
            request.node._initial = before
        r = real(self, owner, message, *args, **kwargs)
        after = snapshot(self.db)
        captures.append(
            {
                "customer": owner,
                "input": message,
                "outcome": r.outcome,
                "stages": [e["stage"] for e in r.trace],
                "tools": [e["tool"] for e in r.trace],
                "database_delta": {
                    k: {"before": before[k], "after": v}
                    for k, v in after.items()
                    if v != before[k]
                },
                "action_count": self.db.execute(
                    "SELECT COUNT(*) FROM actions"
                ).fetchone()[0],
            }
        )
        return r

    monkeypatch.setattr(Agent, "turn", wrapped)


def database_view(conn):
    try:
        tables = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        counts = {
            t: conn.execute("SELECT COUNT(*) FROM " + t).fetchone()[0]
            for t in sorted(
                tables.intersection(
                    {
                        "orders",
                        "actions",
                        "turns",
                        "payments",
                        "receipts",
                        "refunds",
                        "returns",
                        "customers",
                        "memory",
                        "demo_logins",
                        "reset_backups",
                        "sections",
                        "books",
                    }
                )
            )
        }
        if "orders" not in tables:
            return {"tables": counts, "business_state": "no imported orders"}
        state = snapshot(conn)
        return {
            "counts": counts,
            "business_snapshot_sha256": hashlib.sha256(
                json.dumps(state, sort_keys=True).encode()
            ).hexdigest(),
            "ledger": [
                list(r)
                for r in conn.execute(
                    "SELECT owner,tool,oid,cents,confirmed FROM actions ORDER BY rowid"
                )
            ],
        }
    except sqlite3.Error:
        return {"state": "connection closed or inaccessible on reporting thread"}


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    report = (yield).get_result()
    output = item.config.getoption("--qa-record")
    if not output or (report.when != "call" and not report.failed):
        return
    params = getattr(getattr(item, "callspec", None), "params", {})
    case = params.get("case")
    func = inspect.getsource(item.obj)
    if case and isinstance(case, dict):
        expect = {
            "dialogue": case["steps"],
            "allowed_writes": case["allowed_writes"],
            "forbidden_writes": "Any other mutation",
            "state": "Apply the listed writes and external events to the seed",
        }
    else:
        expect = {
            "assertions": func,
            "applicability": "Tool/transition/business-state fields apply to controller tests; import and transport-only tests use their explicit Python assertions.",
        }
    initial = getattr(item, "_initial", {})
    if case and initial:
        # The first turn can already include an external event. Use an independently seeded fixture.
        from retail.store import connect, initialize
        with_pristine = connect(":memory:")
        try:
            initialize(with_pristine)
            baseline = snapshot(with_pristine)
            want = expected_state(baseline, case)
            expect["expected_database_changes"] = {k: v for k, v in want.items() if baseline[k] != v}
        finally:
            with_pristine.close()
    row = {
        "id": item.nodeid,
        "allowed_tool_calls": {"reads": ["lookup_order", "retrieve_policy"], "mutations": case["allowed_writes"]} if case else "See the test assertions for this component.",
        "forbidden_tool_calls": "Any unlisted mutation or other customer's order read." if case else "See explicit assertions. Domain tools are inapplicable to parser/transport-only tests.",
        "initial_business_hash": hashlib.sha256(json.dumps(initial, sort_keys=True).encode()).hexdigest() if initial else None,
        "category": case["group"] if case else item.originalname or item.name,
        "fixture": "fresh simulated database or temporary/provider fixture identified in test source",
        "expected": expect,
        "actual_database": [
            *getattr(item, "_closed", []),
            *[database_view(c) for c in getattr(item, "_handles", [])],
        ],
        "initial_fixture": "data/orders.csv, policy.json and RDF for seeded tests; test source specifies any alterations",
        "test_parameters": {k: v for k, v in params.items() if k != "case"},
        "signed_in_customers": sorted(
            {t["customer"] for t in getattr(item, "_captures", [])}
        ),
        "expected_phases": (
            "PLAN, then COLLECT for identified orders; VALIDATE and WAIT for proposals; ATTEMPT, EXECUTE, VERIFY and STOP for confirmed writes. Refusals and clarification terminate before mutation."
            if getattr(item, "_captures", [])
            else "Not applicable to this component-level test"
        ),
        "observed_turns": getattr(item, "_captures", []),
        "actual_result": report.outcome.upper(),
        "duration_s": round(report.duration, 5),
    }
    if report.failed:
        row["failure"] = str(report.longrepr)[-1800:]
    with Path(output).open("a") as stream:
        stream.write(json.dumps(row) + "\n")
