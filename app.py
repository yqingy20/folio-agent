"""Folio Books customer service desk. Launch with python -m streamlit run app.py."""

import json
import os
import sqlite3
from pathlib import Path
import streamlit as st
from retail.access import access_tables, login_owner
from retail.agent import Agent
from demo_operator import take_timeout
from model_connection import handle_callback, hosted_planner, select_planner
from retail.store import ROOT, AS_OF, connect, initialize, lookup_order
from retail.tools import Fault, describe, usd

st.set_page_config(
    page_title="Folio Books · Service desk", page_icon="📖", layout="wide"
)
STYLE = """
<style>
:root { --folio-ink:#172f2b; --folio-accent:#176454; --folio-line:#d4ddd6;
        --folio-paper:#fffefa; }
.stMainBlockContainer {max-width:1320px; padding-top:3.35rem;}
h1,h2,h3 {font-family:Georgia,'Times New Roman',serif!important; letter-spacing:-.025em;}
h1 {font-size:clamp(2.25rem,5vw,3.15rem)!important; font-weight:500!important;}
h3 {font-size:1.42rem!important;}
[data-testid="stSidebar"] {border-right:1px solid var(--folio-line);}
.folio-brand {font:600 1.7rem/1.4 Georgia,serif; color:#164f43;
  border-bottom:1px solid var(--folio-line); padding-bottom:.8rem;}
.st-key-folio_signin {width:min(100%,31rem)!important; margin:clamp(1rem,8vh,5rem) auto 0;}
.stApp:has(.st-key-folio_signin) :is([data-testid="stSidebar"],[data-testid="stExpandSidebarButton"]) {display:none;}
.st-key-folio_signin h1 {font-size:clamp(2.1rem,5vw,2.9rem)!important;}
.st-key-folio_signin [data-testid="stForm"] {background:var(--folio-paper); border-radius:14px;}
.stButton button, .stFormSubmitButton button, [role="tab"] {min-height:44px;}
.stApp button:focus-visible, .stApp a:focus-visible, .stApp [role="tab"]:focus-visible {
  outline:2px solid var(--folio-accent); outline-offset:3px;}
.stApp ::selection {color:var(--folio-ink); background:#c7e2d3;}
.stApp textarea, .stApp input {caret-color:var(--folio-accent);}
[data-testid="stChatMessage"] {background:transparent; border-radius:12px; padding:.66rem .8rem;}
[data-testid="stChatMessage"] [data-testid="stIconMaterial"] {color:#164f43;}
.st-key-folio_messages pre, .st-key-folio_trace pre {white-space:pre-wrap; overflow-wrap:anywhere;}
.st-key-folio_activity [data-testid="stVerticalBlockBorderWrapper"] {border-radius:14px;}
.st-key-folio_trace {margin-top:.15rem;}
[class*="st-key-folio_trace_event_"] {padding:.27rem 0 .45rem; border-bottom:1px solid var(--folio-line);}
[class*="st-key-folio_trace_event_"]:last-child {border-bottom:0;}
[class*="st-key-folio_trace_event_"] code {color:#125346; overflow-wrap:anywhere;}
.st-key-folio_orders {font-variant-numeric:tabular-nums;}
[class*="st-key-folio_order_card_"] h3 {padding-top:0; line-height:1.2;}
@media (max-width:760px) {
  .stMainBlockContainer {padding-top:3.5rem;}
  .st-key-folio_signin {margin-top:1rem;}
  [data-testid="stHorizontalBlock"] {flex-wrap:wrap!important;}
  [data-testid="stHorizontalBlock"] > [data-testid="stColumn"] {flex:1 1 100%!important; min-width:0!important;}
}
</style>
"""

ACTIVITY = {
    "confirm": ("Awaiting confirmation", "orange"),
    "status": ("Order checked", "green"),
    "eligibility": ("Return eligibility checked", "green"),
    "balance": ("Refundable balance checked", "green"),
    "done": ("Change recorded", "green"),
    "refused": ("Policy refusal", "orange"),
    "escalated": ("Support needed", "red"),
    "clarify": ("Needs details", "blue"),
    "help": ("How I can help", "gray"),
    "conversation": ("Conversation reply", "gray"),
    "out_of_scope": ("Outside Folio support", "gray"),
    "already_done": ("Receipt verified", "green"),
    "dismissed": ("Request closed", "gray"),
    "policy": ("Policy retrieved", "green"),
}


def main(db):
    st.html(STYLE)
    st.sidebar.markdown(
        '<div class="folio-brand">Folio Books</div>', unsafe_allow_html=True
    )
    if hosted:
        access_tables(db)
        owner = login_owner(db, st.session_state.get("customer_credential"))
        if not owner:
            with st.container(key="folio_signin"):
                st.title("Folio customer sign-in", anchor=False)
                st.write(
                    "Use your demo access code to open your orders and conversation."
                )
                with st.form("sign-in", clear_on_submit=True):
                    code = st.text_input("Customer access code", type="password")
                    if st.form_submit_button(
                        "Open my orders", type="primary", width="stretch"
                    ):
                        if login_owner(db, code.strip()):
                            st.session_state.customer_credential = code.strip()
                            st.rerun()
                        st.error(
                            "This access code is unavailable. Check it and try again."
                        )
            return
        st.sidebar.write("Signed in · " + owner)
        if st.sidebar.button("Sign out"):
            st.session_state.clear()
            st.rerun()
    else:
        owners = [r[0] for r in db.execute("SELECT id FROM customers ORDER BY id")]
        owner = st.sidebar.selectbox("Simulated customer", owners)
        st.sidebar.caption(
            "Switch profiles to explore a separate customer's orders and conversation."
        )
    pref = db.execute(
        "SELECT preference FROM customers WHERE id=?", (owner,)
    ).fetchone()[0]
    selected = st.sidebar.radio(
        "Status reply length",
        ["Standard", "Concise"],
        index=int(pref == "Concise"),
        key="pref_" + owner,
    )
    if pref != selected:
        db.execute("UPDATE customers SET preference=? WHERE id=?", (selected, owner))
    if hosted:
        planner = public_planner
        inject = False
        st.sidebar.caption("Live LLM · " + planner.model)
    else:
        with st.sidebar:
            planner = select_planner()
        with st.sidebar.expander("Demo controls"):
            st.caption(
                f"Store clock · {AS_OF.isoformat()}\n\nAll orders and payments are simulated."
            )
            inject = st.checkbox(
                "Interrupt the next lookup once", key="inject", value=False
            )
    agent = Agent(db, planner)
    displayed_key = st.session_state.get("displayed_" + owner)
    mem, _ = agent.memory(owner)
    orders = [
        lookup_order(db, owner, r[0])
        for r in db.execute("SELECT id FROM orders WHERE owner=? ORDER BY id", (owner,))
    ]
    history = list(
        reversed(
            db.execute(
                "SELECT * FROM turns WHERE owner=? ORDER BY seq DESC LIMIT 12", (owner,)
            ).fetchall()
        )
    )
    latest = history[-1] if history else None

    st.title("Order desk", anchor=False)
    message = st.session_state.pop("storage_failure", None)
    if message:
        st.error(message)
    st.write("Track a shipment, cancel an order, or request a return or refund.")
    tabs_key = "folio_tabs_" + owner
    if st.session_state.pop("show_conversation", False):
        st.session_state[tabs_key] = "Conversation"
    chat_tab, orders_tab = st.tabs(
        ["Conversation", "Your orders"], key=tabs_key, on_change="rerun"
    )

    def submit(msg):
        interrupted = inject or (hosted and take_timeout(db, owner))
        fault = Fault("lookup_timeout", 1) if interrupted else Fault()
        with st.status("Working on your request…", expanded=True) as box:
            box.write("Checking your request and the latest order records.")
            original = agent.event

            def show(stage, tool, detail, **extra):
                if tool == "planner" and getattr(planner, "last_model_version", None):
                    extra["model_version"] = planner.last_model_version
                original(stage, tool, detail, **extra)
                if stage in {
                    "COLLECT",
                    "VALIDATE",
                    "RECOVER",
                    "EXECUTE",
                    "ATTEMPT",
                    "VERIFY",
                    "FAILED",
                }:
                    box.write(f"{stage.title()} · {detail}")

            agent.event = show
            reply = agent.turn(owner, msg, fault, displayed_key=displayed_key)
            if any(e["tool"] == "database_error" for e in reply.trace):
                st.session_state.storage_failure = reply.text
            if inject and fault.remaining == 0:
                st.session_state["consumed_fault"] = True
        st.session_state.show_conversation = True
        st.rerun()

    with chat_tab:
        left, right = st.columns([1.65, 1], gap="medium")
        with left:
            st.subheader("Conversation", anchor=False)
            if not history:
                st.write("What can I help you with?")
                suggestions = []
                if orders:
                    oid = orders[0]["id"]
                    suggestions.append((f"Track order {oid}", f"Track {oid}"))
                delivered = next(
                    (f for f in orders if f["delivered"] and not f["opened"]), None
                )
                if delivered:
                    oid = delivered["id"]
                    suggestions.append(
                        (f"Check return eligibility for {oid}", f"Can I return {oid}?")
                    )
                receipt = next((f for f in orders if f["arrived"]), None)
                if receipt:
                    oid = receipt["id"]
                    suggestions.append(
                        (
                            f"Check refundable balance for {oid}",
                            f"What is the refundable balance for {oid}?",
                        )
                    )
                for label, msg in suggestions:
                    if st.button(label, key="start" + msg):
                        submit(msg)
            if history:
                with st.container(
                    height=392,
                    border=False,
                    autoscroll=True,
                    key="folio_messages",
                    gap="small",
                ):
                    for row in history:
                        with st.chat_message("user", avatar=":material/person:"):
                            st.text(row["user_text"])
                        with st.chat_message(
                            "assistant", avatar=":material/support_agent:"
                        ):
                            st.text(row["reply"])
            pending = mem.get("pending")
            if pending:
                with st.container(border=True):
                    st.markdown("**Review your change**")
                    st.write(describe(pending["tool"], pending["args"]))
                    a, b = st.columns(2)
                    if a.button(
                        "Confirm action", type="primary", key="ok" + pending["key"]
                    ):
                        submit("CONFIRM " + pending["code"])
                    if b.button("Dismiss request"):
                        submit("dismiss")
            st.session_state["displayed_" + owner] = pending["key"] if pending else None
            typed = st.chat_input(
                "Ask about an order…", max_chars=600, key="message_" + owner
            )
            if typed:
                submit(typed)
        with right:
            st.subheader("Request activity", anchor=False)
            with st.container(border=True, key="folio_activity", gap="small"):
                status, color = ACTIVITY.get(
                    latest["outcome"] if latest else None,
                    ("Ready for a request", "gray"),
                )
                st.badge(status, color=color)
                st.caption("Current planner · " + planner.model)
                if latest:
                    events = json.loads(latest["trace"])
                    plan = next(
                        (e.get("selection") for e in events if e.get("selection")), None
                    )
                    if plan:
                        st.caption("Proposed task · " + plan)
                    version = next(
                        (e["model_version"] for e in events if e.get("model_version")),
                        None,
                    )
                    if version:
                        st.caption("Model response · " + version)
                    with st.container(key="folio_trace", gap="small"):
                        for i, ev in enumerate(events):
                            with st.container(key=f"folio_trace_event_{i}", gap=None):
                                st.markdown(
                                    f"**{ev['stage'].title()}** · `{ev['tool']}`"
                                )
                                st.text(ev["detail"])
                                if ev.get("result"):
                                    st.json(ev["result"], expanded=False)
                else:
                    st.write(
                        "Your plan, tool calls and policy decisions will appear here as the request progresses."
                    )
            if mem.get("focus") or mem.get("need") or mem.get("last_confirmed"):
                with st.expander("Conversation memory"):
                    st.text("Order in focus · " + mem.get("focus", "None"))
                    st.text("Unresolved task · " + str(mem.get("need") or "None"))
                    st.text(
                        "Last approved change · " + mem.get("last_confirmed", "None")
                    )
    with orders_tab:
        st.subheader("Your orders", anchor=False)
        if not orders:
            st.info("There are no orders for this account.")
        with st.container(key="folio_orders"):
            for offset in range(0, len(orders), 2):
                columns = st.columns(2, gap="medium")
                for column, fact in zip(columns, orders[offset : offset + 2]):
                    with (
                        column,
                        st.container(
                            border=True,
                            key="folio_order_card_" + fact["id"],
                            gap="small",
                        ),
                    ):
                        st.caption(f"{fact['id']} · {fact['edition'].capitalize()}")
                        status = fact["status"]
                        color = {
                            "delivered": "green",
                            "shipped": "blue",
                            "cancelled": "gray",
                        }.get(status, "orange")
                        st.badge(status.capitalize(), color=color)
                        st.subheader(fact["title"], anchor=False)
                        st.text(fact["author"])
                        paid = usd(fact["paid"]).replace("$", r"\$")
                        refunded = usd(fact["refunded"]).replace("$", r"\$")
                        st.caption(f"Paid {paid} · Refunded {refunded}")
                        if fact["opened"]:
                            receipt_label = (
                                "Warehouse received " + fact["arrived"]
                                if fact["arrived"]
                                else "Awaiting warehouse receipt"
                            )
                            st.caption(
                                f"Return opened {fact['opened']} · {receipt_label}"
                            )
                        elif fact["delivered"]:
                            st.caption("Delivered " + fact["delivered"])
                        with st.popover(
                            "Catalogue record",
                            type="tertiary",
                            key="catalogue_" + fact["id"],
                        ):
                            st.caption(f"Project Gutenberg work {fact['book']}")
                            st.text(fact["title"])
                            st.text(fact["author"])
                            st.write(
                                "This book's title and author were imported from "
                                "Project Gutenberg's public RDF catalogue."
                            )
                            st.link_button(
                                "Open original source",
                                f"https://www.gutenberg.org/ebooks/{fact['book']}",
                            )
                        if st.button("Check " + fact["id"], key="ord" + fact["id"]):
                            submit("Track " + fact["id"])


hosted = os.getenv("FOLIO_MODE") == "public" or st.get_option("server.address") not in {
    "localhost",
    "127.0.0.1",
    "::1",
}
if hosted:
    try:
        public_planner = hosted_planner()
        if not Path(os.getenv("FOLIO_DB", "")).is_absolute():
            raise ValueError("Hosted database path must be absolute.")
    except ValueError:
        st.error(
            "The operator must configure the hosted model and persistent database before sign-in."
        )
        st.stop()
else:
    handle_callback()

if st.session_state.pop("consumed_fault", False):
    st.session_state["inject"] = False
path = Path(os.getenv("FOLIO_DB", str(ROOT / "runtime" / "desk.sqlite")))
try:
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = connect(path)
    try:
        initialize(connection)
        main(connection)
    finally:
        connection.close()
except (OSError, ValueError, sqlite3.DatabaseError):
    st.error(
        "The service desk could not access its data. Check the database location and bundled fixtures, then reload."
    )
