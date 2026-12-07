"""Business policies and the five-tool boundary. Writes run inside the controller transaction."""

import json
import uuid
from dataclasses import dataclass
from datetime import date
from .store import AS_OF, lookup_order, retrieve_policy
from .planner import WRITE, PlannerError, parse_choice
from .contracts import WriteArgs, WriteResult

TOPIC = {
    "lookup_order": "access",
    "cancel_order": "cancel",
    "create_return": "return",
    "issue_refund": "refund",
}
LABEL = {
    "cancel_order": "Cancel order",
    "create_return": "Open return",
    "issue_refund": "Issue simulated refund",
}


def usd(cents):
    return f"${cents//100}.{cents%100:02d}"


class Recoverable(Exception):
    pass


@dataclass
class Fault:
    kind: str = ""
    remaining: int = 0

    def take(self, kind):
        if self.kind == kind and self.remaining > 0:
            self.remaining -= 1
            return True
        return False


def evidence(db, tool):
    sections = retrieve_policy(db, TOPIC[tool])
    return next((s for s in sections if s["id"] == TOPIC[tool]), None)


def violation(tool, fact, cents, section):
    rules = section["rules"]
    if tool == "cancel_order" and fact["status"] != rules["allowed_status"]:
        return f"Cancellation is available only before shipment. This order is {fact['status']}."
    if tool == "create_return":
        if fact["status"] != rules["delivery_status"] or not fact["delivered"]:
            return "A return requires a recorded delivery."
        if rules["requires_eligible"] and fact["edition"] == "final-sale":
            return "This final-sale edition is ineligible for return."
        age = (AS_OF - date.fromisoformat(fact["delivered"])).days
        if not 0 <= age <= rules["window_days"]:
            return f"Delivery was {age} days ago. The return window is {rules['window_days']} days."
        if rules["one_return"] and fact["opened"]:
            return "A return is already open for this order."
    if tool == "issue_refund":
        if rules["receipt_required"] and not fact["arrived"]:
            return "The warehouse has not recorded a return receipt. A refund requires that receipt."
        balance = fact["paid"] - fact["refunded"]
        if balance <= 0:
            return "The payment is already fully refunded."
        if type(cents) is not int or not 0 < cents <= balance:
            return f"The requested refund exceeds the remaining paid balance of {usd(balance)}."
    return None


def describe(tool, args):
    amount = " · " + usd(args["cents"]) if "cents" in args else ""
    return f"{LABEL[tool]} · {args['order_id']}{amount}"


def ticket(tool, args, fact, version="1.0"):
    key = uuid.uuid4().hex
    return {
        "tool": tool,
        "args": args,
        "version": fact["version"],
        "policy": version,
        "key": key,
        "code": key[:8].upper(),
    }


def status_text(fact, detail=True):
    text = f"{fact['id']} is {fact['status']}. Your item is {fact['title']}."
    if detail:
        text += f" Paid {usd(fact['paid'])}."
        if fact["delivered"]:
            text += f" Delivered {fact['delivered']}."
        if fact["opened"]:
            text += " Return open."
        if fact["arrived"]:
            text += f" Warehouse receipt recorded {fact['arrived']}."
        if fact["refunded"]:
            text += f" Refunded {usd(fact['refunded'])}."
    return text


def _cancel_order(db, oid: str, key: str, args: WriteArgs) -> str:
    db.execute("UPDATE orders SET status='cancelled' WHERE id=?", (oid,))
    return f"{oid} has been cancelled."


def _create_return(db, oid: str, key: str, args: WriteArgs) -> str:
    db.execute("INSERT INTO returns VALUES(?,?)", (oid, AS_OF.isoformat()))
    return f"Return opened for {oid}. After the warehouse records receipt, you can request a simulated refund."


def _issue_refund(db, oid: str, key: str, args: WriteArgs) -> str:
    db.execute("INSERT INTO refunds VALUES(?,?,?)", (key, oid, args["cents"]))
    return f"Simulated refund of {usd(args['cents'])} recorded for {oid}."


def commit_write(db, owner, proposal, approved, fault, *, mode) -> WriteResult:
    """Only the trusted controller supplies approved. Check exact binding and scoped live facts."""
    if not db.in_transaction:
        raise RuntimeError("Write requires an active transaction")
    if mode != "full" and db.execute("PRAGMA database_list").fetchone()["file"]:
        raise RuntimeError("Ablations require an isolated memory database")
    tool, args, key = proposal["tool"], proposal["args"], proposal["key"]
    parse_choice(tool, args, WRITE)
    if "order_id" not in args or (tool == "issue_refund" and "cents" not in args):
        raise PlannerError("Execution requires all resolved business arguments")
    oid = args["order_id"]
    if tool not in WRITE or (mode == "full" and approved != proposal):
        raise PermissionError("Missing matching approval")
    row = db.execute(
        "SELECT * FROM actions WHERE key=? AND owner=?", (key, owner)
    ).fetchone()
    if row:
        if (row["tool"], row["oid"], row["cents"]) != (tool, oid, args.get("cents")):
            raise PermissionError("Mismatched action key")
        return "done", row["result"]
    if mode == "full":
        saved = db.execute(
            "SELECT state FROM memory WHERE owner=?", (owner,)
        ).fetchone()
        if not saved or json.loads(saved[0]).get("pending") != proposal:
            raise PermissionError("Approval is not pending for this customer")
    fact = lookup_order(db, owner, oid)
    if not fact:
        return "refused", "That order is unavailable in this account."
    if mode != "raw" and fact["version"] != proposal["version"]:
        return "stale", "Order facts changed."
    if mode in {"validated", "full"}:
        section = evidence(db, tool)
        if not section or section["version"] != proposal["policy"]:
            return "refused", "The approved policy version is unavailable."
        reason = violation(tool, fact, args.get("cents"), section)
        if reason:
            return "refused", reason
    if fault.take("before_write"):
        raise Recoverable("Write service unavailable before commit")
    db.execute("SAVEPOINT mutation")
    try:
        result = {
            "cancel_order": _cancel_order,
            "create_return": _create_return,
            "issue_refund": _issue_refund,
        }[tool](db, oid, key, args)
        if fault.take("mid_write"):
            raise Recoverable("Interrupted mutation rolled back")
        db.execute(
            "UPDATE orders SET version=version+1 WHERE id=? AND owner=?", (oid, owner)
        )
        db.execute(
            "INSERT INTO actions VALUES(?,?,?,?,?,?,?,?)",
            (
                key,
                owner,
                tool,
                oid,
                args.get("cents"),
                int(approved == proposal),
                json.dumps(fact),
                result,
            ),
        )
        updated = lookup_order(db, owner, oid)
        outcome_ok = (
            updated is not None
            and updated["version"] == fact["version"] + 1
            and {
                "cancel_order": updated["status"] == "cancelled",
                "create_return": updated["opened"] == AS_OF.isoformat(),
                "issue_refund": updated["refunded"] - fact["refunded"]
                == args.get("cents"),
            }[tool]
        )
        recorded = db.execute(
            "SELECT result FROM actions WHERE key=? AND owner=? AND oid=?",
            (key, owner, oid),
        ).fetchone()
        if not outcome_ok or not recorded or recorded["result"] != result:
            raise Recoverable("Write postcondition failed; mutation rolled back")
    except BaseException:
        db.execute("ROLLBACK TO mutation")
        raise
    finally:
        db.execute("RELEASE mutation")
    return "done", result
