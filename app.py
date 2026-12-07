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
.stMainBlockContainer {max-width:1330px;padding-top:2.5rem}
h1,h2,h3 {font-family:Georgia,'Times New Roman',serif!important;letter-spacing:-.025em}
h1 {font-weight:500!important} [data-testid="stSidebar"] {border-right:1px solid #d4ddd6}
.folio-brand {font:600 1.75rem/1.4 Georgia,serif;color:#164f43;border-bottom:2px solid #246451;padding-bottom:.7rem}
.desk-label {font:650 .77rem/1.5 ui-monospace,monospace;letter-spacing:.09em;text-transform:uppercase;color:#426358}
.stButton button {min-height:44px}
[data-testid="stChatMessage"] {border:1px solid #d9e1d9;border-radius:.7rem}
[data-testid="stChatMessage"] p {overflow-wrap:anywhere}
@media(max-width:700px){.stMainBlockContainer{padding-top:4.75rem}h1{font-size:2.1rem!important}}
</style>
"""


def main(db):
    st.markdown(STYLE, unsafe_allow_html=True)
    st.sidebar.markdown(
        '<div class="folio-brand">Folio Books</div>', unsafe_allow_html=True
    )
    if hosted:
        access_tables(db)
        owner = login_owner(db, st.session_state.get("customer_credential"))
        if not owner:
            st.title("Folio customer sign-in")
            st.write(
                "Enter the private access code supplied by your demo operator to open your orders."
            )
            with st.form("sign-in", clear_on_submit=True):
                code = st.text_input("Customer access code", type="password")
                if st.form_submit_button("Open my orders"):
                    if login_owner(db, code.strip()):
                        st.session_state.customer_credential = code.strip()
                        st.rerun()
                    st.error("This access code is unavailable.")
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
    history = db.execute(
        "SELECT * FROM turns WHERE owner=? ORDER BY seq", (owner,)
    ).fetchall()
    latest = history[-1] if history else None

    st.markdown(
        '<div class="desk-label">Customer service</div>', unsafe_allow_html=True
    )
    st.title("Order desk")
    message = st.session_state.pop("storage_failure", None)
    if message:
        st.error(message)
    st.caption("Track a shipment, cancel an order, or arrange a return and refund.")
    chat_tab, orders_tab = st.tabs(["Conversation", "Your orders"])

    def submit(msg):
        interrupted = inject or (hosted and take_timeout(db, owner))
        fault = Fault("lookup_timeout", 1) if interrupted else Fault()
        with st.status("Working on your request…", expanded=True) as box:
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
        st.rerun()

    with chat_tab:
        left, right = st.columns([1.65, 1], gap="large")
        with left:
            st.subheader("Conversation")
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
            for row in history[-12:]:
                with st.chat_message("user"):
                    st.text(row["user_text"])
                with st.chat_message("assistant"):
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
            st.subheader("Request activity")
            with st.container(border=True):
                states = {
                    "confirm": "Awaiting confirmation",
                    "status": "Order checked",
                    "eligibility": "Return eligibility checked",
                    "balance": "Refundable balance checked",
                    "done": "Change recorded",
                    "refused": "Policy refusal",
                    "escalated": "Support needed",
                    "clarify": "Needs details",
                    "help": "How I can help",
                    "conversation": "Conversation reply",
                    "out_of_scope": "Outside Folio support",
                    "already_done": "Receipt verified",
                    "dismissed": "Request closed",
                    "policy": "Policy retrieved",
                }
                st.markdown(
                    "**"
                    + (
                        states.get(latest["outcome"], "Ready")
                        if latest
                        else "Ready for a request"
                    )
                    + "**"
                )
                st.caption("Current planner · " + planner.model)
                if latest:
                    events = json.loads(latest["trace"])
                    plan = next(
                        (e.get("selection") for e in events if e.get("selection")), None
                    )
                    if plan:
                        st.caption("Proposed task · " + plan)
                    for ev in json.loads(latest["trace"]):
                        st.markdown(f"**{ev['stage'].title()}** · `{ev['tool']}`")
                        st.text(ev["detail"])
                        if ev.get("model_version"):
                            st.caption("Model response · " + ev["model_version"])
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
        st.subheader("Your orders")
        for fact in orders:
            with st.container(border=True):
                st.caption(
                    f"{fact['id']} · {fact['status'].upper()} · {fact['edition'].upper()}"
                )
                st.text(fact["title"])
                st.write(
                    f"{fact['author']} · Paid {usd(fact['paid'])} · Refunded {usd(fact['refunded'])}"
                )
                if fact["opened"]:
                    st.caption(
                        "Return opened "
                        + fact["opened"]
                        + " · "
                        + (
                            "Received " + fact["arrived"]
                            if fact["arrived"]
                            else "Awaiting warehouse receipt"
                        )
                    )
                st.link_button(
                    "Catalogue record",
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
