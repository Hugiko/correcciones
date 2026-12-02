"""Fase 3b: pipeline de corrección con Gemini simulado (reintentos, errores, versiones, cola)."""
import pytest

from app import pipeline
from app.config import settings
from app.db import SessionLocal
from app.jobs import enqueue_correction
from app.models import CorrectionJob, JobStatus, Status, Submission
from app.storage import get_storage
from app.worker import recover_interrupted_jobs, run_pending_jobs

from .conftest import create_student, create_task, make_pdf
from .fakes import BROKEN_TEX, EVIL_TEX, GOOD_TEX, FakeCompiler, FakeCorrector


@pytest.fixture
def fakes(monkeypatch):
    state = {"corrector": FakeCorrector(), "compiler": FakeCompiler()}
    monkeypatch.setattr(pipeline, "AI_FACTORY", lambda: state["corrector"])
    monkeypatch.setattr(pipeline, "COMPILER", lambda tex: state["compiler"](tex))
    return state


def _submitted(admin, browser):
    a = create_student(admin, "ana")
    tid = create_task(admin, [a], title="Movimiento rectilíneo")
    with SessionLocal() as db:
        sub_id = db.query(Submission).filter_by(task_id=tid).one().id
    st = browser()
    st.login("ana", "alumna-123")
    st.post_form(f"/alumno/tareas/{sub_id}/entregar", files={"solution": ("s.pdf", make_pdf(2), "application/pdf")},
                 csrf_from=f"/alumno/tareas/{sub_id}")
    return sub_id, st


# --------------------------------------------------------------------------- lógica pura
def test_generation_ok_first_try():
    corr, comp = FakeCorrector(GOOD_TEX), FakeCompiler()
    out = pipeline.run_generation(corr, comp, statement_pdf=b"E", solution_pdf=b"S", title="T", subject=None,
                                  description=None, student_name="Ana Pérez")
    assert out.ok and out.attempts == 1 and out.pdf.startswith(b"%PDF")
    assert r"\def\nombrealumno{Ana Pérez}" in out.tex
    assert corr.fix_calls == []
    # El nombre no se envía a Gemini
    assert "Ana" not in repr(corr.generate_calls)


def test_compile_error_is_sent_back_to_gemini_and_retried():
    corr, comp = FakeCorrector(BROKEN_TEX, fixes=[GOOD_TEX]), FakeCompiler()
    out = pipeline.run_generation(corr, comp, statement_pdf=None, solution_pdf=b"S", title="T", subject=None,
                                  description=None, student_name="Ana Pérez")
    assert out.ok and out.attempts == 2 and len(comp.calls) == 2
    tex_sent, errors_sent = corr.fix_calls[0]
    assert "Undefined control sequence" in errors_sent
    assert "Ana" not in errors_sent and "Ana" not in tex_sent  # el nombre nunca vuelve a la IA


def test_forbidden_command_triggers_fix_without_compiling():
    corr, comp = FakeCorrector(EVIL_TEX, fixes=[GOOD_TEX]), FakeCompiler()
    out = pipeline.run_generation(corr, comp, statement_pdf=None, solution_pdf=b"S", title="T", subject=None,
                                  description=None, student_name="A")
    assert out.ok and out.attempts == 2
    assert len(comp.calls) == 1  # el documento peligroso nunca llegó al compilador
    assert "no permitidos" in corr.fix_calls[0][1]


def test_gives_up_after_max_retries():
    corr, comp = FakeCorrector(BROKEN_TEX, fixes=[BROKEN_TEX] * 10), FakeCompiler()
    out = pipeline.run_generation(corr, comp, statement_pdf=None, solution_pdf=b"S", title="T", subject=None,
                                  description=None, student_name="A", max_retries=3)
    assert not out.ok and out.attempts == 4 and len(corr.fix_calls) == 3
    assert "no compiló tras 4 intentos" in out.error and out.tex


# --------------------------------------------------------------------------- trabajos completos
def test_upload_to_ready_for_review(admin, browser, fakes):
    sub_id, st = _submitted(admin, browser)
    assert run_pending_jobs() == 1
    with SessionLocal() as db:
        sub = db.get(Submission, sub_id)
        assert sub.status == Status.REVISION and sub.correction_source == "ia"
        job = sub.jobs[0]
        assert job.status == JobStatus.DONE and job.attempts == 1 and "compilado correctamente" in job.log
        pdf = get_storage().download(settings.bucket_correcciones, sub.correction_pdf_key)
        tex = get_storage().download(settings.bucket_correcciones, sub.correction_tex_key).decode()
    assert pdf.startswith(b"%PDF") and r"\def\nombrealumno{Ana Pérez}" in tex
    call = fakes["corrector"].generate_calls[0]
    assert call["statement"].startswith(b"%PDF") and call["solution"].startswith(b"%PDF")
    assert call["title"] == "Movimiento rectilíneo"
    # El alumno todavía no ve la corrección: nada se envía sin el profesor
    assert st.get(f"/archivos/correccion/{sub_id}").status_code == 404
    assert "en corrección" in st.get(f"/alumno/tareas/{sub_id}").text


def test_failure_marks_error_and_keeps_failed_tex(admin, browser, fakes):
    fakes["corrector"] = FakeCorrector(BROKEN_TEX, fixes=[BROKEN_TEX] * 5)
    sub_id, _ = _submitted(admin, browser)
    run_pending_jobs()
    with SessionLocal() as db:
        sub = db.get(Submission, sub_id)
        assert sub.status == Status.ERROR and "no compiló" in sub.error_message
        assert sub.failed_tex_key and sub.jobs[0].status == JobStatus.FAILED
    assert "Correcciones con error" in admin.get("/admin").text


def test_gemini_exception_marks_error(admin, browser, fakes):
    fakes["corrector"] = FakeCorrector(raise_on_generate=RuntimeError("cuota agotada"))
    sub_id, _ = _submitted(admin, browser)
    run_pending_jobs()
    with SessionLocal() as db:
        sub = db.get(Submission, sub_id)
        assert sub.status == Status.ERROR and "cuota agotada" in sub.error_message


def test_resubmission_during_correction_discards_old_result(admin, browser, fakes):
    sub_id, st = _submitted(admin, browser)

    def student_resubmits():  # ocurre mientras Gemini está "pensando"
        with SessionLocal() as db:
            enqueue_correction(db, db.get(Submission, sub_id))

    fakes["corrector"] = FakeCorrector(GOOD_TEX, on_generate=student_resubmits)
    run_pending_jobs(limit=1)
    with SessionLocal() as db:
        sub = db.get(Submission, sub_id)
        jobs = sorted(sub.jobs, key=lambda j: j.id)
        assert jobs[0].status == JobStatus.STALE and jobs[1].status == JobStatus.QUEUED
        assert sub.status == Status.ENTREGADA and sub.correction_pdf_key is None
    fakes["corrector"] = FakeCorrector(GOOD_TEX)
    run_pending_jobs()
    with SessionLocal() as db:
        assert db.get(Submission, sub_id).status == Status.REVISION
    # No quedan archivos huérfanos del resultado descartado
    files = list((settings.local_storage_dir / settings.bucket_correcciones).rglob("*"))
    assert len([f for f in files if f.is_file()]) == 2  # pdf + tex vigentes


def test_regenerate_with_instructions_sends_previous_tex_without_name(admin, browser, fakes):
    sub_id, _ = _submitted(admin, browser)
    run_pending_jobs()
    with SessionLocal() as db:
        enqueue_correction(db, db.get(Submission, sub_id), instructions="Sé más breve en el apartado b")
    corr = FakeCorrector(GOOD_TEX)
    fakes["corrector"] = corr
    run_pending_jobs()
    call = corr.generate_calls[0]
    assert call["instructions"] == "Sé más breve en el apartado b"
    assert r"\section{Enunciado}" in call["previous_tex"] and "Ana" not in call["previous_tex"]


def test_interrupted_jobs_are_requeued_once(admin, browser, fakes):
    sub_id, _ = _submitted(admin, browser)
    with SessionLocal() as db:
        job = db.query(CorrectionJob).one()
        job.status = JobStatus.RUNNING
        db.get(Submission, sub_id).status = Status.CORRIGIENDO
        db.commit()
    recover_interrupted_jobs()
    with SessionLocal() as db:
        assert db.query(CorrectionJob).one().status == JobStatus.QUEUED
        db.query(CorrectionJob).one().status = JobStatus.RUNNING
        db.commit()
    recover_interrupted_jobs()  # segunda interrupción: se da por fallido
    with SessionLocal() as db:
        assert db.query(CorrectionJob).one().status == JobStatus.FAILED
        assert db.get(Submission, sub_id).status == Status.ERROR
