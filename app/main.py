"""Punto de entrada de la aplicación FastAPI."""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from urllib.parse import quote

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import func, select
from starlette.middleware.sessions import SessionMiddleware

from .config import BASE_DIR, settings
from .db import SessionLocal, init_db
from .middleware import MaxBodySizeMiddleware, SecurityHeadersMiddleware
from .models import User
from .routers import admin, auth, files, review, student, tasks
from .security import LoginRequired, hash_password, verify_password
from .storage import all_buckets, get_storage
from .web import redirect, render

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s [%(name)s] %(message)s")
log = logging.getLogger("app")


def ensure_admin() -> None:
    """Crea o sincroniza el único usuario profesor a partir de ADMIN_USER / ADMIN_PASSWORD."""
    username = settings.admin_user.lower()
    if not username or not settings.admin_password:
        raise RuntimeError("Faltan las variables de entorno ADMIN_USER y ADMIN_PASSWORD.")
    with SessionLocal() as db:
        user = db.scalar(select(User).where(func.lower(User.username) == username))
        if user is None:
            db.add(User(username=username, password_hash=hash_password(settings.admin_password), role="admin", full_name="Profesor"))
            log.info("Usuario profesor «%s» creado", username)
        else:
            if user.role != "admin":
                raise RuntimeError(f"ADMIN_USER «{username}» ya existe como alumno. Usa otro nombre.")
            if not verify_password(settings.admin_password, user.password_hash):
                user.password_hash = hash_password(settings.admin_password)
                user.session_version += 1
                log.info("Contraseña del profesor actualizada desde ADMIN_PASSWORD")
            user.active = True
        # Si se cambia ADMIN_USER, el profesor anterior deja de poder entrar.
        for old in db.scalars(select(User).where(User.role == "admin", func.lower(User.username) != username)):
            old.active = False
        db.commit()


def check_production_config() -> None:
    """En Render el disco es efímero: sin base de datos y Storage externos se perderían los datos."""
    if not settings.on_render:
        return
    if settings.demo_ia:
        raise RuntimeError("DEMO_IA está activado en Render: quítalo (solo sirve para probar en local).")
    missing = []
    if not settings.database_configured:
        missing.append("DATABASE_URL (MariaDB/MySQL)")
    if settings.storage_backend == "local":
        missing.append("almacenamiento persistente (no uses STORAGE=local en Render)")
    if missing:
        raise RuntimeError("Faltan variables de entorno en Render: " + ", ".join(missing) + ". Revisa el README.")
    if not settings.gemini_api_key:
        log.error("Falta GEMINI_API_KEY: las correcciones automáticas fallarán.")


@asynccontextmanager
async def lifespan(app: FastAPI):
    check_production_config()
    init_db()
    ensure_admin()
    try:
        get_storage().ensure_ready(all_buckets())
    except Exception:
        log.exception("No se pudo comprobar el almacenamiento (se reintentará al usarlo)")
    from .worker import worker

    if settings.worker_enabled:
        worker.start()
    yield
    worker.stop()


app = FastAPI(title=settings.app_name, lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

# Orden: el último añadido es el más externo.
app.add_middleware(
    SessionMiddleware,
    secret_key=settings.secret_key,
    session_cookie="sesion",
    max_age=settings.session_max_age,
    same_site="lax",
    https_only=settings.https,
)
app.add_middleware(SecurityHeadersMiddleware, frame_src=settings.supabase_url if settings.use_supabase else "")
app.add_middleware(MaxBodySizeMiddleware, max_bytes=settings.max_upload_bytes + 2 * 1024 * 1024)

app.mount("/static", StaticFiles(directory=str(BASE_DIR / "app" / "static")), name="static")
for r in (auth.router, admin.router, tasks.router, student.router, files.router, review.router):
    app.include_router(r)


# --------------------------------------------------------------------------- errores
def _wants_html(request: Request) -> bool:
    return "text/html" in request.headers.get("accept", "") or request.method == "POST"


@app.exception_handler(LoginRequired)
async def _login_required(request: Request, exc: LoginRequired):
    target = request.url.path + (f"?{request.url.query}" if request.url.query else "")
    if request.method != "GET":
        return redirect("/login")
    return redirect(f"/login?next={quote(target)}")


@app.exception_handler(HTTPException)
async def _http_error(request: Request, exc: HTTPException):
    if not _wants_html(request):
        return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
    titles = {403: "Acceso denegado", 404: "No encontrado", 413: "Archivo demasiado grande"}
    return render(
        request,
        "error.html",
        {"title": titles.get(exc.status_code, "Error"), "message": exc.detail, "code": exc.status_code},
        status_code=exc.status_code,
    )


@app.exception_handler(RequestValidationError)
async def _validation_error(request: Request, exc: RequestValidationError):
    if not _wants_html(request):
        return JSONResponse({"detail": "Datos no válidos"}, status_code=422)
    return render(
        request,
        "error.html",
        {"title": "Datos no válidos", "message": "El formulario contiene datos no válidos. Vuelve atrás y revísalo.", "code": 422},
        status_code=422,
    )
