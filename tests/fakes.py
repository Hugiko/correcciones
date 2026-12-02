"""Dobles de prueba: Gemini simulado y compilador simulado."""
from __future__ import annotations

from app.latex import CompileResult
from app.samples import SAMPLE_TEX

GOOD_TEX = SAMPLE_TEX
BROKEN_TEX = GOOD_TEX.replace(r"\section{Enunciado}", r"\section{Enunciado}\comandoroto", 1)
EVIL_TEX = GOOD_TEX.replace(r"\section{Enunciado}", r"\section{Enunciado}\input{/etc/passwd}", 1)


class FakeCorrector:
    """Devuelve las respuestas indicadas en orden: primero generate, luego cada fix."""

    def __init__(self, generate_result: str = GOOD_TEX, fixes: list[str] | None = None, raise_on_generate: Exception | None = None,
                 on_generate=None):
        self.generate_result = generate_result
        self.fixes = list(fixes or [])
        self.raise_on_generate = raise_on_generate
        self.on_generate = on_generate
        self.generate_calls: list[dict] = []
        self.fix_calls: list[tuple[str, str]] = []

    def generate(self, statement_pdf, solution_pdf, **kw):
        self.generate_calls.append({"statement": statement_pdf, "solution": solution_pdf, **kw})
        if self.on_generate:
            self.on_generate()
        if self.raise_on_generate:
            raise self.raise_on_generate
        return self.generate_result

    def fix(self, tex, errors):
        self.fix_calls.append((tex, errors))
        return self.fixes.pop(0) if self.fixes else tex


class FakeCompiler:
    """Falla si el documento contiene \\comandoroto; si no, devuelve un PDF mínimo."""

    def __init__(self):
        self.calls: list[str] = []

    def __call__(self, tex: str) -> CompileResult:
        self.calls.append(tex)
        if r"\comandoroto" in tex:
            line = next(i for i, l in enumerate(tex.splitlines(), 1) if r"\comandoroto" in l)
            log = f"./main.tex:{line}: Undefined control sequence.\nl.{line} \\section{{Enunciado}}\\comandoroto\n"
            return CompileResult(ok=False, log=log, errors=log + "\nCódigo: " + tex.splitlines()[line - 2])
        return CompileResult(ok=True, pdf=b"%PDF-1.4 correccion simulada\n%%EOF")
