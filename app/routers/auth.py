"""Login, logout, aviso de privacidad, cambio de contraseña y health check."""
from __future__ import annotations

from urllib.parse import urlparse

from fastapi import APIRouter, Depends, Form, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import User, utcnow
from ..security import (
    burn_time,
    client_ip,
    csrf_protect,
    current_user_optional,
    flash,
    hash_password,
    login_limiter,
    login_user,
    password_problem,
    require_student,
    verify_password,
)
from ..web import redirect, render

router = APIRouter()


def _safe_next(url: str | None) -> str | None:
    """Solo rutas internas (evita redirecciones abiertas)."""
    if not url:
        return None
    parsed = urlparse(url)
    if parsed.scheme or parsed.netloc or not url.startswith("/") or url.startswith("//"):
        return None
    return url


def _home_for(user: User) -> str:
    return "/admin" if user.is_admin else "/alumno"


@router.get("/")
def home(user: User | None = Depends(current_user_optional)):
    return redirect(_home_for(user) if user else "/login")


@router.get("/healthz")
def healthz():
    return {"ok": True}


@router.get("/login")
def login_form(request: Request, next: str | None = None, user: User | None = Depends(current_user_optional)):
    if user:
        return redirect(_home_for(user))
    return render(request, "login.html", {"next": _safe_next(next) or ""})


@router.post("/login", dependencies=[Depends(csrf_protect)])
def login_submit(
    request: Request,
    username: str = Form(""),
    password: str = Form(""),
    next: str = Form(""),
    db: Session = Depends(get_db),
):
    username = username.strip()
    ip = client_ip(request)
    ctx = {"next": _safe_next(next) or "", "username": username}

    wait = login_limiter.retry_after(ip, username)
    if wait:
        minutes = max(1, round(wait / 60))
        ctx["error"] = f"Demasiados intentos fallidos. Espera unos {minutes} minutos e inténtalo de nuevo."
        return render(request, "login.html", ctx, status_code=429)

    user = db.scalar(select(User).where(User.username == username)) if username else None
    if user is None:
        burn_time()
        ok = False
    else:
        ok = verify_password(password, user.password_hash) and user.active

    if not ok:
        login_limiter.failure(ip, username)
        ctx["error"] = "Usuario o contraseña incorrectos, o cuenta desactivada."
        return render(request, "login.html", ctx, status_code=401)

    login_limiter.success(username)
    user.last_login_at = utcnow()
    db.commit()
    login_user(request, user)
    return redirect(_safe_next(next) or _home_for(user))


@router.post("/logout", dependencies=[Depends(csrf_protect)])
def logout(request: Request):
    request.session.clear()
    return redirect("/login")


@router.get("/privacidad")
def privacy(request: Request, user: User | None = Depends(current_user_optional)):
    return render(request, "privacy.html")


@router.get("/cuenta/password")
def password_form(request: Request, user: User = Depends(require_student)):
    return render(request, "student/password.html")


@router.post("/cuenta/password", dependencies=[Depends(csrf_protect)])
def password_change(
    request: Request,
    current: str = Form(""),
    new: str = Form(""),
    confirm: str = Form(""),
    user: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    error = None
    if not verify_password(current, user.password_hash):
        error = "La contraseña actual no es correcta."
    elif new != confirm:
        error = "Las contraseñas nuevas no coinciden."
    else:
        error = password_problem(new)
    if error:
        return render(request, "student/password.html", {"error": error}, status_code=400)
    user.password_hash = hash_password(new)
    user.session_version += 1
    db.commit()
    login_user(request, user)  # mantiene esta sesión; cierra las demás
    flash(request, "Contraseña actualizada.")
    return redirect("/alumno")
