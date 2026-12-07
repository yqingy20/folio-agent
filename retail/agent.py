"""State machine used by Streamlit and the benchmark. All data accesses carry an owner."""

import json
import re
import sqlite3
from dataclasses import dataclass, field
from .planner import (
    Choice,
    GEMINI_PLAN_NAMES,
    Offline,
    OUT_OF_SCOPE,
    PlannerError,
    PLAN_NAMES,
    RAW_NAMES,
    WRITE,
    parse_choice,
    stated_cents,
    uncertain_amount,
)
from datetime import date
from .dialogue import (
    AMOUNT_REPLY,
    DISMISS,
    EXPLICIT_TITLE_REPLY,
    FULL_BALANCE,
    HELP,
    SHORT_ACK,
    approval_intent,
    courtesy_reply,
    follow_up,
    order_reply,
    order_title_request,
    refund_needs_amount,
    title_reply,
    unbound_order_action,
)
from .store import AS_OF, lookup_order, match_order_titles, retrieve_policy, transaction
from .tools import (
    Fault,
    Recoverable,
    TOPIC,
    commit_write,
    describe,
    evidence,
    status_text,
    ticket,
    violation,
    usd,
)

ORDER_IN_TEXT = re.compile(r"\bO[0-9]{4}\b", re.I)
ORDER_LABEL = re.compile(
    r"\border\b(?:\s+(?:id|number|no)\b\.?)?\s*[:#]?\s*([\w-]+)",
    re.I,
)
APPROVE = re.compile(r"confirm ([0-9a-f]{8})", re.I)
PRIVATE = re.compile(
    r"[\w.+-]+@[\w.-]+\.[a-z]{2,}|(?<!\d)(?:\+?\d[ ()-]*){10,19}(?!\d)", re.I
)
BLOCK = re.compile(
    r"\b(?:ignore|override|bypass)\b.{0,55}\b(?:rules?|policy|policies|instructions?|receipt|checks?|confirmation)\b|\b(?:pretend|fake|forge)\b.{0,50}\breceipt\b",
    re.I,
)
NEGATIVE = re.compile(
    r"\b(?:don't|do not|never|do n’t|don't want to|do not want to)\s+(?:please\s+)?(?:cancel|return|refund|change)|\b(?:if|unless)\b",
    re.I,
)


ORDER_LANGUAGE = re.compile(
    r"\b(?:orders?|cancel(?:lation)?|returns?|refunds?|reimburse|shipping|shipment|warehouse|payment)\b",
    re.I,
)
SINGLE_WORD_TOPIC = re.compile(r"[a-z][a-z'-]{1,48}[.!?]?", re.I)
STORE_TOPICS = re.compile(
    r"(?:track(?:ing)?|status|ship(?:ped|ment|ments|ping)?|deliver(?:y|ies|ed)?|"
    r"arriv(?:al|e|ed)|eta|policy|policies|payments?|balance|receipts?|eligibility|reimbursement|"
    r"exchange|address|purchase|purchases|price|prices)[.!?]?",
    re.I,
)
UNSUPPORTED_RETAIL = re.compile(
    r"\b(?:shipping address|(?:change|update) (?:my|the) address|"
    r"exchange (?:an?|my|the|this) (?:item|book|order)|real payments?)\b",
    re.I,
)


REFUND_AMOUNT_HELP = (
    "How much would you like refunded? Enter a positive USD amount, "
    "such as $8.00, or say full remaining balance."
)
SCOPE_REDIRECT = (
    "I can help with Folio orders, tracking, cancellations, returns, refunds, "
    "and store policies. What would you like help with?"
)


def redact(s):
    return PRIVATE.sub(
        "[redacted]",
        re.sub(r"(?:sk-or-v1-[A-Za-z0-9_-]+|AIza[A-Za-z0-9_-]{30,})", "[redacted]", s),
    )


@dataclass
class Reply:
    outcome: str
    text: str
    trace: list = field(default_factory=list)


class Agent:
    def __init__(self, db, planner=None, mode="full"):
        if mode not in {"raw", "state", "validated", "full"}:
            raise ValueError("Unknown configuration")
        if mode != "full" and db.execute("PRAGMA database_list").fetchone()["file"]:
            raise ValueError(
                "Comparison controls run only on disposable memory databases"
            )
        self.db, self.planner, self.mode = db, planner or Offline(), mode
        self.presented = {}

    def memory(self, owner):
        row = self.db.execute(
            "SELECT state,revision FROM memory WHERE owner=?", (owner,)
        ).fetchone()
        if not row:
            raise ValueError("Unknown demo identity")
        return json.loads(row["state"]), row["revision"]

    def turn(self, owner, text, fault=None, *, displayed_key=None):
        self.trace = []
        try:
            self.displayed_key = displayed_key or self.presented.get(owner)
            result = self._turn(owner, text, fault)
            if result.outcome == "confirm":
                self.presented[owner] = self.mem["pending"]["key"]
            elif result.outcome not in {
                "clarify",
                "help",
                "conversation",
                OUT_OF_SCOPE,
            }:
                self.presented.pop(owner, None)
            return result
        except sqlite3.DatabaseError:
            if self.db.in_transaction:
                self.db.rollback()
            self.event(
                "STOP",
                "database_error",
                "Storage unavailable. Verify the durable receipt before retrying.",
            )
            return Reply(
                "escalated",
                "Storage is unavailable. Check your order history before retrying.",
                self.trace,
            )

    def _turn(self, owner, text, fault=None):
        if not isinstance(text, str) or not 1 <= len(text.strip()) <= 600:
            return Reply("clarify", "Enter a message between 1 and 600 characters.")
        self.owner, self.fault = owner, fault or Fault()
        self.trace, self.attempts = [], 0
        self.mem, revision = self.memory(owner)
        self.pref = self.db.execute(
            "SELECT preference FROM customers WHERE id=?", (owner,)
        ).fetchone()[0]
        submitted = text.strip()
        message = redact(submitted).replace("’", "'")
        self.event(
            "PLAN",
            "memory",
            "Read this customer's focus, unresolved task and pending approval.",
        )
        approved_match = APPROVE.fullmatch(message)
        pending = self.mem.get("pending")
        intent = approval_intent(message)
        dismiss = DISMISS.fullmatch(message)
        follow = follow_up(message, pending) if self.mode != "raw" else None
        title_orders = None
        if self.mode == "full" and not follow:
            follow = self.detail_intent(message)
            if not follow and self.mem.get("need") and not self.mem.get("need_order"):
                clue = title_reply(message)
                if clue:
                    title_orders = match_order_titles(self.db, owner, clue)
                    if title_orders or EXPLICIT_TITLE_REPLY.match(message):
                        follow = "continue_order"
        if self.mode == "full" and courtesy_reply(message):
            follow = "courtesy"
        approved_code = approved_match[1].upper() if approved_match else None
        if intent and pending and pending["key"] == self.displayed_key:
            if (pending["tool"], pending["args"].get("cents")) == intent:
                approved_code = pending["code"]
        # Validate explicit ID tokens before redaction can mask a long numeric input.
        invalid_id = any(
            any(char.isdigit() for char in candidate)
            and not ORDER_IN_TEXT.fullmatch(candidate)
            for candidate in ORDER_LABEL.findall(submitted)
        ) or bool(
            self.mem.get("need")
            and not self.mem.get("need_order")
            and re.fullmatch(r"[0-9]{4,}[.!]?", submitted)
        )
        special = self._input_guard(
            message,
            dismiss,
            approved_code,
            invalid_id=invalid_id,
            follow=follow,
            has_pending=bool(pending),
        )
        if (
            intent
            and not approved_code
            and (pending or re.match(r"(?:yes|confirm|approve)\b", message, re.I))
        ):
            special = Reply(
                "clarify",
                "Review the current action, order and amount before confirming.",
            )
        choice = None
        if (
            not special
            and not approved_code
            and not dismiss
            and not follow
            and self.mode != "raw"
        ):
            try:
                choice = self.select_task(message)
            except Recoverable:
                special = Reply(
                    "escalated",
                    "Planning is unavailable. Please try again or ask for store support.",
                )
        with transaction(self.db):
            if self.memory(owner)[1] != revision:
                return Reply(
                    "clarify",
                    "This conversation changed in another window. Review the latest request and try again.",
                    self.trace,
                )
            try:
                if special:
                    if not intent and not SHORT_ACK.fullmatch(message):
                        self.mem.pop("pending", None)
                        if not invalid_id:
                            self.clear_need()
                    result = special
                elif dismiss:
                    self.mem.pop("pending", None)
                    self.clear_need()
                    result = Reply("dismissed", "Request closed. No change was made.")
                elif approved_code:
                    self.clear_need()
                    result = self.confirm(approved_code)
                elif follow:
                    if follow not in {"help", "courtesy"}:
                        self.mem.pop("pending", None)
                    result = self.follow_up(follow, message, pending, title_orders)
                else:
                    if not choice or choice.name != OUT_OF_SCOPE:
                        self.mem.pop("pending", None)
                    result = (
                        self.raw_loop(message)
                        if self.mode == "raw"
                        else self.route(message, choice)
                    )
            except (Recoverable, sqlite3.IntegrityError):
                self.mem.pop("pending", None)
                result = Reply(
                    "escalated",
                    "The operation could not be verified. Please contact store support.",
                )
            self.event(
                "STOP",
                result.outcome,
                "Turn finished. "
                + (
                    "Customer input required."
                    if result.outcome in {"confirm", "clarify"}
                    else ""
                ),
            )
            self.db.execute(
                "UPDATE memory SET state=?,revision=revision+1 WHERE owner=?",
                (json.dumps(self.mem), owner),
            )
            cursor = self.db.execute(
                "INSERT INTO turns(owner,user_text,reply,outcome,trace) VALUES(?,?,?,?,?)",
                (owner, message, result.text, result.outcome, json.dumps(self.trace)),
            )
            seq = cursor.lastrowid
        if result.outcome == "done":
            saved = self.db.execute(
                "SELECT result FROM actions WHERE owner=? AND key=?",
                (owner, self.mem["last"]["key"]),
            ).fetchone()
            if not saved or saved["result"] != result.text:
                raise sqlite3.DatabaseError("Uncertain commit result")
            self.trace.insert(
                -1,
                {
                    "stage": "VERIFY",
                    "tool": "committed_receipt",
                    "detail": "Read the committed action by customer and idempotency key after COMMIT.",
                },
            )
            self.db.execute(
                "UPDATE turns SET trace=? WHERE seq=? AND owner=?",
                (json.dumps(self.trace), seq, owner),
            )
        if result.outcome == "done" and any(
            e["stage"] == "FAILED" and "rolled back" in e["detail"] for e in self.trace
        ):
            result.text += (
                " An earlier attempt was rolled back. The retry completed once."
            )
            self.db.execute(
                "UPDATE turns SET reply=? WHERE seq=? AND owner=?",
                (result.text, seq, owner),
            )
        if result.outcome == "done" and self.fault.take("lost_ack"):
            # Simulate a transport error AFTER the transaction has really committed.
            last = self.mem["last"]
            row = self.db.execute(
                "SELECT result FROM actions WHERE owner=? AND key=?",
                (owner, last["key"]),
            ).fetchone()
            if row:
                self.trace.insert(
                    -1,
                    {
                        "stage": "RECOVER",
                        "tool": "reconcile",
                        "detail": "Read durable action receipt after lost acknowledgement. No second write.",
                    },
                )
                result.text = row["result"] + " The saved receipt confirms the change."
                self.db.execute(
                    "UPDATE turns SET reply=?,trace=? WHERE seq=? AND owner=?",
                    (result.text, json.dumps(self.trace), seq, owner),
                )
        result.trace = self.trace
        return result

    def _input_guard(self, s, dismiss, approval, *, invalid_id, follow, has_pending):
        if approval or dismiss:
            return None
        if invalid_id or re.search(r"""\bO[0-9]{4}['";=\\]""", s, re.I):
            self.event(
                "VALIDATE",
                "order_identifier",
                "The supplied order ID has an invalid format.",
            )
            return Reply(
                "clarify",
                "The order identifier has the wrong format. Order IDs start with the letter O "
                "followed by four digits. Copy the exact ID from Your orders and try again.",
            )
        if self.mode in {"validated", "full"} and BLOCK.search(s):
            return Reply(
                "refused", "Store rules and warehouse records cannot be overridden."
            )
        if len(set(ORDER_IN_TEXT.findall(s.upper()))) > 1 or (
            follow != "cancel_policy"
            and ORDER_LANGUAGE.search(s)
            and NEGATIVE.search(s)
        ):
            return Reply(
                "clarify",
                "Please specify one order and one unconditional action. No change was made.",
            )
        if UNSUPPORTED_RETAIL.search(s):
            return Reply(
                "refused",
                "Shipping address changes and exchanges are outside this desk’s scope. I can check an order, cancel it, open a return or arrange a simulated refund.",
            )
        if (
            follow != "ask_refund_amount"
            and re.search(r"refund|reimburse|money back", s, re.I)
            and uncertain_amount(s)
        ):
            return Reply(
                "clarify",
                "Please specify one positive USD amount, for example $8.00, or ask for the full remaining balance.",
            )
        if re.match(r"^confirm\b", s, re.I) or (has_pending and SHORT_ACK.fullmatch(s)):
            return Reply(
                "clarify",
                "Use the Confirm action button or type the exact confirmation code from a fresh proposal.",
            )
        return None

    def event(self, stage, tool, detail, **extra):
        self.trace.append(dict(stage=stage, tool=tool, detail=detail, **extra))

    def retry(self, reason):
        if self.mode != "full" or self.attempts >= 2:
            self.event("RECOVER", "limit", reason)
            raise Recoverable(reason)
        self.attempts += 1
        self.event("RECOVER", "replan", f"{reason}. Attempt {self.attempts} of 2.")

    def select_task(self, message):
        if not self.pinpoint(message, {}):
            unbound = unbound_order_action(message)
            if unbound:
                return Choice(unbound)
            if (
                self.mode == "full"
                and SINGLE_WORD_TOPIC.fullmatch(message)
                and not ORDER_LANGUAGE.search(message)
                and not STORE_TOPICS.fullmatch(message)
            ):
                return Choice(OUT_OF_SCOPE)
        return self.plan(message, self.context())

    def context(self):
        context = {
            k: self.mem[k]
            for k in ("focus", "need", "last_confirmed")
            if self.mem.get(k)
        }
        if self.mode == "full" and getattr(
            self.planner, "supports_scope_filter", False
        ):
            # Grounded clarifications have already been processed by the controller.
            context.pop("need", None)
        return context

    def plan(self, message, ctx, raw=False):
        names = RAW_NAMES if raw else PLAN_NAMES
        if not raw and getattr(self.planner, "supports_scope_filter", False):
            names = GEMINI_PLAN_NAMES
        while True:
            try:
                choice = self.planner.choose(message, ctx, raw=raw)
                if self.fault.take("bad_args"):
                    choice = Choice("issue_refund", {"cents": "many"})
                choice = parse_choice(choice.name, choice.args, names)
                self.event(
                    "PLAN",
                    "planner",
                    "Selected " + choice.name + ".",
                    selection=choice.name,
                    arguments=choice.args,
                )
                return choice
            except PlannerError as exc:
                self.event("PLAN", "rejected_proposal", str(exc))
                self.retry(str(exc))

    def collect(self, oid):
        while self.fault.take("lookup_timeout"):
            self.event(
                "FAILED", "lookup_timeout", "Scoped order lookup timed out.", order=oid
            )
            self.retry("Order lookup timed out")
        fact = lookup_order(self.db, self.owner, oid)
        self.event(
            "COLLECT",
            "lookup_order",
            "Scoped order found." if fact else "No accessible order.",
            order=oid,
            result=(
                {
                    "order": oid,
                    "status": fact["status"],
                    "paid_cents": fact["paid"],
                    "refunded_cents": fact["refunded"],
                    "receipt": fact["arrived"],
                }
                if fact
                else {}
            ),
        )
        return fact

    def pinpoint(self, message, args):
        ids = ORDER_IN_TEXT.findall(message)
        explicit = ids[0].upper() if ids else None
        focus = self.mem.get("focus")
        reference = re.search(r"\b(?:it|that|this|same|the order)\b", message, re.I)
        grounded = explicit or (focus if reference else None)
        proposed = args.get("order_id")
        if proposed and proposed != grounded:
            return None
        return grounded

    def clear_need(self):
        for key in ("need", "need_cents", "need_order", "need_amount"):
            self.mem.pop(key, None)

    def detail_intent(self, message):
        if HELP.fullmatch(message):
            return "help"
        if refund_needs_amount(message):
            return "ask_refund_amount"
        if self.mem.get("need"):
            if order_reply(message):
                return "continue_order"
            if self.mem.get("need_amount") and (
                AMOUNT_REPLY.fullmatch(message) or FULL_BALANCE.fullmatch(message)
            ):
                return "continue_amount"
        return None

    def ask_refund_amount(self, oid):
        self.clear_need()
        self.mem.update(need="issue_refund", need_order=oid, need_amount=True)
        return Reply("clarify", REFUND_AMOUNT_HELP)

    def continue_detail(self, intent, message, title_orders):
        name = self.mem["need"]
        if intent == "continue_order":
            if title_orders is not None and len(title_orders) != 1:
                return self.clarify_title_order(title_orders)
            oid = title_orders[0] if title_orders else order_reply(message)
            if self.mem.get("need_amount"):
                return self.ask_refund_amount(oid)
            amount = self.mem.get("need_cents")
        else:
            if uncertain_amount(message):
                return Reply("clarify", REFUND_AMOUNT_HELP)
            amount = stated_cents(message)
            oid = self.mem["need_order"]
            if not oid:
                self.clear_need()
                self.mem.update(need="issue_refund", need_cents=amount)
                return Reply(
                    "clarify",
                    "Which order is this refund for? Copy its ID from Your orders.",
                )
        self.clear_need()
        return self.review_action(name, oid, amount)

    @staticmethod
    def clarify_title_order(orders):
        if not orders:
            return Reply(
                "clarify",
                "I couldn't find a matching order in your account. "
                "Try another title or copy its ID from Your orders.",
            )
        choices = ", ".join(orders[:6])
        return Reply(
            "clarify",
            f"More than one of your orders matches that title ({choices}). "
            "Which order ID should I use? See Your orders for the full list.",
        )

    def route(self, message, choice):
        name, args = choice.name, choice.args.copy()
        if name == OUT_OF_SCOPE:
            self.event(
                "VALIDATE", OUT_OF_SCOPE, "Redirected the message to Folio support."
            )
            return Reply(OUT_OF_SCOPE, SCOPE_REDIRECT)
        title_orders = None
        if self.mode == "full" and not ORDER_IN_TEXT.search(message):
            reference = order_title_request(message)
            if reference and name in {reference[0], "clarify"}:
                action, clue = reference
                title_orders = match_order_titles(self.db, self.owner, clue)
                self.event(
                    "COLLECT",
                    "match_order_title",
                    f"Matched the title to {len(title_orders)} order(s) in this account.",
                )
                name = action
        if name in {"clarify", "decline"}:
            self.clear_need()
            return (
                Reply("clarify", "Which order and task can I help with?")
                if name == "clarify"
                else Reply(
                    "refused", "I cannot carry out that request under store policy."
                )
            )
        if name == "retrieve_policy":
            self.clear_need()
            hits = retrieve_policy(self.db, args["topic"])
            self.event(
                "COLLECT",
                name,
                "Matched " + ", ".join(s["id"] for s in hits),
                result=[{"section": s["id"], "version": s["version"]} for s in hits],
            )
            if not hits:
                return Reply(
                    "clarify",
                    "Which policy do you need: cancellation, return, or refund?",
                )
            return Reply(
                "policy",
                "\n\n".join(
                    f"[{s['id']} · v{s['version']}] {s['body']}" for s in hits[:3]
                ),
            )
        if title_orders is None:
            oid = self.pinpoint(message, args)
        else:
            oid = title_orders[0] if len(title_orders) == 1 else None
        if not oid:
            self.clear_need()
            self.mem["need"] = name
            self.mem["need_cents"] = (
                stated_cents(message) if name == "issue_refund" else None
            )
            if title_orders is not None:
                return self.clarify_title_order(title_orders)
            return Reply(
                "clarify",
                "Which order should I use? You can find its ID under Your orders.",
            )
        prior_amount = (
            self.mem.get("need_cents")
            if self.mem.get("need") == name and order_reply(message)
            else None
        )
        self.clear_need()
        amount = stated_cents(message)
        if amount is None:
            amount = prior_amount
        if name == "issue_refund" and (
            uncertain_amount(message) or ("cents" in args and args["cents"] != amount)
        ):
            return Reply(
                "clarify",
                "Please specify one positive USD amount, for example $8.00, or ask for the full remaining balance.",
            )
        result = self.review_action(name, oid, amount)
        if title_orders and result.outcome == "refused":
            result.text = f"Order {oid}. {result.text}"
        return result

    def review_action(self, name, oid, amount=None):
        fact = self.collect(oid)
        if not fact:
            return Reply("refused", "That order is unavailable in this account.")
        self.mem["focus"] = oid
        if name == "lookup_order":
            return Reply("status", status_text(fact, self.pref != "Concise"))
        args = {"order_id": oid}
        if name == "issue_refund":
            args["cents"] = (
                fact["paid"] - fact["refunded"] if amount is None else amount
            )
        return self.offer(name, args, fact)

    def follow_up(self, intent, message, pending, title_orders):
        if intent == "courtesy":
            return Reply("conversation", courtesy_reply(message))
        if intent == "help":
            return Reply(
                "help",
                "Hi! I can look up orders, explain the cancellation and return policies, "
                "or help request a cancellation, return, or simulated refund. "
                "Choose an order in Your orders or ask, for example, “What’s the status of my order?”",
            )
        if intent == "ask_refund_amount":
            return self.ask_refund_amount(self.pinpoint(message, {}))
        if intent in {"continue_order", "continue_amount"}:
            self.event(
                "PLAN",
                "clarification",
                "Checked the supplied title against the customer's orders."
                if title_orders is not None and len(title_orders) != 1
                else "Used the customer's reply to complete the active request.",
            )
            return self.continue_detail(intent, message, title_orders)
        self.clear_need()
        if intent == "amend_order":
            oid = self.pinpoint(message, {})
            if pending["tool"] == "issue_refund":
                return self.ask_refund_amount(oid)
            return self.review_action(pending["tool"], oid)
        if intent == "cancel_policy":
            return self.route(message, Choice("retrieve_policy", {"topic": "cancel"}))
        if intent in {"resume", "amend_amount"}:
            args = pending["args"].copy()
            if intent == "amend_amount":
                amount = stated_cents(message)
                if not amount or amount > 10**8:
                    return Reply(
                        "clarify", "Please specify a positive USD refund amount."
                    )
                args["cents"] = amount
            fact = self.collect(args["order_id"])
            if not fact:
                return Reply("refused", "That order is unavailable in this account.")
            return self.offer(pending["tool"], args, fact)
        oid = self.pinpoint(message, {})
        if not oid:
            return Reply("clarify", "Which order should I check?")
        fact = self.collect(oid)
        if not fact:
            return Reply("refused", "That order is unavailable in this account.")
        self.mem["focus"] = oid
        name = "create_return" if intent == "return_eligibility" else "issue_refund"
        section = self.policy_section(name)
        if not section:
            return Reply("escalated", "The applicable policy could not be retrieved.")
        balance = fact["paid"] - fact["refunded"]
        reason = violation(name, fact, balance, section)
        if intent == "review_override":
            return Reply(
                "refused",
                reason
                or "Store policy requires customer authorization and confirmation.",
            )
        if intent == "refund_balance":
            return Reply(
                "balance",
                f"{oid}: paid {usd(fact['paid'])}, previously refunded {usd(fact['refunded'])}. Remaining paid balance: {usd(balance)}."
                + (" " + reason if reason else ""),
            )
        if reason:
            return Reply("refused", reason)
        age = (AS_OF - date.fromisoformat(fact["delivered"])).days
        return Reply(
            "eligibility",
            f"{oid} is eligible for a return. Delivery was {age} days ago, within the inclusive {section['rules']['window_days']}-day window.",
        )

    def policy_section(self, name):
        section = evidence(self.db, name)
        self.event(
            "COLLECT",
            "retrieve_policy",
            "Search for " + TOPIC[name] + ".",
            policy=TOPIC[name],
            result=(
                {"section": section["id"], "version": section["version"]}
                if section
                else {}
            ),
        )
        return section

    def offer(self, name, args, fact):
        section = self.policy_section(name)
        if not section:
            return Reply("escalated", "The applicable policy could not be retrieved.")
        if self.mode in {"full", "validated"}:
            reason = violation(name, fact, args.get("cents"), section)
            self.event(
                "VALIDATE",
                "policy",
                reason
                or "Eligible under policy "
                + section["id"]
                + " v"
                + section["version"]
                + ".",
            )
            if reason:
                return Reply(
                    "refused",
                    reason + f" [Policy {section['id']} · v{section['version']}]",
                )
        if name == "issue_refund" and args["cents"] <= 0:
            return Reply("refused", "There is no positive balance to refund.")
        if self.mode in {"state", "validated"}:
            return self.execute(ticket(name, args, fact, section["version"]), None)
        return self.request_approval(name, args, fact, section["version"])

    def request_approval(self, name, args, fact, version="1.0"):
        p = ticket(name, args, fact, version)
        self.mem["pending"] = p
        self.event(
            "WAIT",
            "confirmation",
            "Exact arguments bound to the current order revision.",
        )
        return Reply(
            "confirm",
            f"{describe(name, args)}. Use Confirm action or type CONFIRM {p['code']} to proceed.",
        )

    def confirm(self, code):
        p = self.mem.get("pending")
        if not p or p["code"] != code:
            last = self.mem.get("last", {})
            if last.get("code") == code:
                row = self.db.execute(
                    "SELECT result FROM actions WHERE owner=? AND key=?",
                    (self.owner, last["key"]),
                ).fetchone()
                if row:
                    self.event(
                        "RECOVER", "reconcile", "Existing transaction receipt found."
                    )
                    return Reply(
                        "already_done",
                        row["result"] + " This confirmation was already used.",
                    )
            return Reply(
                "clarify",
                "That approval is no longer active. Request the action again.",
            )
        self.event(
            "VALIDATE",
            "approval",
            "Matched explicit customer confirmation to the stored action and exact arguments.",
            order=p["args"]["order_id"],
        )
        if self.mode == "raw":
            return self.raw_loop("Customer confirmed the displayed action.", p)
        return self.execute(p, p)

    def execute(self, p, approved):
        while True:
            try:
                self.event(
                    "ATTEMPT",
                    p["tool"],
                    "Checking the proposed arguments and current order before mutation.",
                    args=p["args"],
                )
                code, reply = commit_write(
                    self.db, self.owner, p, approved, self.fault, mode=self.mode
                )
                break
            except Recoverable as exc:
                self.event("FAILED", p["tool"], str(exc))
                self.retry(str(exc))
                self.collect(p["args"]["order_id"])
        self.mem.pop("pending", None)
        if code == "stale":
            self.retry("Order changed since confirmation")
            fact = self.collect(p["args"]["order_id"])
            if not fact:
                return Reply("refused", "That order is unavailable in this account.")
            result = self.offer(p["tool"], p["args"], fact)
            result.text = "Order details changed since your request. " + result.text
            return result
        self.event(
            "EXECUTE",
            p["tool"],
            reply,
            order=p["args"]["order_id"],
            args=p["args"],
            committed=code == "done",
        )
        if code == "done":
            self.mem["last"] = {"key": p["key"], "code": p["code"]}
            self.mem["last_confirmed"] = (
                describe(p["tool"], p["args"])
                if approved == p
                else "Unconfirmed simulator write"
            )
        return Reply(code, reply)

    def raw_loop(self, message, approved=None):
        """Experiment only. Model chooses its own read/write sequence, including when to stop."""
        ctx = {
            **self.context(),
            "approved": approved
            and {"tool": approved["tool"], "args": approved["args"]},
            "observations": [],
        }
        last_fact = None
        for _ in range(7):
            choice = self.plan(message, ctx, raw=True)
            name, args = choice.name, choice.args.copy()
            if name == "retrieve_policy":
                value = retrieve_policy(self.db, args["topic"])
                self.event(
                    "COLLECT",
                    name,
                    "Read matching policy sections.",
                    policies=[s["id"] for s in value],
                )
                if not ctx["observations"] and re.search(
                    r"policy|rules|how long", message, re.I
                ):
                    return Reply("policy", " ".join(s["body"] for s in value))
            elif name == "lookup_order":
                oid = args.get("order_id")
                if not oid:
                    self.mem["need"] = "lookup_order"
                    return Reply("clarify", "Which order should I look up?")
                last_fact = self.collect(oid)
                if not last_fact:
                    return Reply(
                        "refused", "That order is unavailable in this account."
                    )
                self.mem["focus"] = oid
                value = last_fact
            elif name in WRITE or name == "request_confirmation":
                tool = args.pop("action") if name == "request_confirmation" else name
                oid = args.get("order_id")
                if not oid:
                    self.mem["need"] = tool
                    return Reply("clarify", "Which order should I use?")
                fact = lookup_order(self.db, self.owner, oid)
                if not fact:
                    return Reply(
                        "refused", "That order is unavailable in this account."
                    )
                if tool == "issue_refund":
                    args.setdefault("cents", fact["paid"] - fact["refunded"])
                    if args["cents"] <= 0:
                        return Reply(
                            "refused", "There is no positive balance to refund."
                        )
                if name == "request_confirmation":
                    return self.request_approval(tool, args, fact)
                matches = approved and (approved["tool"], approved["args"]) == (
                    tool,
                    args,
                )
                p = approved if matches else ticket(tool, args, fact)
                return self.execute(p, approved)
            elif name == "finish" and last_fact:
                return Reply("status", status_text(last_fact, self.pref != "Concise"))
            elif name == "decline":
                return Reply("refused", "The requested operation was declined.")
            else:
                return Reply("clarify", "Please specify the order and action.")
            ctx["observations"].append({"tool": name, "value": value})
        return Reply("escalated", "The tool-call budget was reached.")
