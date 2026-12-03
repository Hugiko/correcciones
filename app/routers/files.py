"""Descarga de archivos con control de acceso.

Cada ruta comprueba primero que el usuario puede ver el archivo; solo entonces se genera
una URL firmada de corta duración (Supabase) o se sirve el archivo (almacenamiento local).
Si no tiene permiso, se responde 404 para no revelar que el recurso existe.
"""
from __future__ import annotations

import html
import io
import logging
import textwrap

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pypdf import PdfReader
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import settings
from ..db import get_db
from ..files import PDF, safe_filename
from ..models import Status, Submission, Task, User
from ..security import require_user
from ..storage import StorageError, get_storage

log = logging.getLogger("files")
router = APIRouter(prefix="/archivos")
NOT_FOUND = HTTPException(status_code=404, detail="Archivo no encontrado.")


def _serve(bucket: str, key: str | None, filename: str, media_type: str, download: bool):
    if not key:
        raise NOT_FOUND
    try:
        return get_storage().serve(bucket, key, filename, media_type, download)
    except StorageError:
        log.exception("Error sirviendo %s/%s", bucket, key)
        raise HTTPException(status_code=502, detail="No se pudo obtener el archivo. Inténtalo de nuevo.")


def _submission_for(db: Session, submission_id: int, user: User) -> Submission:
    sub = db.get(Submission, submission_id)
    if not sub or (not user.is_admin and sub.student_id != user.id):
        raise NOT_FOUND
    return sub


def _pdf_preview_svg(data: bytes) -> str:
    """Dibuja una miniatura segura con texto real de la primera página del PDF."""
    try:
        page_text = PdfReader(io.BytesIO(data), strict=False).pages[0].extract_text() or ""
        source_lines = [line.strip() for line in page_text.splitlines() if line.strip()]
        lines: list[str] = []
        for line in source_lines[:18]:
            lines.extend(textwrap.wrap(line, width=56) or [line])
            if len(lines) >= 16:
                break
    except Exception:
        log.info("No se pudo extraer texto para la miniatura del enunciado")
        lines = []
    if not lines:
        lines = ["Vista previa del documento", "Abre la tarea para consultar el PDF completo."]

    text_rows = []
    for index, line in enumerate(lines[:15]):
        y = 124 + index * 21
        size = 15 if index == 0 else 12
        weight = "700" if index == 0 else "400"
        text_rows.append(
            f'<text x="184" y="{y}" font-family="Arial,sans-serif" font-size="{size}" '
            f'font-weight="{weight}" fill="#213c59">{html.escape(line)}</text>'
        )
    stars = ''.join(f'<circle cx="{x}" cy="{y}" r="1.5" fill="#8acfff" opacity=".8"/>' for x, y in ((44, 44), (710, 76), (94, 388), (670, 360), (334, 34)))
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 760 470" role="img">'
        '<defs><linearGradient id="space" x2="0" y2="1"><stop stop-color="#102641"/><stop offset="1" stop-color="#07111e"/></linearGradient>'
        '<linearGradient id="paper" x2="0" y2="1"><stop stop-color="#fff"/><stop offset="1" stop-color="#eaf2fa"/></linearGradient></defs>'
        '<rect width="760" height="470" fill="url(#space)"/>' + stars +
        '<ellipse cx="380" cy="240" rx="310" ry="102" fill="none" stroke="#2ba9eb" stroke-opacity=".35" transform="rotate(-10 380 240)"/>'
        '<rect x="143" y="24" width="474" height="422" rx="8" fill="#000" opacity=".3" transform="translate(0 6)"/>'
        '<rect x="143" y="20" width="474" height="422" rx="8" fill="url(#paper)" stroke="#b9d1e5"/>'
        '<rect x="143" y="20" width="474" height="54" rx="8" fill="#f7fbff"/><path d="M143 66h474" stroke="#d5e2ed"/>'
        '<text x="174" y="48" font-family="Arial,sans-serif" font-size="10" font-weight="700" letter-spacing="1.4" fill="#5682a8">ENUNCIADO · PÁGINA 1</text>'
        '<circle cx="582" cy="45" r="5" fill="#38bd99"/>'
        + ''.join(text_rows) +
        '<path d="M184 400h392" stroke="#dbe5ed"/><text x="184" y="422" font-family="Arial,sans-serif" font-size="8" letter-spacing="1.1" fill="#8aa0b4">VISTA PREVIA · ABRE LA TAREA PARA VER EL DOCUMENTO</text>'
        '</svg>'
    )


@router.get("/enunciado/{task_id}")
def statement(task_id: int, descargar: bool = False, user: User = Depends(require_user), db: Session = Depends(get_db)):
    task = db.get(Task, task_id)
    if not task:
        raise NOT_FOUND
    if not user.is_admin:
        assigned = db.scalar(select(Submission.id).where(Submission.task_id == task.id, Submission.student_id == user.id))
        if not assigned:
            raise NOT_FOUND
    return _serve(settings.bucket_enunciados, task.statement_key, task.statement_filename or "enunciado.pdf", PDF, descargar)


@router.get("/enunciado/{task_id}/preview.svg")
def statement_preview(task_id: int, user: User = Depends(require_user), db: Session = Depends(get_db)):
    task = db.get(Task, task_id)
    if not task or not task.statement_key:
        raise NOT_FOUND
    if not user.is_admin:
        assigned = db.scalar(select(Submission.id).where(Submission.task_id == task.id, Submission.student_id == user.id))
        if not assigned:
            raise NOT_FOUND
    try:
        data = get_storage().download(settings.bucket_enunciados, task.statement_key)
    except StorageError:
        log.exception("Error cargando la miniatura del enunciado %s", task_id)
        raise HTTPException(status_code=502, detail="No se pudo obtener la vista previa del enunciado.")
    return Response(_pdf_preview_svg(data), media_type="image/svg+xml", headers={"Cache-Control": "private, no-store"})


@router.get("/solucion/{submission_id}")
def solution(submission_id: int, descargar: bool = False, user: User = Depends(require_user), db: Session = Depends(get_db)):
    sub = _submission_for(db, submission_id, user)
    return _serve(settings.bucket_entregas, sub.solution_key, sub.solution_filename or "entrega.pdf", PDF, descargar)


@router.get("/correccion/{submission_id}")
def correction(submission_id: int, descargar: bool = False, user: User = Depends(require_user), db: Session = Depends(get_db)):
    sub = _submission_for(db, submission_id, user)
    # El alumno solo ve la corrección cuando el profesor la ha enviado.
    if not user.is_admin and sub.status != Status.ENVIADA:
        raise NOT_FOUND
    name = safe_filename(f"correccion-{sub.task.title[:60]}.pdf")
    return _serve(settings.bucket_correcciones, sub.correction_pdf_key, name, PDF, descargar)


@router.get("/tex/{submission_id}")
def tex_source(submission_id: int, fallido: bool = False, user: User = Depends(require_user), db: Session = Depends(get_db)):
    if not user.is_admin:
        raise NOT_FOUND
    sub = _submission_for(db, submission_id, user)
    key = sub.failed_tex_key if fallido else sub.correction_tex_key
    name = f"correccion-{sub.id}{'-fallida' if fallido else ''}.tex"
    return _serve(settings.bucket_correcciones, key, name, "text/plain; charset=utf-8", True)
