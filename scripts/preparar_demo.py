"""Prepara datos de ejemplo para la demostración local (lo ejecuta ejecutar_local.bat).

Crea (si no existen) un alumno de prueba y una tarea con enunciado, y deja un PDF de
solución de ejemplo en data/demo/solucion_ejemplo.pdf para subirlo como alumno.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from sqlalchemy import select  # noqa: E402

from app.db import SessionLocal, init_db  # noqa: E402
from app.demo import text_pdf  # noqa: E402
from app.files import store_statement  # noqa: E402
from app.main import ensure_admin  # noqa: E402
from app.models import Submission, Task, User  # noqa: E402
from app.security import hash_password  # noqa: E402

STUDENT = ("alumno", "alumno1234", "Lucía Martín (prueba)")


def main() -> None:
    init_db()
    ensure_admin()
    with SessionLocal() as db:
        student = db.scalar(select(User).where(User.username == STUDENT[0]))
        if student is None:
            student = User(username=STUDENT[0], password_hash=hash_password(STUDENT[1]), role="student",
                           full_name=STUDENT[2], email="")
            db.add(student)
            db.flush()
        if not db.scalar(select(Task.id)):
            task = Task(title="Movimiento rectilíneo (ejemplo)", subject="Física 1.º Bachillerato",
                        description="Resuelve el ejercicio del enunciado y sube tu solución en PDF.")
            db.add(task)
            db.flush()
            store_statement(task, text_pdf("Enunciado: movimiento rectilíneo", [
                "1. Un móvil recorre 100 m en 20 s con velocidad constante.",
                "   a) Calcula su velocidad media.",
                "   b) Dibuja la gráfica posición-tiempo.",
            ]), "enunciado_ejemplo.pdf")
            db.add(Submission(task_id=task.id, student_id=student.id))
        db.commit()

    sample = ROOT / "data" / "demo" / "solucion_ejemplo.pdf"
    sample.parent.mkdir(parents=True, exist_ok=True)
    sample.write_bytes(text_pdf("Mi solución (Lucía)", [
        "a) v = 20 / 100 = 0,2 m/s",
        "b) La gráfica es una recta que sube.",
    ]))


if __name__ == "__main__":
    main()
