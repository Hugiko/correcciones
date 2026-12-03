"""Pipeline de corrección: Gemini -> filtro de seguridad -> latexmk -> (arreglo con Gemini y reintento) -> Storage."""
from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from sqlalchemy import select, update

from . import ai
from .config import settings
from .db import SessionLocal
from .files import PDF, TEX, new_key
from .grading import extract_global_score
from .latex import CompileResult, check_tex, compile_tex, inject_macros, latex_escape
from .models import CorrectionJob, JobStatus, Status, Submission, utcnow
from .storage import get_storage

log = logging.getLogger("pipeline")

# Puntos de inyección (los tests los sustituyen por dobles simulados).
AI_FACTORY: Callable[[], ai.Corrector] = ai.default_corrector
COMPILER: Callable[[str], CompileResult] = compile_tex

if settings.demo_ia:  # solo para probar en local (ejecutar_local.bat)
    from .demo import DemoCorrector, demo_compile

    AI_FACTORY, COMPILER = DemoCorrector, demo_compile
    log.warning("MODO DEMOSTRACIÓN: IA y compilación LaTeX simuladas")

_INJECTED_RE = re.compile(r"\\def\\nombrealumno\{.*?(?=\\begin\{document\})")


class PipelineError(RuntimeError):
    pass


@dataclass
class Outcome:
    ok: bool
    tex: str | None = None
    pdf: bytes | None = None
    attempts: int = 0
    log: list[str] = field(default_factory=list)
    error: str | None = None


def strip_injected(tex: str) -> str:
    """Quita las definiciones que añade el sistema (contienen el nombre del alumno: no deben ir a la IA)."""
    return _INJECTED_RE.sub("", tex, count=1)


# --------------------------------------------------------------------------- lógica pura (testeable)
def run_generation(
    corrector: ai.Corrector,
    compiler: Callable[[str], CompileResult],
    *,
    statement_pdf: bytes | None,
    solution_pdf: bytes,
    title: str,
    subject: str | None,
    description: str | None,
    student_name: str,
    instructions: str | None = None,
    previous_tex: str | None = None,
    max_retries: int | None = None,
) -> Outcome:
    max_retries = settings.latex_max_retries if max_retries is None else max_retries
    steps: list[str] = []
    t0 = time.monotonic()
    tex = corrector.generate(
        statement_pdf, solution_pdf, title=title, subject=subject, description=description,
        instructions=instructions, previous_tex=previous_tex,
    )
    steps.append(f"Gemini ({getattr(corrector, 'used_model', settings.gemini_model)}) generó {len(tex)} caracteres de LaTeX en {time.monotonic() - t0:.0f} s.")
    escaped_name = latex_escape(student_name)
    errors = ""
    full = None
    attempt = 0
    for attempt in range(1, max_retries + 2):
        full = inject_macros(tex, student_name, title)
        problems = check_tex(tex)
        if problems:
            errors = "El documento no supera el filtro de seguridad/estructura:\n" + "\n".join(problems)
        else:
            t1 = time.monotonic()
            result = compiler(full)
            if result.ok:
                steps.append(f"Intento {attempt}: compilado correctamente en {time.monotonic() - t1:.0f} s.")
                return Outcome(ok=True, tex=full, pdf=result.pdf, attempts=attempt, log=steps)
            # El nombre del alumno nunca vuelve a la IA, ni siquiera dentro del log de errores.
            errors = (result.errors or "Error desconocido").replace(escaped_name, "\\nombrealumno")
        steps.append(f"Intento {attempt}: fallo.\n{errors[:2000]}")
        if attempt > max_retries:
            break
        t2 = time.monotonic()
        tex = corrector.fix(tex, errors)
        steps.append(f"Gemini devolvió una versión corregida ({len(tex)} caracteres) en {time.monotonic() - t2:.0f} s.")
    return Outcome(
        ok=False, tex=full, attempts=attempt, log=steps,
        error=f"El LaTeX no compiló tras {attempt} intentos. Último error:\n{errors[:1500]}",
    )


def run_compile_only(compiler: Callable[[str], CompileResult], tex: str, student_name: str, title: str) -> Outcome:
    full = inject_macros(strip_injected(tex), student_name, title)
    problems = check_tex(full)
    if problems:
        return Outcome(ok=False, tex=full, attempts=1, log=["Filtro de seguridad: " + " ".join(problems)],
                       error="El .tex no supera el filtro de seguridad:\n" + "\n".join(problems))
    result = compiler(full)
    if result.ok:
        return Outcome(ok=True, tex=full, pdf=result.pdf, attempts=1, log=["Compilado correctamente."])
    return Outcome(ok=False, tex=full, attempts=1, log=[result.errors], error="El .tex no compila:\n" + result.errors[:1500])


# --------------------------------------------------------------------------- ejecución de un trabajo
def _mark_stale(job_id: int) -> None:
    with SessionLocal() as db:
        job = db.get(CorrectionJob, job_id)
        if job:
            job.status, job.finished_at = JobStatus.STALE, utcnow()
            db.commit()


def process_job(job_id: int) -> None:
    storage = get_storage()
    # 1) Cargar datos y pasar a «corrigiendo» solo si el trabajo sigue vigente.
    with SessionLocal() as db:
        job = db.get(CorrectionJob, job_id)
        if job is None:
            return
        sub = job.submission
        res = db.execute(
            update(Submission)
            .where(Submission.id == sub.id, Submission.job_version == job.version)
            .values(status=Status.CORRIGIENDO, updated_at=utcnow())
        )
        db.commit()
        if res.rowcount == 0:
            _mark_stale(job_id)
            return
        ctx = {
            "kind": job.kind, "version": job.version, "sub_id": sub.id, "instructions": job.instructions,
            "tex_key": job.tex_key, "statement_key": sub.task.statement_key, "solution_key": sub.solution_key,
            "previous_tex_key": sub.correction_tex_key, "title": sub.task.title, "subject": sub.task.subject,
            "description": sub.task.description, "student_name": sub.student.display_name,
        }
    log.info("Trabajo %s (%s) para la entrega %s", job_id, ctx["kind"], ctx["sub_id"])

    # 2) Trabajo pesado, fuera de cualquier transacción.
    try:
        if ctx["kind"] == "compile":
            tex = storage.download(settings.bucket_correcciones, ctx["tex_key"]).decode("utf-8")
            outcome = run_compile_only(COMPILER, tex, ctx["student_name"], ctx["title"])
        else:
            if not ctx["solution_key"]:
                raise PipelineError("La entrega no tiene archivo de solución.")
            statement = storage.download(settings.bucket_enunciados, ctx["statement_key"]) if ctx["statement_key"] else None
            solution = storage.download(settings.bucket_entregas, ctx["solution_key"])
            previous = None
            if ctx["instructions"] and ctx["previous_tex_key"]:
                previous = strip_injected(storage.download(settings.bucket_correcciones, ctx["previous_tex_key"]).decode("utf-8"))
            outcome = run_generation(
                AI_FACTORY(), COMPILER, statement_pdf=statement, solution_pdf=solution, title=ctx["title"],
                subject=ctx["subject"], description=ctx["description"], student_name=ctx["student_name"],
                instructions=ctx["instructions"], previous_tex=previous,
            )
    except Exception as exc:  # cualquier fallo acaba en estado «error» visible para el profesor
        log.exception("Fallo en el trabajo %s", job_id)
        outcome = Outcome(ok=False, error=f"{exc.__class__.__name__}: {exc}", log=[f"Excepción: {exc}"])

    _save_outcome(job_id, ctx, outcome)


def _save_outcome(job_id: int, ctx: dict, outcome: Outcome) -> None:
    storage = get_storage()
    bucket = settings.bucket_correcciones
    prefix = f"entrega-{ctx['sub_id']}"
    uploaded: list[str] = []
    try:
        if outcome.ok:
            pdf_key, tex_key = new_key(prefix, "pdf"), new_key(prefix, "tex")
            storage.upload(bucket, pdf_key, outcome.pdf, PDF)
            uploaded.append(pdf_key)
            storage.upload(bucket, tex_key, outcome.tex.encode("utf-8"), TEX)
            uploaded.append(tex_key)
            values = {
                "status": Status.REVISION, "correction_pdf_key": pdf_key, "correction_tex_key": tex_key,
                "correction_source": "tex" if ctx["kind"] == "compile" else "ia", "correction_ready_at": utcnow(),
                "correction_score": extract_global_score(outcome.tex), "error_message": None, "failed_tex_key": None,
            }
        else:
            failed_key = None
            if outcome.tex:
                failed_key = new_key(prefix, "tex")
                storage.upload(bucket, failed_key, outcome.tex.encode("utf-8"), TEX)
                uploaded.append(failed_key)
            values = {
                "status": Status.ERROR, "correction_score": None,
                "error_message": (outcome.error or "Error desconocido")[:4000], "failed_tex_key": failed_key,
            }
    except Exception as exc:
        log.exception("No se pudo guardar el resultado del trabajo %s", job_id)
        try:
            storage.delete(bucket, uploaded)
        except Exception:  # pragma: no cover
            pass
        uploaded.clear()
        values = {"status": Status.ERROR, "error_message": f"No se pudo guardar el resultado en el almacenamiento: {exc}"}
        outcome.ok = False
        outcome.error = values["error_message"]

    with SessionLocal() as db:
        old = db.execute(
            select(Submission.correction_pdf_key, Submission.correction_tex_key, Submission.failed_tex_key).where(
                Submission.id == ctx["sub_id"]
            )
        ).one_or_none()
        res = db.execute(
            update(Submission)
            .where(Submission.id == ctx["sub_id"], Submission.job_version == ctx["version"])
            .values(**values, updated_at=utcnow())
        )
        stale = res.rowcount == 0
        job = db.get(CorrectionJob, job_id)
        if job:
            job.status = JobStatus.STALE if stale else (JobStatus.DONE if outcome.ok else JobStatus.FAILED)
            job.attempts = outcome.attempts
            job.log = "\n\n".join(outcome.log)[-60000:]
            job.error = outcome.error
            job.finished_at = utcnow()
        db.commit()

    # 3) Limpieza de archivos que ya no se usan.
    if stale:
        storage.delete(bucket, uploaded)
        log.info("Trabajo %s descartado: la entrega cambió mientras se corregía", job_id)
    elif old:
        replaced = [k for k, field_name in zip(old, ("correction_pdf_key", "correction_tex_key", "failed_tex_key"))
                    if k and field_name in values and values[field_name] != k]
        storage.delete(bucket, replaced)
    log.info("Trabajo %s terminado: %s", job_id, "OK" if outcome.ok and not stale else ("descartado" if stale else "ERROR"))
