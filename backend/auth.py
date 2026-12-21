from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from http.cookies import SimpleCookie


COOKIE_NAME = "wc_session"
SESSION_TTL_SECONDS = 30 * 24 * 3600  # 30 days


class AuthManager:
    def __init__(self, password: str, secret: str = ""):
        self.password = password.strip()
        self.enabled = bool(self.password)
        if secret.strip():
            self._secret = secret.strip().encode("utf-8")
        elif self.enabled:
            # Deterministic derivation from password so restarts keep sessions valid if secret isn't set
            self._secret = hashlib.sha256(f"work-calendar-session::{self.password}".encode("utf-8")).digest()
        else:
            self._secret = secrets.token_bytes(32)

    def verify_password(self, candidate: str) -> bool:
        if not self.enabled:
            return True
        return hmac.compare_digest(self.password.encode("utf-8"), str(candidate or "").encode("utf-8"))

    def issue_token(self) -> str:
        exp = int(time.time()) + SESSION_TTL_SECONDS
        nonce = secrets.token_hex(8)
        payload = f"{exp}.{nonce}"
        sig = hmac.new(self._secret, payload.encode("utf-8"), hashlib.sha256).hexdigest()
        return f"{payload}.{sig}"

    def verify_token(self, token: str | None) -> bool:
        if not self.enabled:
            return True
        if not token:
            return False
        parts = token.split(".")
        if len(parts) != 3:
            return False
        exp_str, nonce, sig = parts
        try:
            exp = int(exp_str)
        except ValueError:
            return False
        if exp < int(time.time()):
            return False
        payload = f"{exp_str}.{nonce}"
        expected = hmac.new(self._secret, payload.encode("utf-8"), hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected, sig)

    def is_request_authenticated(self, cookie_header: str | None, auth_header: str | None = None) -> bool:
        if not self.enabled:
            return True
        if auth_header and auth_header.startswith("Bearer "):
            token = auth_header[7:].strip()
            if self.verify_password(token) or self.verify_token(token):
                return True
        if not cookie_header:
            return False
        cookie = SimpleCookie()
        try:
            cookie.load(cookie_header)
        except Exception:
            return False
        morsel = cookie.get(COOKIE_NAME)
        if morsel is None:
            return False
        return self.verify_token(morsel.value)

    def make_set_cookie_header(self, token: str) -> str:
        return f"{COOKIE_NAME}={token}; Path=/; HttpOnly; SameSite=Lax; Max-Age={SESSION_TTL_SECONDS}"

    def make_clear_cookie_header(self) -> str:
        return f"{COOKIE_NAME}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0"
