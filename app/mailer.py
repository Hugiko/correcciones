"""Envío de correos con la API de Resend."""
from __future__ import annotations

import base64
import logging
import threading
import time
from email.message import EmailMessage
from email.utils import formataddr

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


GMAIL_TOKEN_URL = "https://oauth2.googleapis.com/token"
GMAIL_SEND_URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"
_gmail_token: dict = {"value": None, "expires": 0.0}
_gmail_lock = threading.Lock()


def mail_provider() -> str:
    """google_script (Apps Script con tu Gmail) > gmail (API OAuth) > resend > simulado."""
    if settings.google_script_url and settings.google_script_secret:
        return "google_script"
    if settings.gmail_refresh_token and settings.gmail_client_id and settings.gmail_client_secret:
        return "gmail"
    if settings.resend_api_key:
        return "resend"
    return "simulado"


def _gmail_access_token(client: httpx.Client) -> str:
    with _gmail_lock:
        if _gmail_token["value"] and time.time() < _gmail_token["expires"] - 60:
            return _gmail_token["value"]
        r = client.post(GMAIL_TOKEN_URL, data={
            "client_id": settings.gmail_client_id,
            "client_secret": settings.gmail_client_secret,
            "refresh_token": settings.gmail_refresh_token,
            "grant_type": "refresh_token",
        })
        if r.status_code >= 300:
            if "invalid_grant" in r.text:
                raise MailError("La autorización de Gmail ha caducado o se ha revocado: vuelve a ejecutar autorizar_gmail.bat.")
            raise MailError(f"Google rechazó la autorización de Gmail ({r.status_code}): {r.text[:300]}")
        data = r.json()
        _gmail_token.update(value=data["access_token"], expires=time.time() + int(data.get("expires_in", 3600)))
        return data["access_token"]


def _send_gmail(to: str, subject: str, html: str, text: str, client: httpx.Client) -> None:
    msg = EmailMessage()
    msg["From"] = formataddr((settings.app_name, settings.gmail_sender))
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(text)
    msg.add_alternative(html, subtype="html")
    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
    token = _gmail_access_token(client)
    r = client.post(GMAIL_SEND_URL, json={"raw": raw}, headers={"Authorization": f"Bearer {token}"})
    if r.status_code >= 300:
        raise MailError(f"Gmail rechazó el correo ({r.status_code}): {r.text[:300]}")
    log.info("Correo enviado con Gmail a %s (id %s)", to, r.json().get("id"))


def _send_google_script(to: str, subject: str, html: str, text: str, client: httpx.Client) -> None:
    """Envía a través de tu propio Apps Script (script.google.com), que usa MailApp con tu Gmail."""
    body = {"secreto": settings.google_script_secret, "to": to, "subject": subject, "html": html, "text": text,
            "nombre": settings.app_name}
    # Apps Script responde con una redirección a script.googleusercontent.com: hay que seguirla.
    r = client.post(settings.google_script_url, json=body, follow_redirects=True)
    try:
        data = r.json()
    except ValueError:
        raise MailError(
            f"Apps Script no respondió como se esperaba ({r.status_code}). ¿Implementaste como «Aplicación web» "
            "con acceso «Cualquier usuario»?"
        )
    if not data.get("ok"):
        raise MailError(f"Apps Script no envió el correo: {data.get('error', 'error desconocido')}")
    log.info("Correo enviado con Apps Script a %s (quedan %s hoy)", to, data.get("restantes"))


def send_email(to: str, subject: str, html: str, text: str, client: httpx.Client | None = None) -> bool:
    """Devuelve True si se envió de verdad y False si se simuló (sin proveedor configurado)."""
    payload = {"from": settings.mail_from, "to": [to], "subject": subject, "html": html, "text": text}
    provider = mail_provider()
    if provider == "google_script":
        own = client is None
        client = client or httpx.Client(timeout=30)
        try:
            _send_google_script(to, subject, html, text, client)
        except httpx.HTTPError as exc:
            raise MailError(f"No se pudo contactar con Google Apps Script: {exc}") from exc
        finally:
            if own:
                client.close()
        return True
    if provider == "simulado":
        log.warning("Sin proveedor de correo configurado: correo a %s simulado («%s»)", to, subject)
        OUTBOX.append(payload)
        return False
    if provider == "gmail":
        own = client is None
        client = client or httpx.Client(timeout=20)
        try:
            _send_gmail(to, subject, html, text, client)
        except httpx.HTTPError as exc:
            raise MailError(f"No se pudo contactar con Gmail: {exc}") from exc
        finally:
            if own:
                client.close()
        return True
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


def send_submission_received(
    teacher_email: str,
    student_name: str,
    task_title: str,
    submission_id: int,
    *,
    resubmission: bool = False,
    client: httpx.Client | None = None,
) -> bool:
    ctx = {
        "nombre": student_name,
        "titulo": task_title,
        "url_revision": f"{settings.base_url}/admin/entregas/{submission_id}",
        "reentrega": resubmission,
        "app_name": settings.app_name,
    }
    subject = f"{'Nueva versión de' if resubmission else 'Nueva entrega de'} «{task_title}»"
    html = _env.get_template("submission_received.html").render(**ctx)
    text = _env.get_template("submission_received.txt").render(**ctx)
    return send_email(teacher_email, subject, html, text, client=client)
