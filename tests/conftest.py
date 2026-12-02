"""Configuración común de los tests: SQLite + almacenamiento local temporales, sin worker ni servicios externos."""
from __future__ import annotations

import io
import os
import re
import shutil
import tempfile
from pathlib import Path

import pytest

_TMP = Path(tempfile.mkdtemp(prefix="correcciones-test-"))
os.environ.update(
    {
        "NO_DOTENV": "1",
        "RENDER": "",
        "STORAGE": "local",
        "DATABASE_URL": f"sqlite:///{(_TMP / 'test.db').as_posix()}",
        "LOCAL_STORAGE_DIR": str(_TMP / "storage"),
        "SECRET_KEY": "clave-de-test-" + "x" * 40,
        "ADMIN_USER": "profe",
        "ADMIN_PASSWORD": "profe-secreto-123",
        "BASE_URL": "http://testserver",
        "WORKER_ENABLED": "0",
        "SUPABASE_URL": "",
        "SUPABASE_KEY": "",
        "GEMINI_API_KEY": "",
        "RESEND_API_KEY": "",
    }
)

from fastapi.testclient import TestClient  # noqa: E402
from pypdf import PdfWriter  # noqa: E402

from app import models  # noqa: E402
from app.db import engine  # noqa: E402
from app.main import app, ensure_admin  # noqa: E402
from app.security import login_limiter  # noqa: E402

CSRF_RE = re.compile(r'name="csrf_token" value="([^"]*)"')
ADMIN = ("profe", "profe-secreto-123")


def make_pdf(pages: int = 1) -> bytes:
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=595, height=842)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


class Browser(TestClient):
    """TestClient con utilidades para CSRF y login."""

    def csrf(self, path: str = "/login") -> str:
        r = self.get(path)
        tokens = CSRF_RE.findall(r.text)
        assert tokens, f"No hay token CSRF en {path} ({r.status_code})"
        # TODOS los formularios de la página deben llevar el mismo token, no vacío
        # (así se detecta una macro de plantilla que no recibe el contexto).
        assert all(tokens) and len(set(tokens)) == 1, f"Token CSRF vacío o distinto en {path}: {tokens}"
        return tokens[0]

    def post_form(self, url: str, data: dict | None = None, files=None, csrf_from: str | None = None, **kw):
        data = dict(data or {})
        data.setdefault("csrf_token", self.csrf(csrf_from or self._home))
        return self.post(url, data=data, files=files, **kw)

    def login(self, username: str, password: str):
        token = self.csrf("/login")
        r = self.post("/login", data={"username": username, "password": password, "csrf_token": token}, follow_redirects=False)
        self._home = "/admin" if username == ADMIN[0] else "/alumno"
        return r

    _home = "/login"


@pytest.fixture(autouse=True)
def fresh_state():
    models.Base.metadata.drop_all(engine)
    models.Base.metadata.create_all(engine)
    ensure_admin()
    shutil.rmtree(_TMP / "storage", ignore_errors=True)
    login_limiter.reset()
    yield


@pytest.fixture
def browser():
    def _make() -> Browser:
        return Browser(app, base_url="http://testserver")

    return _make


@pytest.fixture
def admin(browser) -> Browser:
    c = browser()
    r = c.login(*ADMIN)
    assert r.status_code == 303, r.text
    return c


def create_student(admin: Browser, username: str = "ana", password: str = "alumna-123", email: str = "ana@example.com") -> int:
    r = admin.post_form(
        "/admin/alumnos/nuevo",
        {"username": username, "full_name": username.capitalize() + " Pérez", "email": email, "password": password, "active": "true"},
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text
    from app.db import SessionLocal

    with SessionLocal() as db:
        return db.query(models.User).filter_by(username=username).one().id


def create_task(admin: Browser, student_ids: list[int], title: str = "Cinemática 1", with_pdf: bool = True) -> int:
    files = {"statement": ("enunciado.pdf", make_pdf(2), "application/pdf")} if with_pdf else None
    data = {"title": title, "description": "Resuelve los ejercicios.", "subject": "Física", "due_date": "", "student_ids": [str(i) for i in student_ids]}
    r = admin.post_form("/admin/tareas/nueva", data, files=files, follow_redirects=False)
    assert r.status_code == 303, r.text
    return int(r.headers["location"].rsplit("/", 1)[-1])
