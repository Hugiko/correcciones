"""Fase 2: subida de PDFs, validación, resubida y control de acceso a archivos."""
from app.config import settings
from app.db import SessionLocal
from app.models import CorrectionJob, JobStatus, Status, Submission
from app.storage import get_storage

from .conftest import create_student, create_task, make_pdf


def _setup(admin, browser):
    a = create_student(admin, "ana")
    create_student(admin, "bea")
    tid = create_task(admin, [a])
    with SessionLocal() as db:
        sub_id = db.query(Submission).filter_by(task_id=tid, student_id=a).one().id
    ana, bea = browser(), browser()
    ana.login("ana", "alumna-123")
    bea.login("bea", "alumna-123")
    return tid, sub_id, ana, bea


def _upload(client, sub_id, content: bytes, name="solucion.pdf", mime="application/pdf"):
    return client.post_form(
        f"/alumno/tareas/{sub_id}/entregar", files={"solution": (name, content, mime)}, follow_redirects=True,
        csrf_from=f"/alumno/tareas/{sub_id}",
    )


def test_valid_upload_queues_job_and_is_private(admin, browser):
    tid, sub_id, ana, bea = _setup(admin, browser)
    r = _upload(ana, sub_id, make_pdf(3))
    assert "Entrega recibida" in r.text
    with SessionLocal() as db:
        sub = db.get(Submission, sub_id)
        assert sub.status == Status.ENTREGADA and sub.upload_count == 1 and sub.solution_key
        jobs = db.query(CorrectionJob).filter_by(submission_id=sub_id).all()
        assert [(j.status, j.kind, j.version) for j in jobs] == [(JobStatus.QUEUED, "generate", 1)]
        key = sub.solution_key
    assert get_storage().download(settings.bucket_entregas, key)[:5] == b"%PDF-"

    # Descargas: dueña y profesor sí; otra alumna y anónimos no
    r = ana.get(f"/archivos/solucion/{sub_id}")
    assert r.status_code == 200 and r.headers["content-type"] == "application/pdf"
    assert "inline" in r.headers["content-disposition"]
    assert "attachment" in ana.get(f"/archivos/solucion/{sub_id}?descargar=1").headers["content-disposition"]
    assert admin.get(f"/archivos/solucion/{sub_id}").status_code == 200
    assert bea.get(f"/archivos/solucion/{sub_id}").status_code == 404
    assert browser().get(f"/archivos/solucion/{sub_id}", follow_redirects=False).status_code == 303

    # Enunciado: solo alumnos asignados
    assert ana.get(f"/archivos/enunciado/{tid}").status_code == 200
    assert bea.get(f"/archivos/enunciado/{tid}").status_code == 404
    # Corrección y .tex: el alumno no los ve antes del envío; el .tex nunca
    assert ana.get(f"/archivos/correccion/{sub_id}").status_code == 404
    assert ana.get(f"/archivos/tex/{sub_id}").status_code == 404


def test_rejects_invalid_files(admin, browser):
    _, sub_id, ana, _ = _setup(admin, browser)
    cases = [
        (make_pdf(), "solucion.pdf", "text/plain", "Solo se admiten archivos PDF"),
        (make_pdf(), "solucion.exe", "application/pdf", "extensión .pdf"),
        (b"MZ\x90\x00 ejecutable disfrazado" * 50, "solucion.pdf", "application/pdf", "cabecera incorrecta"),
        (b"%PDF-1.7\n basura sin estructura", "solucion.pdf", "application/pdf", "dañado"),
        (b"", "solucion.pdf", "application/pdf", "vacío"),
    ]
    for content, name, mime, expected in cases:
        r = _upload(ana, sub_id, content, name, mime)
        assert expected in r.text, (name, mime, expected)
    with SessionLocal() as db:
        assert db.get(Submission, sub_id).status == Status.PENDIENTE


def test_size_limits(admin, browser):
    _, sub_id, ana, _ = _setup(admin, browser)
    big = b"%PDF-1.4\n" + b"0" * (settings.max_upload_bytes + 10)
    r = _upload(ana, sub_id, big)
    assert "supera el tamaño máximo" in r.text
    huge = b"%PDF-1.4\n" + b"0" * (settings.max_upload_bytes + 3 * 1024 * 1024)
    r = ana.post(f"/alumno/tareas/{sub_id}/entregar", files={"solution": ("s.pdf", huge, "application/pdf")})
    assert r.status_code == 413


def test_resubmit_replaces_file_until_sent(admin, browser):
    _, sub_id, ana, _ = _setup(admin, browser)
    _upload(ana, sub_id, make_pdf(1))
    with SessionLocal() as db:
        old_key = db.get(Submission, sub_id).solution_key
    r = _upload(ana, sub_id, make_pdf(2), name="version2.pdf")
    assert "sustituida" in r.text
    with SessionLocal() as db:
        sub = db.get(Submission, sub_id)
        assert sub.upload_count == 2 and sub.solution_filename == "version2.pdf" and sub.solution_key != old_key
        statuses = [j.status for j in sorted(sub.jobs, key=lambda j: j.id)]
        assert statuses == [JobStatus.CANCELLED, JobStatus.QUEUED] and sub.job_version == 2
        # Simulamos que el profesor ya la envió
        sub.status = Status.ENVIADA
        db.commit()
    assert not (settings.local_storage_dir / settings.bucket_entregas / old_key).exists()
    r = _upload(ana, sub_id, make_pdf(1))
    assert "ya está corregida" in r.text
    with SessionLocal() as db:
        assert db.get(Submission, sub_id).upload_count == 2
