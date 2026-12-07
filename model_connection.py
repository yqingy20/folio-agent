"""Session-scoped Streamlit sign-in and a read-only hosted capability check."""

import os
import secrets

import streamlit as st
from gemini_connection import GeminiFlash
from openrouter_login import SignIns
from retail.planner import Choice, Offline, OpenRouter, PlannerError


@st.cache_resource(show_spinner=False)
def sign_ins():
    return SignIns()


def handle_callback():
    query = st.query_params
    if not ("code" in query or "error" in query):
        return
    state, code = query.get("state", ""), query.get("code", "")
    denied = "error" in query
    query.clear()
    st.title("OpenRouter sign-in")
    if denied:
        st.info("Sign-in was cancelled. You can return to your Folio tab.")
    elif sign_ins().complete(state, code) == "ready":
        st.success(
            "Authorization received. Return to the Folio tab where you started to see the connection check."
        )
    else:
        st.warning(
            "This sign-in could not be completed. Return to the original Folio tab and start a new sign-in."
        )
    st.stop()


@st.fragment(run_every=3)
def sign_in_panel():
    session = st.session_state
    if "login_owner" not in session:
        session.login_owner = secrets.token_urlsafe(32)
    if "login_link" in session:
        state, link = session.login_link
        status, result = sign_ins().collect(state, session.login_owner)
        if status == "ready":
            session.folio_api_key = result
            session.verify_model = True
            del session.login_link
            st.rerun()
        if status in {"expired", "error"}:
            del session.login_link
            if status == "error":
                st.warning(result)
    if "login_link" not in session:
        try:
            session.login_link = sign_ins().start(session.login_owner, st.context.url)
        except ValueError:
            st.caption(
                "Open this desk at localhost to connect your OpenRouter account."
            )
            return
    st.link_button("Connect with OpenRouter", session.login_link[1], type="primary")
    st.caption(
        "Opens OpenRouter in a new tab. After approval, return here to test a free model."
    )


def verify(planner):
    """Exercise the same typed-function path as a chat turn, without a database write."""
    choice = planner.choose(
        "Look up the order status for O1001 using lookup_order.", {}
    )
    if choice != Choice("lookup_order", {"order_id": "O1001"}):
        raise PlannerError(
            "The model answered but did not return the expected lookup. Try the check again."
        )
    return ", ".join(sorted(planner.served_models)) or planner.model


def hosted_planner():
    provider = os.getenv("FOLIO_LLM_PROVIDER", "openrouter")
    if provider == "gemini":
        return GeminiFlash()
    if provider == "openrouter":
        return OpenRouter(free_fallbacks=True)
    raise ValueError("Unknown hosted model provider.")


def select_planner():
    session = st.session_state
    browser_key = session.get("folio_api_key")
    if not browser_key and not os.getenv("OPENROUTER_API_KEY"):
        st.caption("Planner · Offline rehearsal")
        sign_in_panel()
        return Offline()

    if not browser_key:
        with st.expander("Use a different OpenRouter key"):
            sign_in_panel()

    mode = st.selectbox("Planner", ["OpenRouter LLM", "Offline rehearsal"])
    planner = (
        OpenRouter(model="openrouter/free", api_key=browser_key, free_fallbacks=True)
        if browser_key
        else OpenRouter(free_fallbacks=True)
    )
    if mode == "OpenRouter LLM":
        if session.pop("verify_model", False) or st.button("Test model connection"):
            try:
                with st.spinner("Checking the model with a sample order lookup…"):
                    session.verified_model = verify(planner)
                session.pop("verify_error", None)
                print("Folio: hosted order lookup verified.", flush=True)
            except PlannerError as exc:
                session.pop("verified_model", None)
                session.verify_error = str(exc)
        if session.get("verified_model"):
            st.success("Tool call verified · " + session.verified_model)
        elif session.get("verify_error"):
            st.warning("Model check pending. " + session.verify_error)
    if browser_key and st.button("Disconnect OpenRouter"):
        for field in ("folio_api_key", "verified_model", "verify_error"):
            session.pop(field, None)
        st.rerun()
    return planner if mode == "OpenRouter LLM" else Offline()
