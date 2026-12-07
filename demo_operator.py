"""Host-only rehearsal commands for the full, policy-enforcing application."""
import argparse
import json
import os
from pathlib import Path
from retail.store import ROOT, connect, initialize, lookup_order, transaction


def arm_lookup(db, owner):
    with transaction(db):
        if not db.execute("SELECT 1 FROM customers WHERE id=?", (owner,)).fetchone():
            raise ValueError("Unknown customer.")
        db.execute("CREATE TABLE IF NOT EXISTS rehearsal_timeouts (owner TEXT PRIMARY KEY REFERENCES customers(id), expires INTEGER NOT NULL)")
        db.execute("INSERT OR REPLACE INTO rehearsal_timeouts VALUES (?,unixepoch()+120)", (owner,))


def take_timeout(db, owner):
    exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='rehearsal_timeouts'").fetchone()
    if not exists:
        return False
    with transaction(db):
        row = db.execute("SELECT expires >= unixepoch() FROM rehearsal_timeouts WHERE owner=?", (owner,)).fetchone()
        if row:
            db.execute("DELETE FROM rehearsal_timeouts WHERE owner=?", (owner,))
    return bool(row and row[0])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    fault = sub.add_parser("interrupt-next-request")
    fault.add_argument("customer")
    inspect = sub.add_parser("inspect-order")
    inspect.add_argument("customer")
    inspect.add_argument("order")
    args = parser.parse_args()
    db = connect(Path(os.getenv("FOLIO_DB", ROOT / "runtime/desk.sqlite")))
    try:
        initialize(db)
        if args.cmd == "interrupt-next-request":
            arm_lookup(db, args.customer)
            print("One transient lookup interruption armed on this customer's next request for two minutes.")
        else:
            facts = lookup_order(db, args.customer, args.order)
            if not facts:
                parser.error("Order unavailable.")
            ledger = [dict(r) for r in db.execute("SELECT tool,oid,cents,confirmed FROM actions WHERE owner=? AND oid=? ORDER BY rowid", (args.customer, args.order))]
            print(json.dumps({"order": facts, "actions": ledger}, indent=2))
    finally:
        db.close()


if __name__ == "__main__":
    main()
