"""Contraseñas, sesión, CSRF, limitación de intentos de login y control de acceso."""
from __future__ import annotations

import hmac
import secrets
import threading
import time
from collections import defaultdict, deque

import bcrypt
from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from .db import get_db
from .models import User

# --------------------------------------------------------------------------- contraseñas
MIN_PASSWORD_LEN = 8
MAX_PASSWORD_BYTES = 72  # límite de bcrypt


def password_problem(password: str) -> str | None:
    if len(password) < MIN_PASSWORD_LEN:
        return f"La contraseña debe tener al menos {MIN_PASSWORD_LEN} caracteres."
    if len(password.encode("utf-8")) > MAX_PASSWORD_BYTES:
        return "La contraseña es demasiado larga (máximo 72 bytes)."
    return None


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8")[:MAX_PASSWORD_BYTES], bcrypt.gensalt(rounds=12)).decode()


def verify_password(password: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode("utf-8")[:MAX_PASSWORD_BYTES], hashed.encode())
    except ValueError:
        return False


# Hash ficticio para que un usuario inexistente tarde lo mismo que uno real (evita enumerar usuarios).
_DUMMY_HASH = hash_password(secrets.token_urlsafe(16))


def burn_time() -> None:
    verify_password("x", _DUMMY_HASH)


# --------------------------------------------------------------------------- CSRF
def get_csrf_token(request: Request) -> str:
    token = request.session.get("csrf")
    if not token:
        token = secrets.token_urlsafe(32)
        request.session["csrf"] = token
    return token


async def csrf_protect(request: Request) -> None:
    """Dependencia para toda petición que modifica datos: exige el token de la sesión."""
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return
    sent = request.headers.get("x-csrf-token")
    if not sent:
        form = await request.form()  # Starlette la cachea: el endpoint la reutiliza
        sent = form.get("csrf_token")
    expected = request.session.get("csrf")
    if not expected or not isinstance(sent, str) or not hmac.compare_digest(sent, expected):
        raise HTTPException(status_code=403, detail="Token CSRF no válido. Recarga la página e inténtalo de nuevo.")


# --------------------------------------------------------------------------- limitación de intentos
class LoginRateLimiter:
    """Bloquea tras demasiados fallos por usuario y por IP (en memoria; una sola instancia)."""

    def __init__(self, per_user: int = 5, per_ip: int = 20, window: int = 15 * 60):
        self.per_user = per_user
        self.per_ip = per_ip
        self.window = window
        self._fails: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def _prune(self, key: str, now: float) -> deque[float]:
        q = self._fails[key]
        while q and now - q[0] > self.window:
            q.popleft()
        return q

    def retry_after(self, ip: str, username: str) -> int:
        """Segundos que faltan para poder intentarlo de nuevo (0 = permitido)."""
        now = time.monotonic()
        with self._lock:
            wait = 0
            for key, limit in ((f"u:{username.lower()}", self.per_user), (f"ip:{ip}", self.per_ip)):
                q = self._prune(key, now)
                if len(q) >= limit:
                    wait = max(wait, int(self.window - (now - q[0])) + 1)
            return wait

    def failure(self, ip: str, username: str) -> None:
        now = time.monotonic()
        with self._lock:
            self._fails[f"u:{username.lower()}"].append(now)
            self._fails[f"ip:{ip}"].append(now)

    def success(self, username: str) -> None:
        with self._lock:
            self._fails.pop(f"u:{username.lower()}", None)

    def reset(self) -> None:
        with self._lock:
            self._fails.clear()


login_limiter = LoginRateLimiter()


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "desconocida"


# --------------------------------------------------------------------------- sesión y roles
class LoginRequired(Exception):
    """Se convierte en redirección a /login."""


def login_user(request: Request, user: User) -> None:
    request.session.clear()  # sesión nueva al iniciar sesión
    request.session["uid"] = user.id
    request.session["sv"] = user.session_version
    request.session["csrf"] = secrets.token_urlsafe(32)


def current_user_optional(request: Request, db: Session = Depends(get_db)) -> User | None:
    uid = request.session.get("uid")
    if not uid:
        return None
    user = db.get(User, uid)
    if not user or not user.active or user.session_version != request.session.get("sv"):
        request.session.clear()
        return None
    request.state.user = user
    return user


def require_user(user: User | None = Depends(current_user_optional)) -> User:
    if user is None:
        raise LoginRequired()
    return user


def require_admin(user: User = Depends(require_user)) -> User:
    if not user.is_admin:
        raise HTTPException(status_code=403, detail="No tienes permiso para ver esta página.")
    return user


def require_student(user: User = Depends(require_user)) -> User:
    if user.is_admin:
        raise HTTPException(status_code=403, detail="Esta sección es para alumnos.")
    return user


# --------------------------------------------------------------------------- mensajes flash
def flash(request: Request, message: str, category: str = "ok") -> None:
    msgs = request.session.get("flash", [])
    msgs.append([category, message])
    request.session["flash"] = msgs[-5:]


def pop_flashes(request: Request) -> list[list[str]]:
    return request.session.pop("flash", []) if "flash" in request.session else []
