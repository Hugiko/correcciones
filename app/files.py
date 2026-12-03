"""Validación de subidas y gestión de los archivos de tareas y entregas."""
from __future__ import annotations

import io
import logging
import re
import unicodedata
import uuid

from fastapi import UploadFile
from pypdf import PdfReader

from .config import settings
from .models import Submission, Task
from .storage import get_storage

log = logging.getLogger("files")

PDF_MIME_TYPES = {"application/pdf", "application/x-pdf", "application/acrobat"}
PDF = "application/pdf"
TEX = "text/plain; charset=utf-8"


class UploadError(ValueError):
    """Error de validación mostrado al usuario."""


def new_key(prefix: str, ext: str) -> str:
    return f"{prefix}/{uuid.uuid4().hex}.{ext}"


def safe_filename(name: str | None, default: str = "archivo.pdf") -> str:
    """Nombre legible para descargas (sin rutas ni caracteres problemáticos)."""
    name = (name or "").replace("\\", "/").rsplit("/", 1)[-1]
    name = unicodedata.normalize("NFC", name)
    name = re.sub(r"[^\w.\- ()áéíóúÁÉÍÓÚñÑüÜ]", "_", name).strip(" .")
    return name[:120] or default


def read_upload(upload: UploadFile | None, max_bytes: int | None = None) -> bytes:
    """Lee el archivo por trozos y corta en cuanto supera el máximo."""
    if upload is None or not upload.filename:
        raise UploadError("No se ha seleccionado ningún archivo.")
    max_bytes = max_bytes or settings.max_upload_bytes
    chunks, total = [], 0
    while chunk := upload.file.read(1024 * 1024):
        total += len(chunk)
        if total > max_bytes:
            raise UploadError(f"El archivo supera el tamaño máximo de {max_bytes // (1024 * 1024)} MB.")
        chunks.append(chunk)
    if total == 0:
        raise UploadError("El archivo está vacío.")
    return b"".join(chunks)


def validate_pdf(data: bytes, filename: str | None, content_type: str | None) -> int:
    """Comprueba MIME declarado, extensión, cabecera real %PDF- y que se pueda abrir. Devuelve nº de páginas."""
    ctype = (content_type or "").split(";")[0].strip().lower()
    if ctype not in PDF_MIME_TYPES:
        raise UploadError("Solo se admiten archivos PDF (tipo de archivo no válido).")
    if not (filename or "").lower().endswith(".pdf"):
        raise UploadError("El archivo debe tener extensión .pdf.")
    # La especificación PDF permite basura antes de la cabecera, pero dentro de los primeros 1024 bytes.
    if b"%PDF-" not in data[:1024]:
        raise UploadError("El archivo no es un PDF válido (cabecera incorrecta).")
    try:
        reader = PdfReader(io.BytesIO(data), strict=False)
        if reader.is_encrypted and not reader.decrypt(""):
            raise UploadError("El PDF está protegido con contraseña. Súbelo sin protección.")
        pages = len(reader.pages)
    except UploadError:
        raise
    except Exception as exc:  # pypdf lanza muchos tipos distintos
        log.info("PDF rechazado: %s", exc)
        raise UploadError("El PDF está dañado o no se puede leer.") from exc
    if pages == 0:
        raise UploadError("El PDF no tiene páginas.")
    return pages


def read_pdf_upload(upload: UploadFile | None) -> tuple[bytes, str]:
    data = read_upload(upload)
    validate_pdf(data, upload.filename, upload.content_type)
    return data, safe_filename(upload.filename)


def read_tex_upload(upload: UploadFile | None) -> str:
    data = read_upload(upload, max_bytes=2 * 1024 * 1024)
    if not (upload.filename or "").lower().endswith(".tex"):
        raise UploadError("El archivo debe tener extensión .tex.")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise UploadError("El .tex debe estar codificado en UTF-8.") from exc
    if "\\documentclass" not in text or "\\end{document}" not in text:
        raise UploadError("El .tex debe ser un documento completo (\\documentclass … \\end{document}).")
    return text


# --------------------------------------------------------------------------- operaciones de almacenamiento
def store_statement(task: Task, data: bytes, filename: str) -> None:
    storage = get_storage()
    key = new_key(f"tarea-{task.id}", "pdf")
    storage.upload(settings.bucket_enunciados, key, data, PDF)
    old = task.statement_key
    task.statement_key, task.statement_filename = key, filename
    if old:
        storage.delete(settings.bucket_enunciados, [old])


def store_solution(sub: Submission, data: bytes, filename: str) -> None:
    storage = get_storage()
    key = new_key(f"entrega-{sub.id}", "pdf")
    storage.upload(settings.bucket_entregas, key, data, PDF)
    old = sub.solution_key
    sub.solution_key, sub.solution_filename = key, filename
    if old:
        storage.delete(settings.bucket_entregas, [old])


def _safe_delete(bucket: str, keys: list[str | None]) -> None:
    keys = [k for k in keys if k]
    if not keys:
        return
    try:
        get_storage().delete(bucket, keys)
    except Exception:  # no bloquear un borrado en BD por un fallo de almacenamiento
        log.exception("Error borrando %s de %s", keys, bucket)


def discard_correction(sub: Submission) -> None:
    """Borra la corrección actual (p. ej. porque el alumno ha subido otra versión)."""
    _safe_delete(settings.bucket_correcciones, [sub.correction_pdf_key, sub.correction_tex_key, sub.failed_tex_key])
    sub.correction_pdf_key = sub.correction_tex_key = sub.failed_tex_key = None
    sub.correction_source = sub.correction_ready_at = None
    sub.correction_score = None


def delete_submission_files(sub: Submission) -> None:
    _safe_delete(settings.bucket_entregas, [sub.solution_key])
    tex_keys = [j.tex_key for j in sub.jobs]
    _safe_delete(
        settings.bucket_correcciones,
        [sub.correction_pdf_key, sub.correction_tex_key, sub.failed_tex_key, *tex_keys],
    )


def delete_task_files(task: Task) -> None:
    for sub in task.submissions:
        delete_submission_files(sub)
    _safe_delete(settings.bucket_enunciados, [task.statement_key])
