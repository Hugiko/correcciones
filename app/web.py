"""Plantillas Jinja2, utilidades de fechas y respuestas comunes."""
from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from fastapi import Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates

from .config import BASE_DIR, settings
from .security import get_csrf_token, pop_flashes

TZ = ZoneInfo(settings.timezone)

templates = Jinja2Templates(directory=str(BASE_DIR / "app" / "templates"))


def to_local(dt: datetime | None) -> datetime | None:
    if not isinstance(dt, datetime):  # None o Undefined de Jinja
        return None
    return dt.replace(tzinfo=timezone.utc).astimezone(TZ)


def fmt_dt(dt: datetime | None, with_time: bool = True) -> str:
    local = to_local(dt)
    if local is None:
        return "—"
    return local.strftime("%d/%m/%Y %H:%M" if with_time else "%d/%m/%Y")


def to_input_value(dt: datetime | None) -> str:
    """Valor para <input type="datetime-local">."""
    local = to_local(dt)
    return local.strftime("%Y-%m-%dT%H:%M") if local else ""


def parse_local_datetime(raw: str | None) -> datetime | None:
    """'2026-12-24T18:00' en hora local -> datetime UTC sin zona."""
    raw = (raw or "").strip()
    if not raw:
        return None
    local = datetime.fromisoformat(raw)
    if local.tzinfo is None:
        local = local.replace(tzinfo=TZ)
    return local.astimezone(timezone.utc).replace(tzinfo=None)


def is_past(dt: datetime | None) -> bool:
    return bool(dt and dt < datetime.now(timezone.utc).replace(tzinfo=None))


templates.env.filters["dt"] = fmt_dt
templates.env.filters["date"] = lambda d: fmt_dt(d, with_time=False)
templates.env.globals.update(
    app_name=settings.app_name,
    is_past=is_past,
    to_input_value=to_input_value,
    privacy_controller=settings.privacy_controller,
    privacy_contact=settings.privacy_contact,
    max_upload_mb=settings.max_upload_mb,
    demo_mode=settings.demo_ia,
)


def render(request: Request, name: str, context: dict | None = None, status_code: int = 200):
    ctx = {
        "csrf_token": get_csrf_token(request),
        "user": getattr(request.state, "user", None),
        "flashes": pop_flashes(request),
    }
    ctx.update(context or {})
    return templates.TemplateResponse(request, name, ctx, status_code=status_code)


def redirect(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=303)
