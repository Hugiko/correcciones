"""Autocomprobación de LaTeX: compila el documento de ejemplo (TikZ, pgfplots, tcolorbox, babel-spanish...).

Se ejecuta al construir la imagen Docker: si falta algún paquete de TeX Live, el build falla
aquí con un mensaje claro en vez de fallar más tarde con la primera corrección real.
Uso manual:  python -m app.selfcheck
"""
from __future__ import annotations

import sys
import time

from .latex import compile_tex, inject_macros, latex_available, run_latexmk
from .samples import SAMPLE_TEX


def main() -> int:
    if not latex_available():
        print("ERROR: latexmk no está instalado.")
        return 1
    t0 = time.monotonic()
    res = compile_tex(inject_macros(SAMPLE_TEX, "Alumna de Prueba", "Autocomprobación"), timeout=300)
    if not res.ok:
        print("ERROR: el documento de ejemplo no compila:\n" + res.errors)
        return 1
    # 1.ª barrera: el filtro bloquea un documento peligroso sin llegar a compilarlo.
    evil = compile_tex(SAMPLE_TEX.replace(r"\section{Enunciado}", r"\section{Enunciado}\input{/etc/passwd}", 1))
    if evil.ok or "no permitidos" not in evil.errors:
        print("ERROR: el filtro de seguridad no bloqueó \\input{/etc/passwd}")
        return 1
    # 2.ª barrera: aunque algo se colara por el filtro, pdflatex (openin_any=p) no puede leer fuera del directorio.
    probe = (
        "\\documentclass{article}\\newread\\sonda\\openin\\sonda=/etc/passwd "
        "\\ifeof\\sonda\\typeout{LECTURA-BLOQUEADA}\\else\\typeout{LECTURA-PERMITIDA}\\fi"
        "\\begin{document}x\\end{document}\n"
    )
    raw = run_latexmk(probe, timeout=120)
    if "LECTURA-BLOQUEADA" not in raw.log:
        print("ERROR: pdflatex pudo abrir /etc/passwd: la restricción openin_any=p no está activa.\n" + raw.log[-1500:])
        return 1
    print(f"OK: LaTeX compila ({len(res.pdf) // 1024} KB en {time.monotonic() - t0:.1f} s); filtro y openin_any=p activos.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
