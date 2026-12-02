"""Panel del profesor: inicio y CRUD de alumnos."""
from __future__ import annotations

import re
import secrets

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session, selectinload

from ..db import get_db
from ..files import delete_submission_files
from ..models import Status, Submission, User
from ..security import csrf_protect, flash, hash_password, password_problem, require_admin
from ..web import redirect, render

router = APIRouter(prefix="/admin", dependencies=[Depends(require_admin)])

USERNAME_RE = re.compile(r"^[a-z0-9._-]{3,64}$")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


# --------------------------------------------------------------------------- inicio
@router.get("")
def dashboard(request: Request, db: Session = Depends(get_db)):
    counts = dict(db.execute(select(Submission.status, func.count()).group_by(Submission.status)).all())
    base = select(Submission).options(selectinload(Submission.task), selectinload(Submission.student))
    to_review = db.scalars(
        base.where(Submission.status == Status.REVISION).order_by(Submission.correction_ready_at)
    ).all()
    errors = db.scalars(base.where(Submission.status == Status.ERROR).order_by(Submission.updated_at.desc())).all()
    in_progress = db.scalars(
        base.where(Submission.status.in_(Status.IN_PROGRESS)).order_by(Submission.solution_uploaded_at)
    ).all()
    n_students = db.scalar(select(func.count()).select_from(User).where(User.role == "student")) or 0
    return render(
        request,
        "admin/dashboard.html",
        {
            "counts": counts,
            "to_review": to_review,
            "errors": errors,
            "in_progress": in_progress,
            "n_students": n_students,
            "Status": Status,
        },
    )


# --------------------------------------------------------------------------- alumnos
def _get_student(db: Session, student_id: int) -> User:
    student = db.get(User, student_id)
    if not student or student.role != "student":
        raise HTTPException(status_code=404, detail="Alumno no encontrado.")
    return student


def _validate_student(db: Session, username: str, email: str, exclude_id: int | None = None) -> str | None:
    if not USERNAME_RE.match(username):
        return "El usuario debe tener 3–64 caracteres: letras minúsculas, números, punto, guion o guion bajo."
    q = select(User.id).where(func.lower(User.username) == username)
    if exclude_id:
        q = q.where(User.id != exclude_id)
    if db.scalar(q):
        return "Ya existe un usuario con ese nombre."
    if email and not EMAIL_RE.match(email):
        return "El correo electrónico no parece válido."
    return None


@router.get("/alumnos")
def students_list(request: Request, db: Session = Depends(get_db)):
    students = db.scalars(select(User).where(User.role == "student").order_by(User.full_name, User.username)).all()
    stats = {
        sid: {"total": total, "pending": pending or 0}
        for sid, total, pending in db.execute(
            select(
                Submission.student_id,
                func.count(),
                func.sum(case((Submission.status == Status.PENDIENTE, 1), else_=0)),
            ).group_by(Submission.student_id)
        ).all()
    }
    return render(request, "admin/students.html", {"students": students, "stats": stats})


@router.get("/alumnos/nuevo")
def student_new_form(request: Request):
    return render(request, "admin/student_form.html", {"student": None, "form": {"active": True}})


@router.post("/alumnos/nuevo", dependencies=[Depends(csrf_protect)])
def student_create(
    request: Request,
    username: str = Form(""),
    full_name: str = Form(""),
    email: str = Form(""),
    password: str = Form(""),
    active: bool = Form(False),
    db: Session = Depends(get_db),
):
    username, full_name, email = username.strip().lower(), full_name.strip(), email.strip()
    form = {"username": username, "full_name": full_name, "email": email, "active": active}
    error = _validate_student(db, username, email) or password_problem(password)
    if not full_name:
        error = error or "El nombre es obligatorio."
    if error:
        return render(request, "admin/student_form.html", {"student": None, "form": form, "error": error}, 400)
    student = User(
        username=username,
        full_name=full_name[:150],
        email=email[:254],
        password_hash=hash_password(password),
        role="student",
        active=active,
    )
    db.add(student)
    db.commit()
    flash(request, f"Alumno «{student.display_name}» creado.")
    return redirect("/admin/alumnos")


@router.get("/alumnos/{student_id}")
def student_edit_form(request: Request, student_id: int, db: Session = Depends(get_db)):
    student = _get_student(db, student_id)
    subs = db.scalars(
        select(Submission)
        .where(Submission.student_id == student.id)
        .options(selectinload(Submission.task))
        .order_by(Submission.created_at.desc())
    ).all()
    form = {"username": student.username, "full_name": student.full_name, "email": student.email, "active": student.active}
    return render(request, "admin/student_form.html", {"student": student, "form": form, "subs": subs})


@router.post("/alumnos/{student_id}", dependencies=[Depends(csrf_protect)])
def student_update(
    request: Request,
    student_id: int,
    username: str = Form(""),
    full_name: str = Form(""),
    email: str = Form(""),
    active: bool = Form(False),
    db: Session = Depends(get_db),
):
    student = _get_student(db, student_id)
    username, full_name, email = username.strip().lower(), full_name.strip(), email.strip()
    form = {"username": username, "full_name": full_name, "email": email, "active": active}
    error = _validate_student(db, username, email, exclude_id=student.id)
    if not full_name:
        error = error or "El nombre es obligatorio."
    if error:
        return render(request, "admin/student_form.html", {"student": student, "form": form, "error": error}, 400)
    if student.active and not active:
        student.session_version += 1  # cierra sus sesiones abiertas
    student.username, student.full_name, student.email, student.active = username, full_name[:150], email[:254], active
    db.commit()
    flash(request, "Datos del alumno guardados.")
    return redirect(f"/admin/alumnos/{student.id}")


@router.post("/alumnos/{student_id}/password", dependencies=[Depends(csrf_protect)])
def student_reset_password(
    request: Request, student_id: int, password: str = Form(""), db: Session = Depends(get_db)
):
    student = _get_student(db, student_id)
    generated = not password
    if generated:
        password = secrets.token_urlsafe(8)
    problem = password_problem(password)
    if problem:
        flash(request, problem, "error")
        return redirect(f"/admin/alumnos/{student.id}")
    student.password_hash = hash_password(password)
    student.session_version += 1
    db.commit()
    if generated:
        flash(request, f"Nueva contraseña de {student.username}: {password} (cópiala ahora, no se volverá a mostrar).")
    else:
        flash(request, "Contraseña restablecida.")
    return redirect(f"/admin/alumnos/{student.id}")


@router.post("/alumnos/{student_id}/borrar", dependencies=[Depends(csrf_protect)])
def student_delete(request: Request, student_id: int, db: Session = Depends(get_db)):
    student = _get_student(db, student_id)
    for sub in student.submissions:
        delete_submission_files(sub)
    name = student.display_name
    db.delete(student)
    db.commit()
    flash(request, f"Alumno «{name}» y todas sus entregas eliminados.")
    return redirect("/admin/alumnos")
