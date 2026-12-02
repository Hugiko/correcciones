"""Worker en segundo plano (hilos dentro del propio proceso web; la cola vive en la base de datos)."""
from __future__ import annotations

import logging
import threading

from sqlalchemy import select, update

from . import jobs, pipeline
from .config import settings
from .db import SessionLocal
from .models import CorrectionJob, JobStatus, Status, Submission, utcnow

log = logging.getLogger("worker")
RESUMED_MARK = "[reanudado tras reinicio]"


def claim_next_job() -> int | None:
    """Reclama atómicamente el trabajo más antiguo en cola (UPDATE condicional: válido en MariaDB y SQLite)."""
    with SessionLocal() as db:
        for job_id in db.scalars(
            select(CorrectionJob.id).where(CorrectionJob.status == JobStatus.QUEUED).order_by(CorrectionJob.id).limit(5)
        ):
            res = db.execute(
                update(CorrectionJob)
                .where(CorrectionJob.id == job_id, CorrectionJob.status == JobStatus.QUEUED)
                .values(status=JobStatus.RUNNING, started_at=utcnow())
            )
            db.commit()
            if res.rowcount == 1:
                return job_id
    return None


def recover_interrupted_jobs() -> None:
    """Al arrancar: los trabajos que quedaron «en curso» por un reinicio se reencolan una vez; la segunda, fallan."""
    with SessionLocal() as db:
        for job in db.scalars(select(CorrectionJob).where(CorrectionJob.status == JobStatus.RUNNING)):
            sub = db.get(Submission, job.submission_id)
            if RESUMED_MARK in (job.log or ""):
                job.status, job.finished_at = JobStatus.FAILED, utcnow()
                job.error = "Interrumpido dos veces por reinicios del servidor."
                if sub and sub.job_version == job.version:
                    sub.status, sub.error_message = Status.ERROR, job.error
            else:
                job.status = JobStatus.QUEUED
                job.log = ((job.log or "") + "\n" + RESUMED_MARK).strip()
                if sub and sub.job_version == job.version:
                    sub.status = Status.ENTREGADA
            log.warning("Trabajo %s interrumpido: %s", job.id, job.status)
        db.commit()


def run_pending_jobs(limit: int = 100) -> int:
    """Procesa de forma síncrona los trabajos en cola (tests y scripts). Devuelve cuántos procesó."""
    n = 0
    while n < limit and (job_id := claim_next_job()) is not None:
        pipeline.process_job(job_id)
        n += 1
    return n


class Worker:
    def __init__(self) -> None:
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._threads: list[threading.Thread] = []

    def notify(self) -> None:
        self._wake.set()

    def start(self) -> None:
        if self._threads:
            return
        recover_interrupted_jobs()
        jobs.on_enqueue(self.notify)
        self._stop.clear()
        for i in range(settings.worker_threads):
            t = threading.Thread(target=self._loop, name=f"corrector-{i}", daemon=True)
            t.start()
            self._threads.append(t)
        log.info("Worker iniciado con %d hilo(s)", settings.worker_threads)
        self.notify()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        for t in self._threads:
            t.join(timeout=5)
        self._threads.clear()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                job_id = claim_next_job()
            except Exception:
                log.exception("No se pudo consultar la cola (¿base de datos caída?)")
                job_id = None
            if job_id is None:
                self._wake.wait(timeout=10)
                self._wake.clear()
                continue
            try:
                pipeline.process_job(job_id)
            except Exception:
                log.exception("Error inesperado procesando el trabajo %s", job_id)


worker = Worker()
