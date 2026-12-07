import base64
import hashlib
import io
import json
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

import pytest
from model_connection import verify
from openrouter_login import SignIns
from retail.planner import Choice, OpenRouter, PlannerError


def test_callback_exchanges_once_and_only_initiator_collects():
    pending = SignIns()
    state, url = pending.start("origin-session", "http://127.0.0.1:8518/")
    query = parse_qs(urlsplit(url).query)
    assert query["callback_url"] == ["http://localhost:8518/"]
    assert query["state"] == [state]
    assert "code_verifier" not in query

    def exchange(req, timeout):
        assert req.full_url == "https://openrouter.ai/api/v1/auth/keys"
        payload = json.loads(req.data)
        assert (
            payload["code"] == "fixture-code"
            and payload["code_challenge_method"] == "S256"
        )
        digest = hashlib.sha256(payload["code_verifier"].encode()).digest()
        assert (
            base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
            == query["code_challenge"][0]
        )
        return io.BytesIO(b'{"key":"fixture-session-key"}')

    with patch("urllib.request.urlopen", side_effect=exchange) as mock:
        assert pending.complete("unknown", "fixture-code") == "invalid"
        assert pending.complete(state, "fixture-code") == "ready"
        assert pending.complete(state, "fixture-code") == "invalid"
        assert mock.call_count == 1
    assert pending.collect(state, "other-session") == ("expired", "")
    assert pending.collect(state, "origin-session") == ("ready", "fixture-session-key")
    assert pending.collect(state, "origin-session") == ("expired", "")


def test_expired_request_and_exchange_errors():
    registry = SignIns()
    with pytest.raises(ValueError):
        registry.start("browser", "http://example.com/")
    with patch("time.monotonic", return_value=1):
        state, _ = registry.start("browser", "http://localhost:8501/")
    with patch("time.monotonic", return_value=2000):
        assert registry.complete(state, "code") == "invalid"
        assert registry.collect(state, "browser") == ("expired", "")
    state, _ = registry.start("browser", "http://localhost:8501/")
    with patch("urllib.request.urlopen", side_effect=TimeoutError()):
        assert registry.complete(state, "code") == "error"
    assert registry.collect(state, "browser")[0] == "error"


def test_session_key_and_capability_check(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "fixture-environment-key")
    client = OpenRouter(api_key="fixture-session-key", model="openrouter/free")
    assert (
        client.key == "fixture-session-key"
        and OpenRouter().key == "fixture-environment-key"
    )
    with patch.object(
        client, "choose", return_value=Choice("lookup_order", {"order_id": "O1001"})
    ):
        assert verify(client) == "openrouter/free"
    with patch.object(
        client, "choose", return_value=Choice("cancel_order", {"order_id": "O1001"})
    ):
        with pytest.raises(PlannerError):
            verify(client)
