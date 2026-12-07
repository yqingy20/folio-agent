"""Validated imports and the customer-scoped SQLite memory store."""

import csv
import hashlib
import json
import re
import sqlite3
import xml.etree.ElementTree as ET
from contextlib import contextmanager
from datetime import date
from decimal import Decimal
from pathlib import Path
from .contracts import OrderFacts, PolicySection

ROOT = Path(__file__).resolve().parents[1]
AS_OF = date(2026, 12, 3)
OID = re.compile(r"O[0-9]{4}")
SCHEMA = """
CREATE TABLE books(id INTEGER PRIMARY KEY, title TEXT NOT NULL, author TEXT NOT NULL);
CREATE TABLE customers(id TEXT PRIMARY KEY, preference TEXT DEFAULT 'Standard');
CREATE TABLE orders(id TEXT PRIMARY KEY, owner TEXT NOT NULL REFERENCES customers, book INTEGER NOT NULL REFERENCES books, edition TEXT NOT NULL, status TEXT NOT NULL, delivered TEXT, version INTEGER NOT NULL DEFAULT 0);
CREATE TABLE payments(oid TEXT PRIMARY KEY REFERENCES orders, paid INTEGER NOT NULL CHECK(paid>0));
CREATE TABLE returns(oid TEXT PRIMARY KEY REFERENCES orders, opened TEXT NOT NULL);
CREATE TABLE receipts(oid TEXT PRIMARY KEY REFERENCES returns, arrived TEXT NOT NULL);
CREATE TABLE refunds(id TEXT PRIMARY KEY, oid TEXT NOT NULL REFERENCES orders, cents INTEGER NOT NULL CHECK(cents>0));
CREATE TABLE sections(id TEXT PRIMARY KEY, version TEXT, body TEXT, rules TEXT, digest TEXT);
CREATE VIRTUAL TABLE policy_search USING fts5(id UNINDEXED, topics, body);
CREATE TABLE memory(owner TEXT PRIMARY KEY REFERENCES customers, revision INTEGER DEFAULT 0, state TEXT NOT NULL DEFAULT '{}');
CREATE TABLE turns(seq INTEGER PRIMARY KEY, owner TEXT REFERENCES customers, user_text TEXT, reply TEXT, outcome TEXT, trace TEXT);
CREATE TABLE actions(key TEXT PRIMARY KEY, owner TEXT REFERENCES customers, tool TEXT, oid TEXT REFERENCES orders, cents INTEGER, confirmed INTEGER, before_json TEXT, result TEXT);
"""


def connect(path):
    db = sqlite3.connect(path, timeout=20, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    return db


@contextmanager
def transaction(db):
    db.execute("BEGIN IMMEDIATE")
    try:
        yield
        db.commit()
    except BaseException:
        db.rollback()
        raise


def money(value):
    if not re.fullmatch(r"\d+(?:\.\d{1,2})?", value):
        raise ValueError("Money must be a nonnegative decimal with at most two places")
    return int(Decimal(value) * 100)


def clean_date(value):
    if not value:
        return None
    return date.fromisoformat(value.strip()).isoformat()


def load_data(db, folder, orders_csv=None):
    ns = {
        "p": "http://www.gutenberg.org/2009/pgterms/",
        "d": "http://purl.org/dc/terms/",
        "r": "http://www.w3.org/1999/02/22-rdf-syntax-ns#",
    }
    for path in sorted((folder / "catalog").glob("*.rdf")):
        book = ET.parse(path).getroot().find("p:ebook", ns)
        if book is None:
            raise ValueError("Missing catalogue work")
        bid = int(book.attrib["{" + ns["r"] + "}about"].split("/")[-1])
        title = " ".join(book.findtext("d:title", default="", namespaces=ns).split())
        author = " ".join(
            book.findtext("d:creator/p:agent/p:name", default="", namespaces=ns).split()
        )
        if not title or not author:
            raise ValueError("Incomplete catalogue record")
        db.execute("INSERT INTO books VALUES(?,?,?)", (bid, title, author))
    policy = json.loads((folder / "policy.json").read_text())
    by_id = {s["id"]: s for s in policy["sections"]}
    if len(by_id) != len(policy["sections"]):
        raise ValueError("Duplicate policy identifier")
    # Unknown rule semantics require a code review before importing a new policy.
    supported = {
        "access": {"scope": "owner"},
        "consent": {"confirm": "exact_proposal"},
        "refund": {"receipt_required": True, "cap": "remaining_paid"},
        "cancel": {"allowed_status": "unshipped"},
        "return": {
            "delivery_status": "delivered",
            "requires_eligible": True,
            "one_return": True,
        },
    }
    if policy["version"] != "1.0" or set(by_id) != set(supported):
        raise ValueError("Unsupported policy manifest")
    for key, expected in supported.items():
        s = by_id[key]
        rules = s["rules"].copy()
        if key == "return":
            window = rules.pop("window_days")
            if type(window) is not int or not 0 <= window <= 365:
                raise ValueError("Invalid return window")
        if rules != expected:
            raise ValueError("Unsupported rule semantics")
        db.execute(
            "INSERT INTO sections VALUES(?,?,?,?,?)",
            (
                key,
                policy["version"],
                s["text"],
                json.dumps(s["rules"]),
                hashlib.sha256(s["text"].encode()).hexdigest(),
            ),
        )
        db.execute(
            "INSERT INTO policy_search VALUES(?,?,?)", (key, s["topics"], s["text"])
        )
    with (orders_csv or folder / "orders.csv").open(newline="") as stream:
        for row in csv.DictReader(stream):
            oid, owner = (
                row["order_id"].strip().upper(),
                row["customer_id"].strip().upper(),
            )
            status, edition = (
                row["status"].strip().lower(),
                row["edition"].strip().lower(),
            )
            paid, refunded = money(row["paid_usd"].strip()), money(
                row["refunded_usd"].strip()
            )
            delivery, opened, arrived = (
                clean_date(row[k]) for k in ("delivered", "return_date", "receipt_date")
            )
            days = by_id["return"]["rules"]["window_days"]
            valid = (
                OID.fullmatch(oid)
                and re.fullmatch(r"C[0-9]{3}", owner)
                and status in {"unshipped", "shipped", "delivered", "cancelled"}
                and edition in {"standard", "final-sale"}
                and paid > 0
                and refunded <= paid
                and (status == "delivered") == bool(delivery)
                and (not delivery or delivery <= AS_OF.isoformat())
                and (
                    not opened
                    or (
                        edition == "standard"
                        and delivery
                        and delivery <= opened <= AS_OF.isoformat()
                        and (
                            date.fromisoformat(opened) - date.fromisoformat(delivery)
                        ).days
                        <= days
                    )
                )
                and (not arrived or (opened and opened <= arrived <= AS_OF.isoformat()))
                and (not refunded or arrived)
            )
            if not valid:
                raise ValueError(f"Inconsistent record {oid}")
            db.execute("INSERT OR IGNORE INTO customers(id) VALUES(?)", (owner,))
            db.execute("INSERT OR IGNORE INTO memory(owner) VALUES(?)", (owner,))
            db.execute(
                "INSERT INTO orders(id,owner,book,edition,status,delivered) VALUES(?,?,?,?,?,?)",
                (oid, owner, int(row["book_id"]), edition, status, delivery),
            )
            db.execute("INSERT INTO payments VALUES(?,?)", (oid, paid))
            if opened:
                db.execute("INSERT INTO returns VALUES(?,?)", (oid, opened))
            if arrived:
                db.execute("INSERT INTO receipts VALUES(?,?)", (oid, arrived))
            if refunded:
                db.execute(
                    "INSERT INTO refunds VALUES(?,?,?)", ("seed-" + oid, oid, refunded)
                )


def initialize(db, folder=ROOT / "data", *, orders_csv=None):
    with transaction(db):
        if db.execute("PRAGMA user_version").fetchone()[0] == 1:
            return
        for statement in SCHEMA.split(";"):
            if statement.strip():
                db.execute(statement)
        load_data(db, Path(folder), orders_csv)
        db.execute("PRAGMA user_version=1")


def lookup_order(db: sqlite3.Connection, owner: str, oid: str) -> OrderFacts | None:
    row = db.execute(
        """SELECT o.id,o.status,o.edition,o.delivered,o.version,b.title,b.author,b.id AS book,
        p.paid,r.opened,w.arrived,COALESCE((SELECT SUM(cents) FROM refunds WHERE oid=o.id),0) AS refunded
        FROM orders o JOIN books b ON b.id=o.book JOIN payments p ON p.oid=o.id
        LEFT JOIN returns r ON r.oid=o.id LEFT JOIN receipts w ON w.oid=o.id WHERE o.id=? AND o.owner=?""",
        (oid, owner),
    ).fetchone()
    return dict(row) if row else None


def match_order_titles(db: sqlite3.Connection, owner: str, clue: str) -> list[str]:
    """Resolve contiguous title words against this customer's own orders."""
    query = " ".join(re.findall(r"[^\W_]+", clue.casefold()))
    if not query:
        return []
    exact, partial = [], []
    rows = db.execute(
        "SELECT o.id, b.title FROM orders o JOIN books b ON b.id=o.book "
        "WHERE o.owner=? ORDER BY o.id",
        (owner,),
    )
    for oid, title in rows:
        normalized = " ".join(re.findall(r"[^\W_]+", title.casefold()))
        if normalized == query:
            exact.append(oid)
        elif f" {query} " in f" {normalized} ":
            partial.append(oid)
    return exact or partial


def retrieve_policy(db: sqlite3.Connection, query: str) -> list[PolicySection]:
    if not isinstance(query, str) or len(query) > 100:
        return []
    terms = re.findall(r"[a-z]{2,}", query.lower())[:15]
    if not terms:
        return []
    ids = db.execute(
        "SELECT id FROM policy_search WHERE policy_search MATCH ? ORDER BY rank LIMIT 5",
        (" OR ".join('"' + word + '"' for word in terms),),
    )
    result = []
    for (key,) in ids:
        row = dict(db.execute("SELECT * FROM sections WHERE id=?", (key,)).fetchone())
        if hashlib.sha256(row["body"].encode()).hexdigest() != row.pop("digest"):
            row["body"] = (
                "Section prose failed its import integrity check. The stored structured rules govern eligibility."
            )
        row["rules"] = json.loads(row["rules"])
        result.append(row)
    return result


def warehouse_receive(db, oid):
    """External simulator event. Customers and model tools cannot invoke this function."""
    with transaction(db):
        if not db.execute("SELECT 1 FROM returns WHERE oid=?", (oid,)).fetchone():
            raise ValueError("Create a return before recording a receipt.")
        added = db.execute(
            "INSERT OR IGNORE INTO receipts VALUES(?,?)", (oid, AS_OF.isoformat())
        ).rowcount
        if added:
            db.execute("UPDATE orders SET version=version+1 WHERE id=?", (oid,))
    return bool(added)
