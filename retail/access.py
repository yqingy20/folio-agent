"""Host-only customer provisioning and atomic, customer-scoped simulator maintenance."""

import hashlib
import json
import re
import secrets
from datetime import datetime, timezone

from .store import connect, initialize, transaction


def access_tables(db):
    db.execute(
        """CREATE TABLE IF NOT EXISTS demo_logins
               (owner TEXT PRIMARY KEY REFERENCES customers(id), digest TEXT UNIQUE NOT NULL)"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS reset_backups
               (seq INTEGER PRIMARY KEY, owner TEXT NOT NULL, created TEXT NOT NULL, snapshot TEXT NOT NULL)"""
    )


def login_owner(db, code):
    if not isinstance(code, str) or not re.fullmatch(r"[\w-]{40,64}", code):
        return None
    digest = hashlib.sha256(code.encode()).hexdigest()
    row = db.execute(
        "SELECT owner FROM demo_logins WHERE digest=?", (digest,)
    ).fetchone()
    return row["owner"] if row else None


def issue_login(db, owner):
    code = secrets.token_urlsafe(32)
    digest = hashlib.sha256(code.encode()).hexdigest()
    with transaction(db):
        db.execute(
            "INSERT INTO demo_logins VALUES(?,?) ON CONFLICT(owner) DO UPDATE SET digest=excluded.digest",
            (owner, digest),
        )
    return code


def reset_customer(db, owner, confirmation):
    if not re.fullmatch(r"C[0-9]{3}", owner) or confirmation != owner:
        raise ValueError("Type the exact customer ID to authorize the reset.")
    pristine = connect(":memory:")
    try:
        initialize(pristine)
        ids = [
            r[0]
            for r in pristine.execute("SELECT id FROM orders WHERE owner=?", (owner,))
        ]
        if not ids:
            raise ValueError("Unknown fixture customer.")
        criteria = "oid IN (SELECT id FROM orders WHERE owner=?)"
        tables = {
            "refunds": criteria,
            "receipts": criteria,
            "returns": criteria,
            "actions": "owner=?",
            "turns": "owner=?",
            "orders": "owner=?",
            "memory": "owner=?",
            "customers": "id=?",
        }
        with transaction(db):
            backup = {
                t: [
                    dict(r)
                    for r in db.execute(f"SELECT * FROM {t} WHERE {where}", (owner,))
                ]
                for t, where in tables.items()
            }
            if sorted(r["id"] for r in backup["orders"]) != sorted(ids):
                raise ValueError("Live profile differs from the seed; reset cancelled.")
            db.execute(
                "INSERT INTO reset_backups(owner,created,snapshot) VALUES(?,?,?)",
                (owner, datetime.now(timezone.utc).isoformat(), json.dumps(backup)),
            )
            for t in ("refunds", "receipts", "returns", "actions", "turns"):
                db.execute(f"DELETE FROM {t} WHERE {tables[t]}", (owner,))
            for oid in ids:
                seed = pristine.execute(
                    "SELECT status FROM orders WHERE id=?", (oid,)
                ).fetchone()
                db.execute(
                    "UPDATE orders SET status=?,version=version+1 WHERE id=? AND owner=?",
                    (seed[0], oid, owner),
                )
            for t in ("returns", "receipts", "refunds"):
                for row in pristine.execute(
                    f"SELECT * FROM {t} WHERE {criteria}", (owner,)
                ):
                    db.execute(
                        f"INSERT INTO {t} VALUES({','.join('?' for _ in row)})",
                        tuple(row),
                    )
            db.execute(
                "UPDATE memory SET state='{}',revision=revision+1 WHERE owner=?",
                (owner,),
            )
            db.execute(
                "UPDATE customers SET preference='Standard' WHERE id=?", (owner,)
            )
    finally:
        pristine.close()
