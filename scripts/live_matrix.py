"""Interleave categories and configurations, checkpoint each trial and keep outages visible."""

import argparse
from collections import Counter, defaultdict
import hashlib
import json
import os
from pathlib import Path
import time
from evaluation.run import (
    HELD_CASES,
    HOLDOUT,
    MODES,
    TURN_BUDGET,
    PacedOpenRouter,
    run_case,
    summarize,
)
from retail.store import ROOT, connect, initialize


def read_rows(path):
    return (
        [json.loads(l) for l in path.read_text().splitlines() if l]
        if path.exists()
        else []
    )


def key(r):
    return (r["repeat"], r["case"], r["mode"])


def progress(folder):
    rows = read_rows(folder / "trials.jsonl")
    failed = read_rows(folder / "interruptions.jsonl")
    all_cells = {(i, c["id"], m) for i in (1, 2, 3) for c in HELD_CASES for m in MODES}
    done = {key(r) for r in rows}
    interrupted = {key(r) for r in failed} - done
    report = {
        "planned": len(all_cells),
        "completed": len(done),
        "interrupted_cells": len(interrupted),
        "never_attempted": len(all_cells - done - interrupted),
        "missing": len(all_cells - done),
        "missing_cells": sorted(all_cells - done),
        "provider_error_attempts": len(failed),
        "service_errors": dict(
            Counter(
                str(x.get("provider_failure")) + " / " + str(x.get("provider_detail"))
                for x in failed
            )
        ),
        "complete_trial_metrics": summarize(rows),
    }
    (folder / "coverage.json").write_text(json.dumps(report, indent=2) + "\n")
    (folder / "summary.json").write_text(
        json.dumps(report["complete_trial_metrics"], indent=2) + "\n"
    )
    return report


def append(path, row):
    with path.open("a") as f:
        f.write(json.dumps(row) + "\n")
        f.flush()
        os.fsync(f.fileno())


def manifest(model):
    return {
        "split": "holdout",
        "cases_sha256": hashlib.sha256(
            json.dumps(HELD_CASES, sort_keys=True).encode()
        ).hexdigest(),
        "source_sha256": hashlib.sha256(
            b"".join(
                p.read_bytes()
                for folder in ("retail", "evaluation", "data")
                for p in sorted((ROOT / folder).rglob("*"))
                if p.suffix in {".py", ".csv", ".json", ".rdf"}
            )
        ).hexdigest(),
        "planner": "openrouter",
        "model": model,
        "repeats": 3,
        "mode": None,
        "case": None,
        "turn_budget": TURN_BUDGET,
    }


def cells():
    groups = defaultdict(list)
    for case in HELD_CASES:
        groups[case["group"]].append(case)
    # The first round includes each category and each configuration once, regardless of early service limits.
    for repeat in (1, 2, 3):
        for n in range(10):
            for arm in range(4):
                for g, group in enumerate(groups.values()):
                    yield repeat, group[n], MODES[(arm + g + repeat - 1) % 4]


def interrupted(row, planner):
    if not planner.transport_error:
        return False
    for t in row["transcript"]:
        rejected = [
            e for e in t["trace"] if e["tool"] in {"planner", "rejected_proposal"}
        ]
        if (
            t["outcome"] == "escalated"
            and rejected
            and rejected[-1]["tool"] == "rejected_proposal"
            and rejected[-1]["detail"] == planner.transport_error
        ):
            return True
    return False


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--model", default="liquid/lfm-3-1.7b:free")
    p.add_argument("--out", type=Path, default=ROOT / "runtime/live")
    p.add_argument("--requests-per-minute", type=int, default=12)
    p.add_argument("--report-only", action="store_true")
    args = p.parse_args()
    folder = args.out
    folder.mkdir(parents=True, exist_ok=True)
    if args.report_only:
        print(
            {
                k: v
                for k, v in progress(folder).items()
                if k not in {"missing_cells", "complete_trial_metrics"}
            }
        )
        return
    if not os.getenv("OPENROUTER_API_KEY"):
        p.error("Set OPENROUTER_API_KEY.")
    if (
        args.model in {"openrouter/free", "openrouter/auto"}
        or args.requests_per_minute <= 0
    ):
        p.error("Use a pinned model and positive rate.")
    config = manifest(args.model)
    fp = folder / "manifest.json"
    if fp.exists() and json.loads(fp.read_text()) != config:
        p.error("The existing run uses different code, settings or fixtures.")
    if not fp.exists():
        fp.write_text(json.dumps(config, indent=2) + "\n")
    seed = connect(":memory:")
    initialize(seed, orders_csv=HOLDOUT / "orders.csv")
    try:
        done = {key(r) for r in read_rows(folder / "trials.jsonl")}
        attempts = Counter(key(r) for r in read_rows(folder / "interruptions.jsonl"))
        schedule = [0.0]
        consecutive = 0
        for _ in range(3):
            for rep, case, mode in cells():
                cell = (rep, case["id"], mode)
                if cell in done or attempts[cell] >= 3:
                    continue
                planner = PacedOpenRouter(
                    args.model, schedule, args.requests_per_minute
                )
                row = run_case(seed, case, mode, planner)
                row["repeat"] = rep
                if interrupted(row, planner):
                    row.update(
                        provider_failure=planner.transport_error,
                        provider_detail=planner.failure_kind,
                    )
                    append(folder / "interruptions.jsonl", row)
                    attempts[cell] += 1
                    consecutive += 1
                    print(
                        "Interrupted",
                        cell,
                        planner.transport_error,
                        planner.failure_kind,
                        flush=True,
                    )
                    if (
                        planner.failure_kind == "daily quota"
                        or planner.transport_error
                        in {
                            "Provider HTTP 401",
                            "Provider HTTP 402",
                            "Provider HTTP 403",
                        }
                        or consecutive >= 3
                    ):
                        print(
                            "Stopped at provider limit; completed and missing cells retained.",
                            flush=True,
                        )
                        return
                    time.sleep(30 * consecutive)
                else:
                    append(folder / "trials.jsonl", row)
                    done.add(cell)
                    consecutive = 0
                    if len(done) % 10 == 0:
                        print("Completed", len(done), "/ 480", flush=True)
                progress(folder)
    finally:
        seed.close()
        progress(folder)


if __name__ == "__main__":
    main()
