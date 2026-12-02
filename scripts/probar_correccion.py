"""Prueba el pipeline real (Gemini + LaTeX) con tus PDFs, sin pasar por la web.

Uso:
    python scripts/probar_correccion.py enunciado.pdf solucion.pdf --titulo "Derivadas" [--indicaciones "..."]
    python scripts/probar_correccion.py - solucion.pdf --titulo "Tarea sin PDF de enunciado"

Necesita GEMINI_API_KEY (en .env o en el entorno). Si no hay LaTeX instalado en tu equipo,
usa --sin-compilar: solo se guarda el .tex generado (comprobado por el filtro de seguridad).
Los resultados se guardan en ./salida/ (correccion.tex, correccion.pdf y registro.txt).
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.ai import GeminiCorrector  # noqa: E402
from app.config import settings  # noqa: E402
from app.latex import CompileResult, check_tex, compile_tex, latex_available  # noqa: E402
from app.pipeline import run_generation  # noqa: E402


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("enunciado", help="PDF del enunciado, o - si no hay")
    p.add_argument("solucion", help="PDF con la solución del alumno")
    p.add_argument("--titulo", default="Tarea de prueba")
    p.add_argument("--asignatura", default=None)
    p.add_argument("--descripcion", default=None)
    p.add_argument("--indicaciones", default=None, help="indicaciones extra del profesor")
    p.add_argument("--alumno", default="Alumno de Prueba", help="nombre (NO se envía a Gemini)")
    p.add_argument("--salida", default="salida")
    p.add_argument("--sin-compilar", action="store_true")
    args = p.parse_args()

    statement = None if args.enunciado == "-" else Path(args.enunciado).read_bytes()
    solution = Path(args.solucion).read_bytes()
    out = Path(args.salida)
    out.mkdir(exist_ok=True)

    if args.sin_compilar or not latex_available():
        if not args.sin_compilar:
            print("Aviso: no hay latexmk en este equipo; se generará solo el .tex.")

        def compiler(tex: str) -> CompileResult:
            problems = check_tex(tex)
            return CompileResult(ok=not problems, pdf=b"", errors="\n".join(problems))
    else:
        compiler = compile_tex

    print(f"Llamando a {settings.gemini_model}… (puede tardar 1–3 minutos)")
    outcome = run_generation(
        GeminiCorrector(), compiler, statement_pdf=statement, solution_pdf=solution, title=args.titulo,
        subject=args.asignatura, description=args.descripcion, student_name=args.alumno, instructions=args.indicaciones,
    )
    (out / "registro.txt").write_text("\n\n".join(outcome.log) + "\n\n" + (outcome.error or "OK"), encoding="utf-8")
    if outcome.tex:
        (out / "correccion.tex").write_text(outcome.tex, encoding="utf-8")
    if outcome.ok and outcome.pdf:
        (out / "correccion.pdf").write_bytes(outcome.pdf)
    print("\n".join(outcome.log))
    print(("\nOK" if outcome.ok else "\nFALLO: " + (outcome.error or "")) + f" — resultados en {out.resolve()}")
    return 0 if outcome.ok else 1


if __name__ == "__main__":
    sys.exit(main())
