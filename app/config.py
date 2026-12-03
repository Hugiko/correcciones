"""Configuración de la aplicación a partir de variables de entorno."""
from __future__ import annotations

import logging
import os
import secrets
from dataclasses import dataclass
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
log = logging.getLogger("config")


def _load_dotenv(path: Path) -> None:
    """Carga un .env sencillo (CLAVE=valor) para desarrollo local, sin pisar variables ya definidas."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        os.environ.setdefault(key.strip(), value)


if not os.environ.get("NO_DOTENV"):  # los tests lo desactivan
    _load_dotenv(BASE_DIR / ".env")


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _int(name: str, default: int) -> int:
    try:
        return int(_env(name, str(default)))
    except ValueError:
        return default


def _bool(name: str, default: bool) -> bool:
    raw = _env(name)
    if not raw:
        return default
    return raw.lower() in {"1", "true", "yes", "si", "sí", "on"}


@dataclass(frozen=True)
class Settings:
    app_name: str
    base_url: str
    secret_key: str
    admin_user: str
    admin_password: str
    database_url: str
    database_configured: bool
    on_render: bool
    # Almacenamiento
    supabase_url: str
    supabase_key: str
    bucket_enunciados: str
    bucket_entregas: str
    bucket_correcciones: str
    local_storage_dir: Path
    signed_url_ttl: int
    # IA
    gemini_api_key: str
    gemini_model: str
    gemini_fallback_models: tuple
    gemini_max_output_tokens: int
    gemini_timeout: int
    # LaTeX
    latexmk_path: str
    latex_timeout: int
    latex_max_retries: int
    # Correo
    resend_api_key: str
    mail_from: str
    google_script_url: str
    google_script_secret: str
    gmail_client_id: str
    gmail_client_secret: str
    gmail_refresh_token: str
    gmail_sender: str
    teacher_notification_email: str
    # Varios
    max_upload_mb: int
    session_max_age: int
    timezone: str
    worker_enabled: bool
    worker_threads: int
    demo_ia: bool
    privacy_controller: str
    privacy_contact: str

    @property
    def https(self) -> bool:
        return self.base_url.lower().startswith("https://")

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024

    @property
    def use_supabase(self) -> bool:
        return bool(self.supabase_url and self.supabase_key)

    @property
    def storage_backend(self) -> str:
        """STORAGE=db|supabase|local. Por defecto: Supabase si está configurado; si no, la base de datos
        (cuando hay DATABASE_URL); y si tampoco, una carpeta local (solo desarrollo)."""
        choice = os.environ.get("STORAGE", "").strip().lower()
        if choice in {"db", "supabase", "local"}:
            return choice
        if self.use_supabase:
            return "supabase"
        return "db" if self.database_configured else "local"


def load_settings() -> Settings:
    secret = _env("SECRET_KEY")
    if not secret:
        secret = secrets.token_urlsafe(48)
        log.warning("SECRET_KEY no definida: se usa una clave temporal (las sesiones se perderán al reiniciar).")

    db_url = _env("DATABASE_URL") or f"sqlite:///{(BASE_DIR / 'data' / 'app.db').as_posix()}"
    # Render define RENDER=true y RENDER_EXTERNAL_URL (https://<servicio>.onrender.com).
    base_url = _env("BASE_URL") or _env("RENDER_EXTERNAL_URL") or "http://localhost:8000"

    return Settings(
        app_name=_env("APP_NAME", "Correcciones"),
        base_url=base_url.rstrip("/"),
        secret_key=secret,
        admin_user=_env("ADMIN_USER"),
        admin_password=os.environ.get("ADMIN_PASSWORD", ""),
        database_url=db_url,
        database_configured=bool(_env("DATABASE_URL")),
        on_render=_env("RENDER").lower() == "true",
        supabase_url=_env("SUPABASE_URL").rstrip("/"),
        supabase_key=_env("SUPABASE_KEY"),
        bucket_enunciados=_env("BUCKET_ENUNCIADOS", "enunciados"),
        bucket_entregas=_env("BUCKET_ENTREGAS", "entregas"),
        bucket_correcciones=_env("BUCKET_CORRECCIONES", "correcciones"),
        local_storage_dir=Path(_env("LOCAL_STORAGE_DIR") or (BASE_DIR / "data" / "storage")),
        signed_url_ttl=_int("SIGNED_URL_TTL", 60),
        gemini_api_key=_env("GEMINI_API_KEY"),
        gemini_model=_env("GEMINI_MODEL", "gemini-3.8-flash"),
        # Si el modelo principal está saturado (503/429) se prueban estos, en orden.
        gemini_fallback_models=tuple(m.strip() for m in _env("GEMINI_FALLBACK_MODELS", "gemini-3.6-flash,gemini-3.5-flash-lite").split(",") if m.strip()),
        gemini_max_output_tokens=_int("GEMINI_MAX_OUTPUT_TOKENS", 32768),
        gemini_timeout=_int("GEMINI_TIMEOUT", 300),
        latexmk_path=_env("LATEXMK_PATH", "latexmk"),
        latex_timeout=_int("LATEX_TIMEOUT", 180),
        latex_max_retries=_int("LATEX_MAX_RETRIES", 3),
        resend_api_key=_env("RESEND_API_KEY"),
        mail_from=_env("MAIL_FROM", "Correcciones <onboarding@resend.dev>"),
        # Envío con tu Gmail a través de tu propio Google Apps Script (lo más sencillo)
        google_script_url=_env("GOOGLE_SCRIPT_URL"),
        google_script_secret=_env("GOOGLE_SCRIPT_SECRET"),
        # Envío con tu Gmail por la API de Gmail (HTTPS: funciona aunque Render bloquee el SMTP)
        gmail_client_id=_env("GMAIL_CLIENT_ID"),
        gmail_client_secret=_env("GMAIL_CLIENT_SECRET"),
        gmail_refresh_token=_env("GMAIL_REFRESH_TOKEN"),
        gmail_sender=_env("GMAIL_SENDER"),
        teacher_notification_email=_env("TEACHER_NOTIFICATION_EMAIL"),
        max_upload_mb=_int("MAX_UPLOAD_MB", 20),
        session_max_age=_int("SESSION_MAX_AGE", 8 * 3600),
        timezone=_env("TIMEZONE", "Europe/Madrid"),
        worker_enabled=_bool("WORKER_ENABLED", True),
        worker_threads=max(1, _int("WORKER_THREADS", 1)),
        demo_ia=_bool("DEMO_IA", False),
        privacy_controller=_env("PRIVACY_CONTROLLER", "el profesor responsable de las clases"),
        privacy_contact=_env("PRIVACY_CONTACT", ""),
    )


settings = load_settings()
