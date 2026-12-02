"""Fase 1: login, sesiones, CSRF, rate limiting y CRUD de alumnos y tareas."""
from app.db import SessionLocal
from app.models import Submission, Task, User

from .conftest import ADMIN, create_student, create_task


def test_login_page_has_privacy_notice(browser):
    r = browser().get("/login")
    assert r.status_code == 200
    assert "Protección de datos" in r.text and "14 años" in r.text
    assert "content-security-policy" in r.headers
    assert r.headers["x-frame-options"] == "SAMEORIGIN"


def test_protected_pages_redirect_to_login(browser):
    c = browser()
    for path in ("/admin", "/admin/alumnos", "/alumno"):
        r = c.get(path, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"].startswith("/login?next=")


def test_admin_login_and_session_cookie_flags(browser):
    c = browser()
    r = c.login(*ADMIN)
    assert r.status_code == 303 and r.headers["location"] == "/admin"
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie
    assert "Panel del profesor" in c.get("/admin").text


def test_wrong_password_and_rate_limit(browser):
    c = browser()
    for _ in range(5):
        assert c.login("profe", "mala").status_code == 401
    r = c.login(*ADMIN)  # bloqueado aunque ahora sea correcta
    assert r.status_code == 429 and "Demasiados intentos" in r.text


def test_csrf_required(admin):
    r = admin.post("/admin/alumnos/nuevo", data={"username": "x", "full_name": "X", "password": "12345678"})
    assert r.status_code == 403
    r = admin.post("/admin/alumnos/nuevo", data={"username": "xx1", "full_name": "X", "password": "12345678", "csrf_token": "falso"})
    assert r.status_code == 403


def test_student_crud_and_password_reset(admin, browser):
    sid = create_student(admin, "ana", "alumna-123")
    assert "Ana Pérez" in admin.get("/admin/alumnos").text

    # duplicado
    r = admin.post_form("/admin/alumnos/nuevo", {"username": "ana", "full_name": "Otra", "password": "12345678", "active": "true"})
    assert r.status_code == 400 and "Ya existe" in r.text

    # el alumno entra
    st = browser()
    assert st.login("ana", "alumna-123").status_code == 303
    assert st.get("/alumno").status_code == 200
    assert st.get("/admin", follow_redirects=False).status_code == 403  # no es profesor

    # editar datos
    r = admin.post_form(f"/admin/alumnos/{sid}", {"username": "ana", "full_name": "Ana María", "email": "ana@ej.es", "active": "true"}, follow_redirects=False)
    assert r.status_code == 303

    # restablecer contraseña: cierra la sesión del alumno
    r = admin.post_form(f"/admin/alumnos/{sid}/password", {"password": ""}, follow_redirects=True, csrf_from=f"/admin/alumnos/{sid}")
    assert "Nueva contraseña de ana" in r.text
    assert st.get("/alumno", follow_redirects=False).status_code == 303
    assert st.login("ana", "alumna-123").status_code == 401

    # desactivar
    admin.post_form(f"/admin/alumnos/{sid}", {"username": "ana", "full_name": "Ana María", "email": ""}, follow_redirects=False)
    with SessionLocal() as db:
        assert db.get(User, sid).active is False

    # borrar
    r = admin.post_form(f"/admin/alumnos/{sid}/borrar", follow_redirects=False)
    assert r.status_code == 303
    with SessionLocal() as db:
        assert db.get(User, sid) is None


def test_student_changes_own_password(admin, browser):
    create_student(admin, "luis", "luis-1234")
    st = browser()
    st.login("luis", "luis-1234")
    r = st.post_form("/cuenta/password", {"current": "luis-1234", "new": "nueva-clave-9", "confirm": "nueva-clave-9"}, follow_redirects=False)
    assert r.status_code == 303
    assert browser().login("luis", "nueva-clave-9").status_code == 303


def test_task_crud_and_assignment(admin, browser):
    a = create_student(admin, "ana")
    b = create_student(admin, "bea", email="bea@example.com")
    form = admin.get("/admin/tareas/nueva")
    assert form.status_code == 200 and "Bea Pérez" in form.text
    tid = create_task(admin, [a])
    assert admin.get(f"/admin/tareas/{tid}/editar").status_code == 200
    assert admin.get("/admin/tareas").status_code == 200
    page = admin.get(f"/admin/tareas/{tid}").text
    assert "Cinemática 1" in page and "Ana Pérez" in page and "enunciado.pdf" in page

    # El alumno la ve; la otra alumna no
    st = browser()
    st.login("ana", "alumna-123")
    assert "Cinemática 1" in st.get("/alumno").text
    other = browser()
    other.login("bea", "alumna-123")
    assert "Cinemática 1" not in other.get("/alumno").text
    with SessionLocal() as db:
        sub_a = db.query(Submission).filter_by(task_id=tid, student_id=a).one()
    assert other.get(f"/alumno/tareas/{sub_a.id}").status_code == 404
    assert "Resuelve los ejercicios" in st.get(f"/alumno/tareas/{sub_a.id}").text
    assert admin.get("/admin").status_code == 200
    assert admin.get(f"/admin/alumnos/{a}").status_code == 200

    # Editar: reasignar a bea en lugar de ana, con fecha límite
    r = admin.post_form(
        f"/admin/tareas/{tid}/editar",
        {"title": "Cinemática I", "description": "", "subject": "", "due_date": "2030-01-15T18:00", "student_ids": [str(b)]},
        follow_redirects=False,
    )
    assert r.status_code == 303
    with SessionLocal() as db:
        task = db.get(Task, tid)
        assert task.title == "Cinemática I" and task.due_date is not None
        assert task.due_date.hour == 17  # 18:00 hora de Madrid en invierno = 17:00 UTC
        assert {s.student_id for s in task.submissions} == {b}

    # Borrar
    assert admin.post_form(f"/admin/tareas/{tid}/borrar", follow_redirects=False).status_code == 303
    with SessionLocal() as db:
        assert db.get(Task, tid) is None


def test_task_rejects_non_pdf_statement(admin):
    files = {"statement": ("enunciado.pdf", b"esto no es un pdf", "application/pdf")}
    r = admin.post_form("/admin/tareas/nueva", {"title": "T"}, files=files)
    assert r.status_code == 400 and "no es un PDF" in r.text
