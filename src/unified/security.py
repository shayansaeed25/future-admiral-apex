"""Security layer for the Northline Apex web terminal.

Everything that decides "may this request do this?" lives here so it can be tested without a browser:

* request guard   - Host allow-list (anti DNS-rebinding), same-origin check (anti CSRF), JSON-only POST,
                    optional access token (constant-time compare + brute-force limiter), read-only mode
* input validators - symbols, timeframes and numbers are validated before they reach any exchange call
* secret redaction - API keys / webhooks never appear in API errors or log lines
* safe .env writer - allow-listed keys, strict value formats, no newline injection, atomic write, 0600
* audit log        - append-only JSONL of every state-changing action (never contains secret values)
"""
from __future__ import annotations

import hmac
import json
import math
import os
import re
import secrets
import tempfile
import threading
import time
import urllib.parse
from collections import defaultdict, deque
from pathlib import Path
from typing import Any, Iterable, Mapping

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "[::1]"})
TOKEN_HEADER = "X-Apex-Token"
MAX_JSON_BYTES = 64 * 1024

# Requests that change state, spend quota or talk to third parties. Blocked entirely in read-only mode.
MUTATING_PATHS = frozenset({
    "/api/scan", "/api/settings", "/api/signal/discord", "/api/signal/track", "/api/signal/close", "/api/briefing/discord", "/api/check", "/api/selftest",
    "/api/desk/tick", "/api/desk/control",
})
# Reachable without a token even when one is configured (needed so the login screen can load).
PUBLIC_API_PATHS = frozenset({"/api/health"})


class HttpError(Exception):
    """An error that is safe to show to the caller."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


# --------------------------------------------------------------------------- validators
_SYMBOL_RE = re.compile(r"^[A-Z0-9]{2,15}$")


def valid_symbol(raw: Any, default: str = "BTCUSDT") -> str:
    s = str(raw if raw not in (None, "") else default).strip().upper()
    if not s.endswith("USDT"):
        s += "USDT"
    if not _SYMBOL_RE.match(s):
        raise HttpError(400, "Invalid symbol (letters/digits only, e.g. BTCUSDT).")
    return s


def valid_tf(raw: Any, allowed: Iterable[str] = ("15m", "1h", "4h", "1d"), default: str = "1h") -> str:
    tf = str(raw if raw not in (None, "") else default).strip().lower()
    if tf not in set(allowed):
        raise HttpError(400, f"Invalid timeframe. Allowed: {', '.join(allowed)}.")
    return tf


def to_int(raw: Any, name: str, default: int, lo: int, hi: int) -> int:
    if raw in (None, ""):
        return default
    try:
        v = int(str(raw).strip())
    except ValueError:
        raise HttpError(400, f"'{name}' must be an integer.") from None
    return max(lo, min(hi, v))


def to_float(raw: Any, name: str, default: float | None = None, lo: float = -1e12, hi: float = 1e12) -> float:
    if raw in (None, ""):
        if default is None:
            raise HttpError(400, f"'{name}' is required.")
        return default
    try:
        v = float(str(raw).replace(",", "").strip())
    except ValueError:
        raise HttpError(400, f"'{name}' must be a number.") from None
    if not math.isfinite(v) or v < lo or v > hi:
        raise HttpError(400, f"'{name}' is out of range.")
    return v


def clean_text(raw: Any, limit: int = 300) -> str:
    """Free text that may be forwarded to Discord: strip control chars, defuse @mentions, cap length."""
    s = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", str(raw or "")).strip()
    s = s.replace("@", "@\u200b")
    return s[:limit]


# --------------------------------------------------------------------------- request guard
def host_only(header: str) -> str:
    h = (header or "").strip().lower()
    if h.startswith("["):  # [::1]:43123
        return h.split("]")[0] + "]"
    return h.rsplit(":", 1)[0] if h.count(":") == 1 else h


def make_token() -> str:
    return secrets.token_urlsafe(24)


class Guard:
    """Decides whether a request may proceed. Raises HttpError otherwise."""

    def __init__(self, token: str = "", readonly: bool = False, extra_hosts: Iterable[str] = ()):
        self.token = (token or "").strip()
        self.readonly = bool(readonly)
        self.extra_hosts = {h.strip().lower() for h in extra_hosts if h.strip()}
        self._fails: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    @property
    def auth_required(self) -> bool:
        return bool(self.token)

    # -- brute force limiter (8 failures / 60 s per client)
    def _check_lockout(self, client: str) -> None:
        now = time.time()
        with self._lock:
            q = self._fails[client]
            while q and now - q[0] > 60:
                q.popleft()
            if len(q) >= 8:
                raise HttpError(429, "Too many failed attempts. Wait a minute and try again.")

    def _record_fail(self, client: str) -> None:
        with self._lock:
            self._fails[client].append(time.time())

    def token_ok(self, supplied: str, client: str = "?") -> bool:
        if not self.token:
            return True
        self._check_lockout(client)
        ok = bool(supplied) and hmac.compare_digest(supplied.encode(), self.token.encode())
        if not ok:
            self._record_fail(client)
        return ok

    @staticmethod
    def supplied_token(headers: Mapping[str, str]) -> str:
        t = headers.get(TOKEN_HEADER, "")
        if not t:
            auth = headers.get("Authorization", "")
            if auth.lower().startswith("bearer "):
                t = auth[7:].strip()
        return t.strip()

    def check(self, method: str, path: str, headers: Mapping[str, str], client: str = "?") -> None:
        host = host_only(headers.get("Host", ""))
        # 1) Host allow-list. Without a token only loopback names are accepted, so a public tunnel URL or a
        #    DNS-rebinding page cannot reach the terminal. With a token any host is fine (token is the gate).
        if not self.token and host not in LOOPBACK_HOSTS and host not in self.extra_hosts:
            raise HttpError(403, "Host not allowed. To expose the terminal remotely set APEX_ACCESS_TOKEN.")

        if not path.startswith("/api/"):
            return  # static UI files carry no secrets

        # 2) Same-origin: a browser page from another site must never drive the API.
        origin = headers.get("Origin")
        if origin:
            o = urllib.parse.urlparse(origin).netloc.lower()
            if o != (headers.get("Host", "")).strip().lower():
                raise HttpError(403, "Cross-origin request blocked.")

        # 3) POST must be JSON (forces a CORS preflight for foreign pages and kills text/plain CSRF).
        if method == "POST":
            ctype = headers.get("Content-Type", "").split(";")[0].strip().lower()
            if ctype != "application/json":
                raise HttpError(415, "POST requests must use Content-Type: application/json.")

        # 4) Authentication
        if self.token and path not in PUBLIC_API_PATHS:
            if not self.token_ok(self.supplied_token(headers), client):
                raise HttpError(401, "Access token required.")

        # 5) Read-only deployments never allow mutations.
        if self.readonly and method == "POST" and path in MUTATING_PATHS:
            raise HttpError(403, "This terminal is running in read-only mode.")


# --------------------------------------------------------------------------- redaction
def redact(text: Any, secrets_: Iterable[str]) -> str:
    out = str(text)
    for s in secrets_:
        if s and len(s) >= 6:
            out = out.replace(s, "***")
            out = out.replace(urllib.parse.quote(s, safe=""), "***")
    return out


def tail_mask(value: str) -> str:
    """Show only that a secret exists plus its last 4 characters (never the prefix)."""
    if not value:
        return ""
    return "••••" + value[-4:] if len(value) >= 12 else "••••"


# --------------------------------------------------------------------------- safe .env writer
_TOKENISH = re.compile(r"^[A-Za-z0-9_\-.:+/=]{8,256}$")
_WEBHOOK = re.compile(r"^https://(?:(?:ptb|canary)\.)?discord(?:app)?\.com/api/(?:v\d+/)?webhooks/\d+/[A-Za-z0-9_\-]{20,120}$")
_MODEL = re.compile(r"^[A-Za-z0-9_\-.:/]{3,100}$")

ENV_RULES: dict[str, re.Pattern[str] | str] = {
    "DISCORD_WEBHOOK_URL": _WEBHOOK,
    "CRYPTOETF_API_KEY": _TOKENISH,
    "OPENROUTER_API_KEY": _TOKENISH,
    "OPENROUTER_MODEL": _MODEL,
    "GOOGLE_API_KEY": _TOKENISH,
    "OPENAI_API_KEY": _TOKENISH,
    "BINANCE_API_KEY": _TOKENISH,
    "BINANCE_API_SECRET": _TOKENISH,
    "EXECUTE": "bool",
}
_FIELD_HINT = {
    "DISCORD_WEBHOOK_URL": "must be a https://discord.com/api/webhooks/... URL",
    "OPENROUTER_MODEL": "must look like vendor/model-name",
}


def validate_env_updates(updates: Mapping[str, Any]) -> dict[str, str | None]:
    """Return {key: cleaned value | None(=remove)}. Raises HttpError naming the field only, never the value."""
    out: dict[str, str | None] = {}
    for key, raw in updates.items():
        if key.startswith("clear_"):
            continue
        rule = ENV_RULES.get(key)
        if rule is None:
            continue  # unknown keys are silently ignored, never written
        if key == "EXECUTE":
            out[key] = "true" if str(raw).strip().lower() in ("1", "true", "yes", "on") else "false"
            continue
        val = "" if raw is None else str(raw).strip()
        if val == "":
            if updates.get(f"clear_{key}"):
                out[key] = None
            continue  # blank = keep existing
        if any(c in val for c in "\r\n\x00\"'\\ \t#$`"):
            raise HttpError(400, f"{key}: contains forbidden characters.")
        assert isinstance(rule, re.Pattern)
        if not rule.match(val):
            raise HttpError(400, f"{key}: invalid format ({_FIELD_HINT.get(key, 'unexpected characters or length')}).")
        out[key] = val
    return out


def update_env_file(path: Path, updates: Mapping[str, str | None]) -> list[str]:
    """Apply validated updates to a .env file, preserving comments/order. Atomic, permission 0600."""
    path = Path(path)
    lines = path.read_text(encoding="utf-8-sig").splitlines() if path.is_file() else []
    changed: list[str] = []
    for key, val in updates.items():
        pat = re.compile(rf"^\s*(?:export\s+)?{re.escape(key)}\s*=")
        idx = [i for i, ln in enumerate(lines) if pat.match(ln)]
        if val is None:
            if idx:
                lines = [ln for i, ln in enumerate(lines) if i not in idx]
                changed.append(key)
            continue
        new = f'{key}="{val}"'
        if idx:
            lines[idx[0]] = new
            for extra in reversed(idx[1:]):
                del lines[extra]
        else:
            lines.append(new)
        changed.append(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".env.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("\n".join(lines).rstrip("\n") + "\n")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return changed


def ensure_env_token(path: Path) -> str:
    """Return APEX_ACCESS_TOKEN from the .env file, creating one if it is missing."""
    path = Path(path)
    if path.is_file():
        for ln in path.read_text(encoding="utf-8-sig").splitlines():
            if ln.strip().startswith("APEX_ACCESS_TOKEN="):
                v = ln.split("=", 1)[1].strip().strip("'\"")
                if len(v) >= 16:
                    return v
    tok = make_token()
    lines = path.read_text(encoding="utf-8-sig").splitlines() if path.is_file() else []
    lines = [ln for ln in lines if not ln.strip().startswith("APEX_ACCESS_TOKEN=")]
    lines.append(f'APEX_ACCESS_TOKEN="{tok}"')
    path.write_text("\n".join(lines).rstrip("\n") + "\n", encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return tok


# --------------------------------------------------------------------------- audit log
class AuditLog:
    """Append-only JSONL. Rotates at 1 MB. Callers must never pass secret values."""

    def __init__(self, path: Path, max_bytes: int = 1_000_000):
        self.path = Path(path)
        self.max_bytes = max_bytes
        self._lock = threading.Lock()

    def write(self, action: str, ok: bool = True, client: str = "?", detail: str = "") -> None:
        rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "action": action, "ok": bool(ok),
               "client": client, "detail": str(detail)[:300]}
        with self._lock:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                if self.path.exists() and self.path.stat().st_size > self.max_bytes:
                    os.replace(self.path, self.path.with_suffix(self.path.suffix + ".1"))
                with open(self.path, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(rec, separators=(",", ":")) + "\n")
            except OSError:
                pass

    def tail(self, n: int = 50) -> list[dict[str, Any]]:
        try:
            lines = self.path.read_text(encoding="utf-8").splitlines()[-n:]
        except OSError:
            return []
        out = []
        for ln in lines:
            try:
                out.append(json.loads(ln))
            except ValueError:
                continue
        return list(reversed(out))


# --------------------------------------------------------------------------- response headers
def csp(cloud: bool = False, meta: bool = False) -> str:
    """Strict CSP: only our own scripts. TradingView is an allowed iframe, Binance a data source.

    cloud=True additionally allows api.github.com (the optional "run scan from my phone" button talks to it).
    meta=True drops directives that browsers ignore inside <meta> (frame-ancestors): GitHub Pages cannot send headers.
    """
    connect = "'self' https://data-api.binance.vision wss://data-stream.binance.vision" + (" https://api.github.com" if cloud else "")
    parts = [
        "default-src 'self'", "script-src 'self'", "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com",
        "font-src 'self' https://fonts.gstatic.com data:", "img-src 'self' data:", "frame-src https://s.tradingview.com https://*.tradingview.com",
        f"connect-src {connect}", "object-src 'none'", "base-uri 'none'", "form-action 'self'",
    ]
    if not meta:
        parts.append("frame-ancestors 'none'")
    return "; ".join(parts)


def security_headers(cloud: bool = False) -> dict[str, str]:
    return {
        "Content-Security-Policy": csp(cloud),
        "X-Content-Type-Options": "nosniff",
        "X-Frame-Options": "DENY",
        "Referrer-Policy": "no-referrer",
        "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=()",
        "Cross-Origin-Opener-Policy": "same-origin",
        "Cross-Origin-Resource-Policy": "same-origin",
        "X-Robots-Tag": "noindex, nofollow",
    }
