"""Panel del profesor: CRUD de tareas y asignación a alumnos."""
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from ..db import get_db
from ..files import UploadError, delete_submission_files, delete_task_files, read_pdf_upload, store_statement
from ..models import Status, Submission, Task, User
from ..security import csrf_protect, flash, require_admin
from ..storage import StorageError
from ..web import parse_local_datetime, redirect, render

log = logging.getLogger("tasks")
router = APIRouter(prefix="/admin/tareas", dependencies=[Depends(require_admin)])


def _students(db: Session) -> list[User]:
    return list(db.scalars(select(User).where(User.role == "student").order_by(User.full_name, User.username)))


def _get_task(db: Session, task_id: int) -> Task:
    task = db.get(Task, task_id, options=[selectinload(Task.submissions).selectinload(Submission.student)])
    if not task:
        raise HTTPException(status_code=404, detail="Tarea no encontrada.")
    return task


def _form_ctx(db: Session, task: Task | None, form: dict, error: str | None = None) -> dict:
    locked = set()
    if task:
        locked = {s.student_id for s in task.submissions if s.status != Status.PENDIENTE}
    return {"task": task, "form": form, "students": _students(db), "locked": locked, "error": error}


def _parse_fields(title: str, description: str, subject: str, due_date: str) -> tuple[dict, str | None]:
    form = {"title": title.strip(), "description": description.strip(), "subject": subject.strip(), "due_raw": due_date}
    if not form["title"]:
        return form, "El título es obligatorio."
    try:
        form["due_date"] = parse_local_datetime(due_date)
    except ValueError:
        return form, "La fecha límite no es válida."
    return form, None


@router.get("")
def tasks_list(request: Request, db: Session = Depends(get_db)):
    tasks = db.scalars(select(Task).order_by(Task.created_at.desc())).all()
    rows = db.execute(select(Submission.task_id, Submission.status, func.count()).group_by(Submission.task_id, Submission.status))
    stats: dict[int, dict[str, int]] = {}
    for task_id, status, n in rows:
        stats.setdefault(task_id, {})[status] = n
    grade_rows = db.execute(
        select(Submission.task_id, func.avg(Submission.correction_score), func.count(Submission.correction_score))
        .where(Submission.correction_score.is_not(None))
        .group_by(Submission.task_id)
    )
    grades: dict[int, dict[str, float | int]] = {}
    task_means: list[float] = []
    for task_id, mean, count in grade_rows:
        grades[task_id] = {"mean": float(mean), "count": int(count)}
        task_means.append(float(mean))
    general_grade = sum(task_means) / len(task_means) if task_means else None
    return render(request, "admin/tasks.html", {
        "tasks": tasks, "stats": stats, "grades": grades, "general_grade": general_grade,
        "graded_task_count": len(task_means),
    })


@router.get("/nueva")
def task_new_form(request: Request, db: Session = Depends(get_db)):
    return render(request, "admin/task_form.html", _form_ctx(db, None, {"student_ids": []}))


@router.post("/nueva", dependencies=[Depends(csrf_protect)])
def task_create(
    request: Request,
    title: str = Form(""),
    description: str = Form(""),
    subject: str = Form(""),
    due_date: str = Form(""),
    student_ids: list[int] = Form([]),
    statement: UploadFile | None = File(None),
    db: Session = Depends(get_db),
):
    form, error = _parse_fields(title, description, subject, due_date)
    form["student_ids"] = student_ids
    pdf = None
    if not error and statement is not None and statement.filename:
        try:
            pdf = read_pdf_upload(statement)
        except UploadError as exc:
            error = str(exc)
    if error:
        return render(request, "admin/task_form.html", _form_ctx(db, None, form, error), 400)

    task = Task(
        title=form["title"][:200],
        description=form["description"] or None,
        subject=form["subject"][:120] or None,
        due_date=form["due_date"],
    )
    db.add(task)
    db.flush()
    valid_ids = {s.id for s in _students(db)}
    for sid in set(student_ids) & valid_ids:
        db.add(Submission(task_id=task.id, student_id=sid))
    try:
        if pdf:
            store_statement(task, *pdf)
        db.commit()
    except StorageError:
        db.rollback()
        log.exception("Error guardando el enunciado")
        return render(
            request, "admin/task_form.html", _form_ctx(db, None, form, "No se pudo guardar el PDF. Inténtalo de nuevo."), 502
        )
    flash(request, f"Tarea «{task.title}» creada y asignada a {len(set(student_ids) & valid_ids)} alumno(s).")
    return redirect(f"/admin/tareas/{task.id}")


@router.get("/{task_id}")
def task_detail(request: Request, task_id: int, db: Session = Depends(get_db)):
    task = _get_task(db, task_id)
    subs = sorted(task.submissions, key=lambda s: s.student.display_name.lower())
    return render(request, "admin/task_detail.html", {"task": task, "subs": subs})


@router.get("/{task_id}/editar")
def task_edit_form(request: Request, task_id: int, db: Session = Depends(get_db)):
    task = _get_task(db, task_id)
    form = {
        "title": task.title,
        "description": task.description or "",
        "subject": task.subject or "",
        "due_date": task.due_date,
        "student_ids": [s.student_id for s in task.submissions],
    }
    return render(request, "admin/task_form.html", _form_ctx(db, task, form))


@router.post("/{task_id}/editar", dependencies=[Depends(csrf_protect)])
def task_update(
    request: Request,
    task_id: int,
    title: str = Form(""),
    description: str = Form(""),
    subject: str = Form(""),
    due_date: str = Form(""),
    student_ids: list[int] = Form([]),
    statement: UploadFile | None = File(None),
    db: Session = Depends(get_db),
):
    task = _get_task(db, task_id)
    form, error = _parse_fields(title, description, subject, due_date)
    form["student_ids"] = student_ids
    pdf = None
    if not error and statement is not None and statement.filename:
        try:
            pdf = read_pdf_upload(statement)
        except UploadError as exc:
            error = str(exc)
    if error:
        return render(request, "admin/task_form.html", _form_ctx(db, task, form, error), 400)

    task.title, task.description = form["title"][:200], form["description"] or None
    task.subject, task.due_date = form["subject"][:120] or None, form["due_date"]

    wanted = set(student_ids) & {s.id for s in _students(db)}
    current = {s.student_id: s for s in task.submissions}
    kept_locked = []
    for sid, sub in current.items():
        if sid not in wanted:
            if sub.status == Status.PENDIENTE:
                db.delete(sub)
            else:
                kept_locked.append(sub.student.display_name)
    for sid in wanted - current.keys():
        db.add(Submission(task_id=task.id, student_id=sid))
    try:
        if pdf:
            store_statement(task, *pdf)
        db.commit()
    except StorageError:
        db.rollback()
        log.exception("Error guardando el enunciado")
        flash(request, "No se pudo guardar el PDF del enunciado. El resto de cambios no se ha aplicado.", "error")
        return redirect(f"/admin/tareas/{task.id}/editar")
    flash(request, "Tarea guardada.")
    if kept_locked:
        flash(
            request,
            "No se ha quitado la tarea a quienes ya la entregaron: " + ", ".join(kept_locked) + ".",
            "warn",
        )
    return redirect(f"/admin/tareas/{task.id}")


@router.post("/{task_id}/borrar", dependencies=[Depends(csrf_protect)])
def task_delete(request: Request, task_id: int, db: Session = Depends(get_db)):
    task = _get_task(db, task_id)
    delete_task_files(task)
    title = task.title
    db.delete(task)
    db.commit()
    flash(request, f"Tarea «{title}» eliminada (incluidas sus entregas y correcciones).")
    return redirect("/admin/tareas")


@router.post("/{task_id}/quitar/{submission_id}", dependencies=[Depends(csrf_protect)])
def task_unassign(request: Request, task_id: int, submission_id: int, db: Session = Depends(get_db)):
    """Quita la tarea a un alumno aunque ya la haya entregado (borra su entrega)."""
    sub = db.get(Submission, submission_id)
    if not sub or sub.task_id != task_id:
        raise HTTPException(status_code=404, detail="Entrega no encontrada.")
    delete_submission_files(sub)
    db.delete(sub)
    db.commit()
    flash(request, "Asignación y entrega eliminadas.")
    return redirect(f"/admin/tareas/{task_id}")
