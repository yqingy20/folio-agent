from contextlib import closing

from streamlit.testing.v1 import AppTest

from retail.access import access_tables, issue_login
from retail.planner import Offline, OpenRouter
from retail.store import ROOT, connect, initialize


def test_order_check_shows_the_result_in_conversation(tmp_path, monkeypatch):
    path = tmp_path / "orders.sqlite"
    monkeypatch.setenv("FOLIO_MODE", "public")
    monkeypatch.setenv("FOLIO_DB", str(path))
    monkeypatch.setenv("FOLIO_LLM_PROVIDER", "openrouter")
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.setattr(OpenRouter, "choose", Offline.choose)
    with closing(connect(path)) as db:
        initialize(db)
        access_tables(db)
        code = issue_login(db, "C001")

    app = AppTest.from_file(str(ROOT / "app.py"), default_timeout=20).run()
    app.text_input[0].set_value(code)
    app.button[0].click().run()
    app.session_state["folio_tabs_C001"] = "Your orders"
    app.run()
    app.button(key="ordO1004").click().run()

    assert not app.exception
    assert app.session_state["folio_tabs_C001"] == "Conversation"
    assert any("O1004 is delivered" in text.value for text in app.text)
    assert any("Project Gutenberg work 1661" == text.value for text in app.caption)
    with closing(connect(path)) as db:
        assert db.execute("SELECT count(*) FROM actions").fetchone()[0] == 0
        assert (
            db.execute(
                "SELECT outcome FROM turns ORDER BY seq DESC LIMIT 1"
            ).fetchone()[0]
            == "status"
        )
