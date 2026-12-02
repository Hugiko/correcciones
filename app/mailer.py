"""Envío de correos con la API de Resend."""
from __future__ import annotations

import logging

import httpx
from jinja2 import Environment, FileSystemLoader, select_autoescape

from .config import BASE_DIR, settings

log = logging.getLogger("mailer")
RESEND_URL = "https://api.resend.com/emails"
_env = Environment(
    loader=FileSystemLoader(str(BASE_DIR / "app" / "templates" / "email")),
    autoescape=select_autoescape(["html"]),
)
# Correos «enviados» cuando no hay RESEND_API_KEY (desarrollo y tests).
OUTBOX: list[dict] = []


class MailError(RuntimeError):
    pass


def send_email(to: str, subject: str, html: str, text: str, client: httpx.Client | None = None) -> bool:
    """Devuelve True si se envió de verdad y False si se simuló (sin RESEND_API_KEY)."""
    payload = {"from": settings.mail_from, "to": [to], "subject": subject, "html": html, "text": text}
    if not settings.resend_api_key:
        log.warning("RESEND_API_KEY no configurada: correo a %s simulado («%s»)", to, subject)
        OUTBOX.append(payload)
        return False
    own = client is None
    client = client or httpx.Client(timeout=20)
    try:
        r = client.post(RESEND_URL, json=payload, headers={"Authorization": f"Bearer {settings.resend_api_key}"})
    except httpx.HTTPError as exc:
        raise MailError(f"No se pudo contactar con Resend: {exc}") from exc
    finally:
        if own:
            client.close()
    if r.status_code >= 300:
        try:
            detail = r.json().get("message") or r.text
        except ValueError:
            detail = r.text
        raise MailError(f"Resend rechazó el correo ({r.status_code}): {detail[:300]}")
    log.info("Correo enviado a %s (id %s)", to, r.json().get("id"))
    return True


def send_correction_ready(student_name: str, email: str, task_title: str, client: httpx.Client | None = None) -> bool:
    ctx = {"nombre": student_name, "titulo": task_title, "url": settings.base_url, "app_name": settings.app_name}
    html = _env.get_template("correction_ready.html").render(**ctx)
    text = _env.get_template("correction_ready.txt").render(**ctx)
    return send_email(email, f"Tu tarea «{task_title}» ya está corregida", html, text, client=client)
