"""Encolado de trabajos de corrección (cola simple en base de datos)."""
from __future__ import annotations

from sqlalchemy import update
from sqlalchemy.orm import Session

from .models import CorrectionJob, JobStatus, Status, Submission, utcnow

# El worker se registra aquí al arrancar para despertarse en cuanto hay trabajo.
_wake_callbacks: list = []


def on_enqueue(callback) -> None:
    _wake_callbacks.append(callback)


def invalidate_jobs(db: Session, sub: Submission) -> None:
    """Sube la versión de la entrega: cualquier trabajo anterior (en cola o en curso) queda obsoleto."""
    sub.job_version += 1
    db.execute(
        update(CorrectionJob)
        .where(CorrectionJob.submission_id == sub.id, CorrectionJob.status == JobStatus.QUEUED)
        .values(status=JobStatus.CANCELLED, finished_at=utcnow())
    )


def enqueue_correction(
    db: Session, sub: Submission, kind: str = "generate", instructions: str | None = None, tex_key: str | None = None
) -> CorrectionJob:
    """Encola un trabajo y deja la entrega en estado «entregada (en cola)». Hace commit."""
    invalidate_jobs(db, sub)
    job = CorrectionJob(
        submission_id=sub.id,
        version=sub.job_version,
        kind=kind,
        instructions=(instructions or "").strip() or None,
        tex_key=tex_key,
    )
    sub.status = Status.ENTREGADA
    sub.error_message = None
    sub.correction_score = None
    db.add(job)
    db.commit()
    for cb in _wake_callbacks:
        cb()
    return job
