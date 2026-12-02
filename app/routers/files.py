"""Descarga de archivos con control de acceso.

Cada ruta comprueba primero que el usuario puede ver el archivo; solo entonces se genera
una URL firmada de corta duración (Supabase) o se sirve el archivo (almacenamiento local).
Si no tiene permiso, se responde 404 para no revelar que el recurso existe.
"""
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException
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
