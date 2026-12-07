import io
import json
import urllib.error

import pytest
from gemini_connection import DEFAULT_MODEL, GeminiFlash
from model_connection import hosted_planner
from retail.planner import OUT_OF_SCOPE, Choice, PlannerError


def test_gemini_accepts_one_valid_tool_proposal(monkeypatch):
    monkeypatch.setenv("FOLIO_LLM_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    planner = hosted_planner()

    def respond(request, timeout):
        assert request.get_header("X-goog-api-key") == "test-key"
        assert request.full_url.endswith(f"/{DEFAULT_MODEL}:generateContent")
        body = json.loads(request.data)
        assert body["toolConfig"]["functionCallingConfig"]["mode"] == "ANY"
        assert "test-key" not in str(body)
        assert "lookup_order" in [
            item["name"] for item in body["tools"][0]["functionDeclarations"]
        ]
        return io.BytesIO(
            json.dumps(
                {
                    "modelVersion": DEFAULT_MODEL + "-actual",
                    "candidates": [
                        {
                            "content": {
                                "parts": [
                                    {
                                        "functionCall": {
                                            "name": "lookup_order",
                                            "args": {"order_id": "O1002"},
                                        }
                                    }
                                ]
                            }
                        }
                    ],
                }
            ).encode()
        )

    monkeypatch.setattr("urllib.request.urlopen", respond)
    assert planner.choose("Track O1002", {}) == Choice(
        "lookup_order", {"order_id": "O1002"}
    )
    assert planner.last_model_version == DEFAULT_MODEL + "-actual"


def test_gemini_can_flag_off_topic_requests_without_free_text(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")

    def respond(request, timeout):
        body = json.loads(request.data)
        tools = {
            item["name"]: item for item in body["tools"][0]["functionDeclarations"]
        }
        assert tools[OUT_OF_SCOPE]["parametersJsonSchema"]["properties"] == {}
        assert "answer_conversation" not in tools
        parts = [{"functionCall": {"name": OUT_OF_SCOPE, "args": {}}}]
        return io.BytesIO(
            json.dumps({"candidates": [{"content": {"parts": parts}}]}).encode()
        )

    monkeypatch.setattr("urllib.request.urlopen", respond)
    assert GeminiFlash().choose("What is a derivative?", {}) == Choice(OUT_OF_SCOPE)


@pytest.mark.parametrize(
    "proposal",
    [
        [{"functionCall": {"name": "lookup_order", "args": {"order_id": "invalid"}}}],
        [
            {
                "functionCall": {
                    "name": "warehouse_receive",
                    "args": {"order_id": "O1002"},
                }
            }
        ],
        [{"text": "No function selected"}],
        [{"functionCall": {"name": OUT_OF_SCOPE, "args": {"reply": "Extra text"}}}],
    ],
)
def test_gemini_rejects_bad_proposals(monkeypatch, proposal):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    body = {
        "modelVersion": DEFAULT_MODEL,
        "candidates": [{"content": {"parts": proposal}}],
    }
    monkeypatch.setattr(
        "urllib.request.urlopen",
        lambda *_a, **_kw: io.BytesIO(json.dumps(body).encode()),
    )
    planner = GeminiFlash()
    with pytest.raises(PlannerError):
        planner.choose("Track O1002", {})
    assert planner.last_model_version is None


def test_gemini_http_error_excludes_provider_body(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")

    def fail(request, timeout):
        raise urllib.error.HTTPError(
            request.full_url, 429, "quota", {}, io.BytesIO(b"provider diagnostics")
        )

    monkeypatch.setattr("urllib.request.urlopen", fail)
    with pytest.raises(PlannerError, match="^Gemini HTTP 429$"):
        GeminiFlash().choose("Track O1002", {})
