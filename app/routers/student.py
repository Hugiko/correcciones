"""Panel del alumno: sus tareas, entregas y correcciones."""
from __future__ import annotations

import logging

from fastapi import APIRouter, BackgroundTasks, Depends, File, HTTPException, Request, UploadFile
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from ..db import get_db
from ..files import UploadError, discard_correction, read_pdf_upload, store_solution
from ..jobs import enqueue_correction
from ..config import settings
from ..models import Status, Submission, Task, User, utcnow
from ..mailer import MailError, send_submission_received
from ..security import csrf_protect, flash, require_student
from ..storage import StorageError
from ..web import redirect, render

log = logging.getLogger("student")
router = APIRouter(prefix="/alumno")


def _notify_teacher_submission(student_name: str, task_title: str, submission_id: int, resubmission: bool) -> None:
    if not settings.teacher_notification_email:
        log.warning("Aviso de entrega no enviado: falta TEACHER_NOTIFICATION_EMAIL")
        return
    try:
        sent = send_submission_received(
            settings.teacher_notification_email, student_name, task_title, submission_id, resubmission=resubmission
        )
        if not sent:
            log.info("Aviso de entrega simulado para %s", settings.teacher_notification_email)
    except MailError as exc:
        log.warning("No se pudo avisar al profesor de la entrega %s: %s", submission_id, exc)


def get_own_submission(db: Session, submission_id: int, user: User) -> Submission:
    """Un alumno solo puede ver sus propias entregas: cualquier otra cosa es 404."""
    sub = db.get(Submission, submission_id, options=[selectinload(Submission.task)])
    if not sub or sub.student_id != user.id:
        raise HTTPException(status_code=404, detail="Tarea no encontrada.")
    return sub


@router.get("")
def my_tasks(request: Request, user: User = Depends(require_student), db: Session = Depends(get_db)):
    subs = db.scalars(
        select(Submission)
        .join(Task)
        .where(Submission.student_id == user.id)
        .options(selectinload(Submission.task))
        .order_by(Task.due_date.is_(None), Task.due_date, Task.created_at.desc())
    ).all()
    pending_count = sum(sub.status == Status.PENDIENTE for sub in subs)
    overdue_count = sum(
        sub.status == Status.PENDIENTE and sub.task.due_date is not None and sub.task.due_date < utcnow()
        for sub in subs
    )
    grades = [sub.correction_score for sub in subs if sub.status == Status.ENVIADA and sub.correction_score is not None]
    average_grade = sum(grades) / len(grades) if grades else None
    return render(request, "student/tasks.html", {
        "subs": subs, "pending_count": pending_count, "overdue_count": overdue_count,
        "average_grade": average_grade, "graded_count": len(grades),
    })


@router.get("/tareas/{submission_id}")
def task_detail(request: Request, submission_id: int, user: User = Depends(require_student), db: Session = Depends(get_db)):
    sub = get_own_submission(db, submission_id, user)
    return render(request, "student/task.html", {"sub": sub, "task": sub.task})


@router.post("/tareas/{submission_id}/entregar", dependencies=[Depends(csrf_protect)])
def upload_solution(
    request: Request,
    background_tasks: BackgroundTasks,
    submission_id: int,
    solution: UploadFile | None = File(None),
    user: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    sub = get_own_submission(db, submission_id, user)
    back = f"/alumno/tareas/{sub.id}"
    if not sub.can_resubmit:
        flash(request, "Esta tarea ya está corregida: no se puede volver a entregar.", "error")
        return redirect(back)
    try:
        data, filename = read_pdf_upload(solution)
        store_solution(sub, data, filename)
    except UploadError as exc:
        flash(request, str(exc), "error")
        return redirect(back)
    except StorageError:
        log.exception("Error guardando la entrega %s", sub.id)
        flash(request, "No se pudo guardar el archivo. Inténtalo de nuevo en unos minutos.", "error")
        return redirect(back)

    first = sub.upload_count == 0
    sub.solution_uploaded_at = utcnow()
    sub.upload_count += 1
    discard_correction(sub)  # la corrección anterior (si la había) ya no corresponde a esta entrega
    enqueue_correction(db, sub)  # hace commit y avisa al worker
    background_tasks.add_task(
        _notify_teacher_submission, user.display_name, sub.task.title, sub.id, not first
    )
    flash(
        request,
        ("¡Entrega recibida!" if first else "Entrega sustituida por la nueva versión.")
        + " Te avisaremos por correo cuando tu profesor revise la corrección.",
    )
    return redirect(back)
