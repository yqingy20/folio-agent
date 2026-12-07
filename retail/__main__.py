import argparse
import os
from pathlib import Path
from .access import access_tables, issue_login, reset_customer
from .store import ROOT, connect, initialize, warehouse_receive


def main():
    parser = argparse.ArgumentParser(description="Folio offline warehouse simulator")
    parser.add_argument("command", choices=["init", "receive", "issue-login", "reset"])
    parser.add_argument("order", nargs="?")
    parser.add_argument("--confirm-customer")
    parser.add_argument(
        "--db", default=os.getenv("FOLIO_DB", str(ROOT / "runtime" / "desk.sqlite"))
    )
    args = parser.parse_args()
    path = Path(args.db)
    path.parent.mkdir(parents=True, exist_ok=True)
    db = connect(path)
    try:
        initialize(db)
        access_tables(db)
        if args.command in {"issue-login", "reset"}:
            if (
                not args.order
                or not db.execute(
                    "SELECT 1 FROM customers WHERE id=?", (args.order,)
                ).fetchone()
            ):
                parser.error("Provide an existing customer ID, e.g. C001")
            if args.command == "issue-login":
                print(issue_login(db, args.order))
            else:
                reset_customer(db, args.order, args.confirm_customer)
                print(
                    "Customer reset complete. Scoped backup retained in reset_backups."
                )
        elif args.command == "receive":
            if not args.order:
                parser.error("receive needs an order ID")
            print(
                "Warehouse receipt recorded."
                if warehouse_receive(db, args.order.upper())
                else "Receipt already recorded."
            )
        else:
            print(
                "Ready:",
                db.execute("SELECT COUNT(*) FROM orders").fetchone()[0],
                "orders",
            )
    except ValueError as exc:
        parser.exit(1, str(exc) + "\n")
    finally:
        db.close()


if __name__ == "__main__":
    main()
