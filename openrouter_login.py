"""OpenRouter PKCE for a local Folio desk. All pending grants live in process memory."""

import base64
import hashlib
import json
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field

SIGN_IN_LIFETIME = 600


@dataclass
class Pending:
    owner: str = field(repr=False)
    verifier: str = field(repr=False)
    expires: float
    status: str = "waiting"
    result: str = field(default="", repr=False)


class SignIns:
    """Only the Streamlit session that created a request may collect its key."""

    def __init__(self):
        self.lock = threading.Lock()
        self.pending = {}

    def start(self, owner, app_url):
        app = urllib.parse.urlsplit(app_url)
        if app.hostname not in {"localhost", "127.0.0.1", "::1"}:
            raise ValueError("Browser sign-in requires a local Folio address.")
        # OpenRouter supports an HTTP localhost callback on an arbitrary port.
        port = app.port or (443 if app.scheme == "https" else 80)
        callback = f"{app.scheme}://localhost:{port}{app.path or '/'}"
        state = secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(48)
        digest = hashlib.sha256(verifier.encode()).digest()
        challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
        now = time.monotonic()
        with self.lock:
            self.pending = {
                k: v
                for k, v in self.pending.items()
                if v.expires > now and v.owner != owner
            }
            self.pending[state] = Pending(owner, verifier, now + SIGN_IN_LIFETIME)
        query = urllib.parse.urlencode(
            {
                "callback_url": callback,
                "state": state,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "key_label": "Folio Retail Agent",
                "expiration": "1-day",
            }
        )
        return state, "https://openrouter.ai/auth?" + query

    def complete(self, state, code):
        if not isinstance(code, str) or not 1 <= len(code) <= 4096:
            return "invalid"
        with self.lock:
            item = self.pending.get(state)
            if not item or item.expires <= time.monotonic() or item.status != "waiting":
                return "invalid"
            item.status = "exchanging"
            verifier, item.verifier = item.verifier, ""
        request = urllib.request.Request(
            "https://openrouter.ai/api/v1/auth/keys",
            data=json.dumps(
                {
                    "code": code,
                    "code_verifier": verifier,
                    "code_challenge_method": "S256",
                }
            ).encode(),
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=25) as response:
                key = json.load(response)["key"]
            if not isinstance(key, str) or not key.strip():
                raise ValueError("Missing key")
            status, result = "ready", key
        except urllib.error.HTTPError as exc:
            status, result = (
                "error",
                f"OpenRouter refused the exchange (HTTP {exc.code}). Start a new sign-in.",
            )
        except (OSError, ValueError, TypeError, KeyError):
            status, result = (
                "error",
                "Could not complete the key exchange. Check the connection and sign in again.",
            )
        with self.lock:
            item.status, item.result = status, result
        return status

    def collect(self, state, owner):
        with self.lock:
            item = self.pending.get(state)
            if not item or not secrets.compare_digest(owner, item.owner):
                return "expired", ""
            if item.expires <= time.monotonic():
                del self.pending[state]
                return "expired", ""
            if item.status in {"ready", "error"}:
                del self.pending[state]
            return item.status, item.result
