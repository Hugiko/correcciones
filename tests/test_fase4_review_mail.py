"""Fase 4: revisión del profesor, envío con correo, regeneración, PDF manual, .tex y diagnóstico."""
import json

import httpx
import pytest

from app import mailer, pipeline
from app.config import settings
from app.db import SessionLocal
from app.models import CorrectionJob, JobStatus, Status, Submission, User
from app.routers import review
from app.worker import run_pending_jobs

from .conftest import create_student, create_task, make_pdf
from .fakes import EVIL_TEX, GOOD_TEX, FakeCompiler, FakeCorrector


@pytest.fixture(autouse=True)
def fakes(monkeypatch):
    corr = FakeCorrector()
    monkeypatch.setattr(pipeline, "AI_FACTORY", lambda: corr)
    monkeypatch.setattr(pipeline, "COMPILER", FakeCompiler())
    mailer.OUTBOX.clear()
    return corr


def _ready(admin, browser, email="ana@example.com"):
    a = create_student(admin, "ana", email=email)
    tid = create_task(admin, [a], title="Energía mecánica")
    with SessionLocal() as db:
        sub_id = db.query(Submission).filter_by(task_id=tid).one().id
    st = browser()
    st.login("ana", "alumna-123")
    st.post_form(f"/alumno/tareas/{sub_id}/entregar", files={"solution": ("s.pdf", make_pdf(), "application/pdf")},
                 csrf_from=f"/alumno/tareas/{sub_id}")
    run_pending_jobs()
    return sub_id, st


def _post(admin, url, data=None, files=None, sub_id=None):
    return admin.post_form(url, data or {}, files=files, csrf_from=f"/admin/entregas/{sub_id}" if sub_id else "/admin",
                           follow_redirects=True)


def test_full_flow_review_send_and_student_download(admin, browser):
    sub_id, st = _ready(admin, browser)
    page = admin.get(f"/admin/entregas/{sub_id}").text
    assert "Lista para revisar" in page and f'src="/archivos/correccion/{sub_id}"' in page
    assert f'data-src="/archivos/solucion/{sub_id}"' in page and "Descargar .tex" in page
    assert admin.get(f"/archivos/tex/{sub_id}").status_code == 200
    assert admin.get(f"/admin/entregas/{sub_id}/estado").json() == {"status": "revision", "label": "Lista para revisar"}

    r = _post(admin, f"/admin/entregas/{sub_id}/enviar", sub_id=sub_id)
    assert "Corrección enviada al alumno" in r.text and "SIMULADO" in r.text
    assert len(mailer.OUTBOX) == 1
    mail = mailer.OUTBOX[0]
    assert mail["to"] == ["ana@example.com"] and "Energía mecánica" in mail["subject"]
    assert "Hola Ana Pérez" in mail["html"] and "tu tarea «Energía mecánica» ya ha sido corregida" in mail["html"]
    assert settings.base_url in mail["html"] and settings.base_url in mail["text"]
    assert "attachments" not in mail  # sin adjuntar el PDF

    with SessionLocal() as db:
        sub = db.get(Submission, sub_id)
        assert sub.status == Status.ENVIADA and sub.sent_at
    page = st.get(f"/alumno/tareas/{sub_id}").text
    assert "ya está corregida" in page and "Ver corrección" in page
    r = st.get(f"/archivos/correccion/{sub_id}?descargar=1")
    assert r.status_code == 200 and r.content.startswith(b"%PDF") and "attachment" in r.headers["content-disposition"]
    assert st.get(f"/archivos/tex/{sub_id}").status_code == 404  # el .tex es solo para el profesor
    assert "Corregida" in st.get("/alumno").text


def test_send_without_email_still_publishes(admin, browser):
    sub_id, st = _ready(admin, browser, email="")
    r = _post(admin, f"/admin/entregas/{sub_id}/enviar", sub_id=sub_id)
    assert "no tiene correo" in r.text and mailer.OUTBOX == []
    assert st.get(f"/archivos/correccion/{sub_id}").status_code == 200


def test_mail_failure_keeps_status(admin, browser, monkeypatch):
    sub_id, _ = _ready(admin, browser)

    def boom(*a, **k):
        raise mailer.MailError("Resend rechazó el correo (403): dominio no verificado")

    monkeypatch.setattr(review, "send_correction_ready", boom)
    r = _post(admin, f"/admin/entregas/{sub_id}/enviar", sub_id=sub_id)
    assert "dominio no verificado" in r.text
    with SessionLocal() as db:
        assert db.get(Submission, sub_id).status == Status.REVISION


def test_resend_api_payload(monkeypatch):
    captured = {}

    def handler(request: httpx.Request):
        captured["url"] = str(request.url)
        captured["auth"] = request.headers["authorization"]
        captured["body"] = json.loads(request.content)
        return httpx.Response(200, json={"id": "abc123"})

    monkeypatch.setattr(mailer, "settings", settings.__class__(**{**settings.__dict__, "resend_api_key": "re_test", "mail_from": "Clases <avisos@midominio.es>"}))
    client = httpx.Client(transport=httpx.MockTransport(handler))
    assert mailer.send_correction_ready("Luis", "luis@example.com", "Ecuaciones", client=client) is True
    assert captured["url"] == "https://api.resend.com/emails" and captured["auth"] == "Bearer re_test"
    body = captured["body"]
    assert body["from"] == "Clases <avisos@midominio.es>" and body["to"] == ["luis@example.com"]
    assert "Hola Luis" in body["html"] and "«Ecuaciones»" in body["text"]

    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(422, json={"message": "Invalid `to` field"})))
    with pytest.raises(mailer.MailError, match="Invalid"):
        mailer.send_correction_ready("Luis", "x", "T", client=client)


def test_cannot_send_while_correcting(admin, browser):
    sub_id, _ = _ready(admin, browser)
    _post(admin, f"/admin/entregas/{sub_id}/regenerar", {"instructions": ""}, sub_id=sub_id)
    r = _post(admin, f"/admin/entregas/{sub_id}/enviar", sub_id=sub_id)
    assert "No hay una corrección lista" in r.text and mailer.OUTBOX == []


def test_regenerate_with_instructions(admin, browser, fakes):
    sub_id, _ = _ready(admin, browser)
    r = _post(admin, f"/admin/entregas/{sub_id}/regenerar", {"instructions": "Pon un 8 en el apartado b"}, sub_id=sub_id)
    assert "con tus indicaciones" in r.text and "Esta página se actualizará sola" in r.text
    assert admin.get(f"/admin/entregas/{sub_id}/estado").json()["status"] == "entregada"
    run_pending_jobs()
    assert fakes.generate_calls[-1]["instructions"] == "Pon un 8 en el apartado b"
    with SessionLocal() as db:
        sub = db.get(Submission, sub_id)
        assert sub.status == Status.REVISION and len(sub.jobs) == 2


def test_manual_pdf_replaces_correction_and_cancels_running_job(admin, browser):
    sub_id, _ = _ready(admin, browser)
    _post(admin, f"/admin/entregas/{sub_id}/regenerar", sub_id=sub_id)  # queda un trabajo en cola
    r = _post(admin, f"/admin/entregas/{sub_id}/subir-correccion",
              files={"pdf": ("mi-correccion.pdf", make_pdf(3), "application/pdf")}, sub_id=sub_id)
    assert "PDF de corrección sustituido" in r.text
    with SessionLocal() as db:
        sub = db.get(Submission, sub_id)
        assert sub.status == Status.REVISION and sub.correction_source == "manual"
        assert all(j.status != JobStatus.QUEUED for j in sub.jobs)
    assert run_pending_jobs() == 0
    r = _post(admin, f"/admin/entregas/{sub_id}/subir-correccion", files={"pdf": ("x.pdf", b"nope", "application/pdf")}, sub_id=sub_id)
    assert "no es un PDF" in r.text


def test_upload_edited_tex_compiles_it(admin, browser):
    sub_id, _ = _ready(admin, browser)
    tex = admin.get(f"/archivos/tex/{sub_id}").text.replace("Has planteado bien", "Has planteado MUY bien")
    r = _post(admin, f"/admin/entregas/{sub_id}/subir-tex", files={"tex": ("c.tex", tex.encode(), "text/x-tex")}, sub_id=sub_id)
    assert "Compilando tu .tex" in r.text
    run_pending_jobs()
    with SessionLocal() as db:
        sub = db.get(Submission, sub_id)
        assert sub.status == Status.REVISION and sub.correction_source == "tex"
        job = db.query(CorrectionJob).filter_by(submission_id=sub_id, kind="compile").one()
        assert job.status == JobStatus.DONE
    new_tex = admin.get(f"/archivos/tex/{sub_id}").text
    assert "MUY bien" in new_tex and new_tex.count(r"\def\nombrealumno") == 1  # sin duplicar las macros

    r = _post(admin, f"/admin/entregas/{sub_id}/subir-tex", files={"tex": ("c.tex", EVIL_TEX.encode(), "text/x-tex")}, sub_id=sub_id)
    assert "filtro de seguridad" in r.text


def test_submissions_list_filters_and_permissions(admin, browser):
    sub_id, st = _ready(admin, browser)
    link = f'href="/admin/entregas/{sub_id}"'
    assert link in admin.get("/admin/entregas?estado=revision").text
    assert link not in admin.get("/admin/entregas?estado=enviada").text
    with SessionLocal() as db:
        ana_id = db.query(User).filter_by(username="ana").one().id
    assert link in admin.get(f"/admin/entregas?alumno={ana_id}").text
    assert link not in admin.get(f"/admin/entregas?alumno={ana_id + 99}").text
    assert "No hay entregas" in admin.get("/admin/entregas?estado=corrigiendo").text
    for url in (f"/admin/entregas/{sub_id}", "/admin/entregas", "/admin/diagnostico"):
        assert st.get(url).status_code == 403
    r = st.post_form(f"/admin/entregas/{sub_id}/enviar", csrf_from="/alumno")
    assert r.status_code == 403


def test_diagnostics_page(admin):
    page = admin.get("/admin/diagnostico").text
    assert "Base de datos" in page and "sqlite" in page and "LOCAL" in page and "falta GEMINI_API_KEY" in page
    r = admin.post_form("/admin/diagnostico/correo", {"to": "yo@example.com"}, csrf_from="/admin/diagnostico", follow_redirects=True)
    assert "SIMULADO" in r.text
    r = admin.post_form("/admin/diagnostico/latex", csrf_from="/admin/diagnostico", follow_redirects=True)
    assert ("compilado correctamente" in r.text) or ("No se encuentra" in r.text)


def test_gmail_api_send(monkeypatch):
    import base64
    from email import message_from_bytes, policy

    calls = []

    def handler(request: httpx.Request):
        calls.append(request)
        if str(request.url) == mailer.GMAIL_TOKEN_URL:
            assert b"grant_type=refresh_token" in request.content and b"refresh_token=rt-123" in request.content
            return httpx.Response(200, json={"access_token": "at-xyz", "expires_in": 3600})
        assert str(request.url) == mailer.GMAIL_SEND_URL and request.headers["authorization"] == "Bearer at-xyz"
        return httpx.Response(200, json={"id": "m1"})

    gmail_settings = settings.__class__(**{**settings.__dict__, "gmail_client_id": "cid", "gmail_client_secret": "cs",
                                          "gmail_refresh_token": "rt-123", "gmail_sender": "profe@gmail.com"})
    monkeypatch.setattr(mailer, "settings", gmail_settings)
    mailer._gmail_token.update(value=None, expires=0)
    assert mailer.mail_provider() == "gmail"
    client = httpx.Client(transport=httpx.MockTransport(handler))
    assert mailer.send_correction_ready("Ana", "ana@example.com", "Óptica", client=client) is True
    raw = json.loads(calls[-1].content)["raw"]
    msg = message_from_bytes(base64.urlsafe_b64decode(raw), policy=policy.default)
    assert msg["To"] == "ana@example.com" and "profe@gmail.com" in msg["From"] and "Óptica" in msg["Subject"]
    assert "Hola Ana" in msg.get_body(("html",)).get_content()

    # Autorización revocada -> error claro
    mailer._gmail_token.update(value=None, expires=0)
    bad = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(400, json={"error": "invalid_grant"})))
    with pytest.raises(mailer.MailError, match="autorizar_gmail"):
        mailer.send_email("x@example.com", "s", "<p>h</p>", "t", client=bad)
    mailer._gmail_token.update(value=None, expires=0)


def test_google_apps_script_send(monkeypatch):
    seen = {}

    def handler(request: httpx.Request):
        if request.url.host == "script.google.com":  # Apps Script redirige siempre a googleusercontent
            seen["body"] = json.loads(request.content)
            return httpx.Response(302, headers={"location": "https://script.googleusercontent.com/macros/echo?x=1"})
        return httpx.Response(200, json={"ok": True, "restantes": 99})

    s = settings.__class__(**{**settings.__dict__, "google_script_url": "https://script.google.com/macros/s/ABC/exec",
                              "google_script_secret": "sec-1"})
    monkeypatch.setattr(mailer, "settings", s)
    assert mailer.mail_provider() == "google_script"
    client = httpx.Client(transport=httpx.MockTransport(handler))
    assert mailer.send_correction_ready("Ana", "ana@example.com", "Óptica", client=client) is True
    b = seen["body"]
    assert b["secreto"] == "sec-1" and b["to"] == "ana@example.com" and "Óptica" in b["subject"] and "Hola Ana" in b["html"]

    bad = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"ok": False, "error": "secreto incorrecto"})))
    with pytest.raises(mailer.MailError, match="secreto incorrecto"):
        mailer.send_email("x@example.com", "s", "<p>h</p>", "t", client=bad)
    html_page = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, text="<html>login</html>")))
    with pytest.raises(mailer.MailError, match="Cualquier usuario"):
        mailer.send_email("x@example.com", "s", "<p>h</p>", "t", client=html_page)
