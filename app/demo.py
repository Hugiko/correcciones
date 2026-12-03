"""Modo demostración (DEMO_IA=1): IA y compilación simuladas para probar la app en local sin claves ni LaTeX.

Nunca se activa en Render (la app se niega a arrancar si DEMO_IA está activo allí).
"""
from __future__ import annotations

import re
import textwrap
import time

from .latex import CompileResult, check_tex
from .samples import SAMPLE_TEX


def text_pdf(title: str, lines: list[str], *, header: str | None = None) -> bytes:
    """PDF de una página con texto (Helvetica, admite tildes y ñ). Sin dependencias externas."""

    def esc(s: str) -> bytes:
        b = s.encode("cp1252", "replace")
        return b.replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")

    wrapped: list[str] = []
    for line in lines:
        wrapped += textwrap.wrap(line, 92) or [""]
    ops = [b"BT"]
    if header:
        header_x = max(56, 539 - len(header) * 4.8)
        ops += [b"/F1 8 Tf", b"0.48 g", f"1 0 0 1 {header_x:.1f} 812 Tm".encode(), b"(" + esc(header) + b") Tj", b"0 g"]
    ops += [b"/F1 17 Tf", b"1 0 0 1 56 780 Tm", b"(" + esc(title) + b") Tj", b"/F1 11 Tf", b"0 -30 Td"]
    for line in wrapped[:44]:
        ops += [b"(" + esc(line) + b") Tj", b"0 -15.5 Td"]
    ops.append(b"ET")
    stream = b"\n".join(ops)
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
    ]
    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for i, obj in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + obj + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    for off in offsets:
        out += b"%010d 00000 n \n" % off
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref)
    return bytes(out)


class DemoCorrector:
    """Finge ser Gemini: tarda unos segundos y devuelve el documento de ejemplo."""

    def generate(self, statement_pdf, solution_pdf, *, title, subject, description, instructions=None, previous_tex=None) -> str:
        time.sleep(4)
        tex = SAMPLE_TEX
        if instructions:
            tex = "% INDICACIONES: " + " ".join(instructions.split()) + "\n" + tex
        return tex

    def fix(self, tex: str, errors: str) -> str:
        return tex


def _unescape(s: str) -> str:
    return re.sub(r"\\(textbackslash|textasciitilde|textasciicircum)\{\}", "", s).replace("\\", "")


def demo_compile(tex: str) -> CompileResult:
    """Finge compilar: aplica el filtro de seguridad real y genera un PDF de texto."""
    problems = check_tex(tex)
    if problems:
        return CompileResult(ok=False, errors="\n".join(problems))
    time.sleep(2)
    m = re.search(r"\\def\\nombrealumno\{(.*?)\}\\def\\titulotarea\{(.*?)\}\\begin\{document\}", tex)
    name, title = (_unescape(m.group(1)), _unescape(m.group(2))) if m else ("Alumno/a", "Tarea")
    ind = re.search(r"^% INDICACIONES: (.*)$", tex, re.M)
    lines = [
        f"Alumno/a: {name}",
        "",
        "Solución paso a paso:",
        "  - el enunciado resumido,",
        "  - la solución oficial justificada,",
        "  - el análisis de la entrega y los pasos que conviene mejorar,",
        "  - esquemas, gráficas y una tabla de puntuación.",
        "",
    ]
    if ind:
        lines += ["Indicaciones del profesor aplicadas en esta versión:", "  " + ind.group(1), ""]
    lines += [
        "Ejemplo de contenido:",
        "1. Enunciado: calcula la velocidad media de un móvil que recorre 100 m en 20 s.",
        "2. Solución: v = Δx / Δt = 100 m / 20 s = 5 m/s.",
        "3. Lo que has hecho bien: has planteado bien la fórmula.",
        "4. Dónde está el fallo: en el paso 2 dividiste 20/100 en lugar de 100/20.",
        "5. Puntuación orientativa: 5 / 10.",
        "Consejo: comprueba siempre las unidades del resultado.",
    ]
    return CompileResult(ok=True, pdf=text_pdf(f"Corrección: {title}", lines, header="Hugo Fernández Foz"))
