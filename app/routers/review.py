"""Panel del profesor: lista de entregas, revisión, envío y diagnóstico del servidor."""
from __future__ import annotations

import logging
import time

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from ..config import settings
from ..db import get_db
from ..files import PDF, TEX, UploadError, new_key, read_pdf_upload, read_tex_upload
from ..jobs import enqueue_correction, invalidate_jobs
from ..latex import check_tex, compile_tex, inject_macros, latex_available
from ..mailer import MailError, mail_provider, send_correction_ready, send_email
from ..models import STATUS_LABELS, JobStatus, Status, Submission, Task, User, utcnow
from ..samples import SAMPLE_TEX
from ..security import csrf_protect, flash, require_admin
from ..storage import StorageError, all_buckets, get_storage
from ..web import redirect, render

log = logging.getLogger("review")
router = APIRouter(prefix="/admin", dependencies=[Depends(require_admin)])


def _get_sub(db: Session, submission_id: int) -> Submission:
    sub = db.get(
        Submission,
        submission_id,
        options=[selectinload(Submission.task), selectinload(Submission.student), selectinload(Submission.jobs)],
    )
    if not sub:
        raise HTTPException(status_code=404, detail="Entrega no encontrada.")
    return sub


# --------------------------------------------------------------------------- lista
@router.get("/entregas")
def submissions_list(
    request: Request,
    estado: str = "",
    tarea: int | None = None,
    alumno: int | None = None,
    db: Session = Depends(get_db),
):
    q = (
        select(Submission)
        .join(Task)
        .join(User, Submission.student_id == User.id)
        .options(selectinload(Submission.task), selectinload(Submission.student))
    )
    if estado == "corrigiendo":  # agrupa «en cola» y «corrigiendo»
        q = q.where(Submission.status.in_(Status.IN_PROGRESS))
    elif estado in Status.ALL:
        q = q.where(Submission.status == estado)
    if tarea:
        q = q.where(Submission.task_id == tarea)
    if alumno:
        q = q.where(Submission.student_id == alumno)
    subs = db.scalars(q.order_by(Submission.updated_at.desc()).limit(500)).all()
    return render(
        request,
        "admin/submissions.html",
        {
            "subs": subs,
            "estado": estado,
            "tarea": tarea,
            "alumno": alumno,
            "labels": STATUS_LABELS,
            "tasks": db.scalars(select(Task).order_by(Task.title)).all(),
            "students": db.scalars(select(User).where(User.role == "student").order_by(User.full_name)).all(),
        },
    )


# --------------------------------------------------------------------------- revisión
@router.get("/entregas/{submission_id}")
def review(request: Request, submission_id: int, db: Session = Depends(get_db)):
    sub = _get_sub(db, submission_id)
    active = next((j for j in sub.jobs if j.status in (JobStatus.QUEUED, JobStatus.RUNNING)), None)
    return render(
        request,
        "admin/review.html",
        {
            "sub": sub,
            "task": sub.task,
            "student": sub.student,
            "jobs": sub.jobs[:10],
            "active_job": active,
            "busy": sub.status in Status.IN_PROGRESS,
            "can_send": bool(sub.correction_pdf_key) and sub.status not in Status.IN_PROGRESS,
        },
    )


@router.get("/entregas/{submission_id}/estado")
def review_status(submission_id: int, db: Session = Depends(get_db)):
    sub = db.get(Submission, submission_id)
    if not sub:
        raise HTTPException(status_code=404, detail="Entrega no encontrada.")
    return {"status": sub.status, "label": sub.status_label}


@router.post("/entregas/{submission_id}/enviar", dependencies=[Depends(csrf_protect)])
def send_correction(request: Request, submission_id: int, db: Session = Depends(get_db)):
    sub = _get_sub(db, submission_id)
    back = f"/admin/entregas/{sub.id}"
    if not sub.correction_pdf_key or sub.status in Status.IN_PROGRESS:
        flash(request, "No hay una corrección lista para enviar.", "error")
        return redirect(back)
    student = sub.student
    note = ""
    if student.email:
        try:
            really_sent = send_correction_ready(student.display_name, student.email, sub.task.title)
        except MailError as exc:
            log.warning("Fallo enviando correo de la entrega %s: %s", sub.id, exc)
            flash(request, f"No se ha enviado: {exc}. La corrección sigue pendiente de envío.", "error")
            return redirect(back)
        note = f" Aviso enviado a {student.email}." if really_sent else " (Correo SIMULADO: no hay proveedor de correo configurado.)"
    else:
        note = " El alumno no tiene correo: no se le ha avisado, pero ya puede verla en su panel."
    resend = sub.status == Status.ENVIADA
    sub.status, sub.sent_at = Status.ENVIADA, utcnow()
    db.commit()
    flash(request, ("Corrección reenviada." if resend else "Corrección enviada al alumno.") + note, "ok" if student.email else "warn")
    return redirect(back)


@router.post("/entregas/{submission_id}/regenerar", dependencies=[Depends(csrf_protect)])
def regenerate(request: Request, submission_id: int, instructions: str = Form(""), db: Session = Depends(get_db)):
    sub = _get_sub(db, submission_id)
    if not sub.solution_key:
        flash(request, "El alumno todavía no ha entregado nada.", "error")
        return redirect(f"/admin/entregas/{sub.id}")
    enqueue_correction(db, sub, instructions=instructions[:5000])
    flash(request, "Regenerando la corrección" + (" con tus indicaciones." if instructions.strip() else "."), "info")
    return redirect(f"/admin/entregas/{sub.id}")


@router.post("/entregas/{submission_id}/subir-correccion", dependencies=[Depends(csrf_protect)])
def upload_manual_pdf(request: Request, submission_id: int, pdf: UploadFile | None = File(None), db: Session = Depends(get_db)):
    sub = _get_sub(db, submission_id)
    back = f"/admin/entregas/{sub.id}"
    try:
        data, _ = read_pdf_upload(pdf)
        key = new_key(f"entrega-{sub.id}", "pdf")
        get_storage().upload(settings.bucket_correcciones, key, data, PDF)
    except UploadError as exc:
        flash(request, str(exc), "error")
        return redirect(back)
    except StorageError:
        log.exception("Error subiendo la corrección manual")
        flash(request, "No se pudo guardar el PDF. Inténtalo de nuevo.", "error")
        return redirect(back)
    old = sub.correction_pdf_key
    invalidate_jobs(db, sub)  # una corrección automática en curso ya no debe sobrescribir esta
    sub.correction_pdf_key, sub.correction_source = key, "manual"
    sub.correction_ready_at, sub.error_message = utcnow(), None
    sub.correction_score = None
    sub.status = Status.REVISION
    db.commit()
    if old:
        get_storage().delete(settings.bucket_correcciones, [old])
    flash(request, "PDF de corrección sustituido. Revísalo y pulsa «Enviar» cuando quieras.")
    return redirect(back)


@router.post("/entregas/{submission_id}/subir-tex", dependencies=[Depends(csrf_protect)])
def upload_tex(request: Request, submission_id: int, tex: UploadFile | None = File(None), db: Session = Depends(get_db)):
    sub = _get_sub(db, submission_id)
    back = f"/admin/entregas/{sub.id}"
    try:
        text = read_tex_upload(tex)
    except UploadError as exc:
        flash(request, str(exc), "error")
        return redirect(back)
    problems = check_tex(text)
    if problems:
        flash(request, "El .tex no supera el filtro de seguridad: " + " ".join(problems), "error")
        return redirect(back)
    key = new_key(f"entrega-{sub.id}/tex-subido", "tex")
    try:
        get_storage().upload(settings.bucket_correcciones, key, text.encode("utf-8"), TEX)
    except StorageError:
        flash(request, "No se pudo guardar el .tex. Inténtalo de nuevo.", "error")
        return redirect(back)
    enqueue_correction(db, sub, kind="compile", tex_key=key)
    flash(request, "Compilando tu .tex… La página se actualizará sola.", "info")
    return redirect(back)


# --------------------------------------------------------------------------- diagnóstico
@router.get("/diagnostico")
def diagnostics(request: Request, db: Session = Depends(get_db)):
    checks = []
    try:
        db.execute(select(1))
        checks.append(("Base de datos", True, db.get_bind().dialect.name))
    except Exception as exc:  # pragma: no cover
        checks.append(("Base de datos", False, str(exc)))
    storage = get_storage()
    try:
        key = new_key("diagnostico", "txt")
        storage.upload(settings.bucket_correcciones, key, b"ok", "text/plain")
        ok = storage.download(settings.bucket_correcciones, key) == b"ok"
        storage.delete(settings.bucket_correcciones, [key])
        kind = {"supabase": "Supabase Storage", "db": "Base de datos (MariaDB)"}.get(settings.storage_backend, "LOCAL (solo para desarrollo: en Render se pierde al reiniciar)")
        checks.append(("Almacenamiento", ok, f"{kind} · buckets: {', '.join(all_buckets())}"))
    except Exception as exc:
        checks.append(("Almacenamiento", False, str(exc)[:300]))
    checks.append(("Gemini", bool(settings.gemini_api_key), f"modelo {settings.gemini_model}" + ("" if settings.gemini_api_key else " · falta GEMINI_API_KEY")))
    provider = mail_provider()
    detail = {"google_script": "tu Gmail (Google Apps Script)", "gmail": f"API de Gmail · remitente {settings.gmail_sender}", "resend": f"Resend · remitente {settings.mail_from}"}.get(
        provider, "sin configurar: los correos se simulan")
    checks.append(("Correo", provider != "simulado", detail))
    checks.append(("LaTeX (latexmk)", latex_available(), settings.latexmk_path))
    checks.append(("BASE_URL", settings.base_url.startswith("https://"), settings.base_url))
    return render(request, "admin/diagnostics.html", {"checks": checks, "result": request.session.pop("diag", None)})


@router.post("/diagnostico/latex", dependencies=[Depends(csrf_protect)])
def diagnostics_latex(request: Request):
    t0 = time.monotonic()
    res = compile_tex(inject_macros(SAMPLE_TEX, "Alumno de Prueba", "Diagnóstico"))
    secs = time.monotonic() - t0
    request.session["diag"] = (
        ["ok", f"LaTeX compilado correctamente en {secs:.1f} s ({len(res.pdf) // 1024} KB)."]
        if res.ok
        else ["error", f"Falló la compilación ({secs:.1f} s):\n{res.errors[:3000]}"]
    )
    return redirect("/admin/diagnostico")


@router.post("/diagnostico/gemini", dependencies=[Depends(csrf_protect)])
def diagnostics_gemini(request: Request):
    try:
        from ..ai import GeminiCorrector

        g = GeminiCorrector()
        t0 = time.monotonic()
        resp = g.client.models.generate_content(model=g.model, contents="Responde solo con la palabra: listo")
        request.session["diag"] = ["ok", f"Gemini ({g.model}) respondió «{(resp.text or '').strip()[:50]}» en {time.monotonic() - t0:.1f} s."]
    except Exception as exc:
        request.session["diag"] = ["error", f"Gemini falló: {exc}"[:1000]]
    return redirect("/admin/diagnostico")


@router.post("/diagnostico/correo", dependencies=[Depends(csrf_protect)])
def diagnostics_mail(request: Request, to: str = Form("")):
    try:
        sent = send_email(to.strip(), f"Prueba de {settings.app_name}", "<p>Correo de prueba: el envío de correos funciona.</p>",
                          "Correo de prueba: el envío de correos funciona.")
        request.session["diag"] = ["ok" if sent else "warn", f"Correo de prueba {'enviado' if sent else 'SIMULADO (sin proveedor de correo)'} a {to}."]
    except MailError as exc:
        request.session["diag"] = ["error", str(exc)]
    return redirect("/admin/diagnostico")
