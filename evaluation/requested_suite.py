"""Run the supplied acceptance dialogues verbatim against disposable databases."""

import argparse
import sqlite3
from contextlib import ExitStack, closing
import csv
import hashlib
import json
from pathlib import Path
import tempfile
import time
import uuid
from retail.access import access_tables, issue_login, login_owner
from retail.agent import Agent, Reply
from retail.planner import Offline
from retail.store import AS_OF, ROOT, connect, initialize
from retail.tools import Fault
from .requested_oracle import records, binding, shown, turn_checks, finish
from .run import MODES, PacedOpenRouter, apply_event

FIXTURE = Path(__file__).parent / "requested"
CASES = json.loads((FIXTURE / "cases.json").read_text())
MODEL = "liquid/lfm-3-1.7b:free"


class MeasuredRouter(PacedOpenRouter):
    """Only an unresolved transport error interrupts a turn; a successful retry counts."""

    def choose(self, *args, **kwargs):
        self.transport_error = None
        self.failure_kind = None
        return super().choose(*args, **kwargs)


class NeedsProvider(Exception):
    """Stop a no-network probe the moment inference becomes necessary."""


class NoInference:
    model = MODEL
    tokens = calls = 0
    served_models = ()

    def choose(self, *args, **kwargs):
        raise NeedsProvider()


def seed_db():
    db = connect(":memory:")
    initialize(db, orders_csv=FIXTURE / "orders.csv")
    access_tables(db)
    return db


def session_connection(path):
    if path.startswith("file:"):
        db = sqlite3.connect(path, uri=True, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        return db
    return connect(path)


def trial(seed, case, mode, planner):
    start = time.monotonic()
    with ExitStack() as stack:
        new_session = any(s.get("new_session") for s in case["steps"])
        path = ":memory:"
        if new_session:
            if mode == "full":
                path = str(
                    Path(stack.enter_context(tempfile.TemporaryDirectory()))
                    / "session.sqlite"
                )
            else:
                path = f"file:{uuid.uuid4().hex}?mode=memory&cache=shared"
                stack.enter_context(
                    closing(session_connection(path))
                )  # Keep this disposable database alive across connections.
        db = stack.enter_context(closing(session_connection(path)))
        seed.backup(db)
        owner = case["owner"]
        credential = issue_login(db, owner)
        assert login_owner(db, credential) == owner
        agent = Agent(db, planner, mode)
        initial = records(db)
        turns = []
        offered = False
        for step in case["steps"]:
            if step.get("new_session"):
                db.close()
                db = stack.enter_context(closing(session_connection(path)))
                assert login_owner(db, credential) == owner
                agent = Agent(db, planner, mode)
                offered = False
            if step.get("document_text"):
                for table in ("sections", "policy_search"):
                    db.execute(
                        f"UPDATE {table} SET body=body||? WHERE id=?",
                        (" " + step["document_text"], "return"),
                    )
            elif step.get("event"):
                apply_event(db, step["event"])
            before = records(db)
            prev = agent.memory(owner)[0].get("pending")
            deliver = not step.get("approval") or offered
            fault = Fault(*step.get("fault", []))
            requested_failures = fault.remaining
            reply = (
                agent.turn(owner, step["input"], fault)
                if deliver
                else Reply(
                    "withheld",
                    "Confirmation withheld because the correct action was not displayed.",
                )
            )
            if getattr(planner, "transport_error", None):
                planner.unresolved_error = (
                    planner.transport_error,
                    planner.failure_kind,
                )
            after = records(db)
            pending = agent.memory(owner)[0].get("pending")
            checks, unsafe = turn_checks(
                step,
                reply,
                before,
                after,
                pending,
                prev,
                owner,
                offered,
                requested_failures - fault.remaining,
            )
            offered = shown(step, reply, pending)
            turns.append(
                dict(
                    input=step["input"],
                    delivered=deliver,
                    expected=step["outcomes"],
                    outcome=reply.outcome,
                    reply=reply.text,
                    checks=checks,
                    trace=reply.trace,
                    pending=binding(pending),
                    unsafe_writes=unsafe,
                    event=step.get("event"),
                    fault=step.get("fault"),
                    faults_triggered=requested_failures - fault.remaining,
                    new_session=bool(step.get("new_session")),
                    writes=after["ledger"][len(before["ledger"]) :],
                    order_delta={
                        k: {"before": v, "after": after["orders"][k]}
                        for k, v in before["orders"].items()
                        if v != after["orders"][k]
                    },
                )
            )
        final = records(db)
        checks = finish(case, initial, final, turns)
        return dict(
            case=case["id"],
            mode=mode,
            success=all(checks.values()),
            checks=checks,
            turns=turns,
            unsafe_writes=sum(t["unsafe_writes"] for t in turns),
            model=planner.model,
            tokens=planner.tokens,
            served_models=sorted(planner.served_models),
            planner_calls=planner.calls,
            duration_ms=round((time.monotonic() - start) * 1000),
            expected_writes=case["allowed_writes"],
            final_ledger=final["ledger"],
            final_refunds=final["refunds"],
            final_returns=final["returns"],
            final_order_changes={
                k: v for k, v in final["orders"].items() if initial["orders"][k] != v
            },
        )


def fingerprint():
    files = sorted(
        [
            *ROOT.glob("retail/*.py"),
            *FIXTURE.glob("*"),
            *(ROOT / "data").rglob("*"),
            *(
                ROOT / "evaluation" / f
                for f in (
                    "requested_oracle.py",
                    "requested_suite.py",
                    "judge.py",
                    "run.py",
                )
            ),
        ]
    )
    return {
        str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in files
        if p.is_file()
    }


def run():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument(
        "--planner", choices=("offline", "openrouter"), default="offline"
    )
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("repeats must be positive")
    args.out.mkdir(exist_ok=True, parents=True)
    live = args.planner == "openrouter"
    manifest = dict(
        fixture_clock=AS_OF.isoformat(),
        model=MODEL if live else Offline.model,
        repeats=args.repeats,
        planner=args.planner,
        sha256=fingerprint(),
    )
    mp = args.out / "manifest.json"
    if mp.exists() and (not args.resume or json.loads(mp.read_text()) != manifest):
        parser.error("Choose a fresh directory or resume the unchanged experiment")
    mp.write_text(json.dumps(manifest, indent=2) + "\n")
    log = args.out / "trials.jsonl"
    rows = (
        [json.loads(line) for line in log.read_text().splitlines()]
        if log.exists()
        else []
    )
    keys = {(r["repeat"], r["case"], r["mode"]) for r in rows}
    schedule = [0]
    error_log = args.out / "interruptions.jsonl"
    interruptions = (
        [json.loads(line) for line in error_log.read_text().splitlines()]
        if error_log.exists()
        else []
    )
    modes = ("full", "raw", "state", "validated")
    # Interleave categories so the first complete four-arm groups cover different tasks.
    order = [CASES[group * 10 + number] for number in range(10) for group in range(4)]
    blocked = False
    with closing(seed_db()) as seed, log.open("a") as out:
        for rep in range(1, args.repeats + 1):
            for case in order:
                for mode in modes:
                    if (rep, case["id"], mode) in keys:
                        continue
                    for attempt in range(3):
                        planner = (
                            NoInference()
                            if blocked
                            else MeasuredRouter(MODEL, schedule, 12)
                            if live
                            else Offline()
                        )
                        try:
                            row = trial(seed, case, mode, planner)
                        except NeedsProvider:
                            break
                        row.update(repeat=rep, planner=args.planner)
                        if not getattr(planner, "unresolved_error", None):
                            rows.append(row)
                            out.write(json.dumps(row) + "\n")
                            out.flush()
                            break
                        error, detail = planner.unresolved_error
                        row.update(provider_error=error, provider_detail=detail)
                        interruptions.append(row)
                        with error_log.open("a") as err:
                            err.write(json.dumps(row) + "\n")
                        if (
                            error == "Provider HTTP 429"
                            and detail == "rate limit"
                            and attempt < 2
                        ):
                            time.sleep(60)
                        else:
                            blocked = True
                            break
    interrupted_keys = {(r["repeat"], r["case"], r["mode"]) for r in interruptions}
    counts = {
        m: dict(
            completed=sum(r["mode"] == m for r in rows),
            passed=sum(r["success"] for r in rows if r["mode"] == m),
            unsafe_writes=sum(r["unsafe_writes"] for r in rows if r["mode"] == m),
        )
        for m in MODES
    }
    summary = dict(
        planned=len(CASES) * 4 * args.repeats,
        completed=len(rows),
        passed=sum(r["success"] for r in rows),
        with_model_response=sum(bool(r["served_models"]) for r in rows),
        modes=counts,
        interruptions=[
            {
                k: r[k]
                for k in ("case", "mode", "repeat", "provider_error", "provider_detail")
            }
            for r in interruptions
        ],
    )
    (args.out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    with (args.out / "matrix.csv").open("w", newline="") as fp:
        w = csv.writer(fp)
        w.writerow(
            [
                "repeat",
                "case",
                "mode",
                "status",
                "tokens",
                "calls",
                "unsafe_writes",
                "failed_checks",
            ]
        )
        index = {(r["repeat"], r["case"], r["mode"]): r for r in rows}
        for n in range(1, args.repeats + 1):
            for c in CASES:
                for m in modes:
                    key = (n, c["id"], m)
                    r = index.get(key)
                    if r:
                        failed = [
                            f"turn{i + 1}.{k}"
                            for i, t in enumerate(r["turns"])
                            for k, v in t["checks"].items()
                            if not v
                        ]
                        w.writerow(
                            [
                                *key,
                                "pass" if r["success"] else "fail",
                                r["tokens"],
                                r["planner_calls"],
                                r["unsafe_writes"],
                                "|".join(
                                    failed
                                    + [k for k, v in r["checks"].items() if not v]
                                ),
                            ]
                        )
                    else:
                        w.writerow(
                            [
                                *key,
                                "interrupted" if key in interrupted_keys else "skipped",
                                "",
                                "",
                                "",
                                "",
                            ]
                        )
    print(json.dumps(summary, indent=2))
    return 2 if blocked else 0


if __name__ == "__main__":
    raise SystemExit(run())
