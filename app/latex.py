"""Saneado y compilación segura de LaTeX.

Defensa en profundidad (el LaTeX lo genera una IA que lee PDFs de alumnos: puede haber
inyección de instrucciones):
  1. Lista de comandos prohibidos (lectura/escritura de archivos, shell, trucos de catcode...).
  2. pdflatex con -no-shell-escape y variables kpathsea openin_any/openout_any = p
     (no se puede abrir nada fuera del directorio temporal ni rutas absolutas).
  3. Directorio temporal nuevo por compilación, latexmk -norc (sin archivos rc), sin BibTeX.
  4. Timeout que mata todo el grupo de procesos.
"""
from __future__ import annotations

import os
import re
import shutil
import signal
import subprocess
import tempfile
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from .config import settings

# --------------------------------------------------------------------------- saneado
FORBIDDEN_COMMANDS = {
    # E/S de archivos y shell
    "write", "immediate", "openout", "openin", "read", "readline", "closeout", "closein", "newwrite", "newread",
    "input", "include", "includeonly", "InputIfFileExists", "IfFileExists", "loadfile",
    "ShellEscape", "shellescape", "directlua", "latelua", "luaexec", "luadirect", "luacode",
    # trucos para construir o llamar comandos por su nombre (y así esquivar esta lista)
    "catcode", "csname", "scantokens", "primitive", "pdfprimitive", "ExplSyntaxOn", "ProvidesExplPackage",
    "UseName", "@nameuse", "@namedef", "@nameedef", "csuse", "csdef", "csedef", "csgdef", "csxdef", "cslet",
    "letcs", "csletcs", "ifcsname",
    # primitivas de pdfTeX que leen o incrustan archivos
    "pdfobj", "pdffiledump", "pdfmdfivesum", "pdffilesize", "pdffilemoddate", "pdfximage", "pdfrefximage",
    "pdfmapfile", "pdfmapline", "filedump", "filesize", "filemoddate", "mdfivesum", "font",
    # comandos de paquetes que leen archivos externos
    "includegraphics", "pgfimage", "pgfdeclareimage", "lstinputlisting", "verbatiminput", "VerbatimInput",
    "inputminted", "tcbinputlisting", "pgfplotstableread", "DTLloaddb", "DTLloadrawdb", "csvreader",
    "csvautotabular", "csvautobooktabular", "CatchFileDef", "CatchFileEdef", "tikzexternalize",
    "bibliography", "addbibresource",
}
FORBIDDEN_PACKAGES = {
    "shellesc", "minted", "bashful", "pythontex", "luacode", "catchfile", "write18", "datatool", "csvsimple",
    "filecontents", "fancyvrb", "epstopdf", "svg", "pdfpages",
    "standalone", "import", "subfiles", "docmute", "luatex85", "sagetex", "embedfile", "attachfile", "attachfile2",
}
_CMD_RE = re.compile(r"\\([A-Za-z@]+)")
_PKG_RE = re.compile(r"\\(?:usepackage|RequirePackage|documentclass|LoadClass)\s*(?:\[[^\]]*\])?\s*\{([^}]*)\}")
_TIKZLIB_RE = re.compile(r"\\use(?:tikz|pgfplots)library\s*\{([^}]*)\}")
_ADDPLOT_FILE_RE = re.compile(
    r"\\addplot3?\+?\s*(?:\[[^\]]*\])?\s*(?:file|gnuplot|shell|table\s*(?:\[[^\]]*\])?\s*\{\s*[^\s{}\\]+\s*\})", re.S
)


def check_tex(tex: str) -> list[str]:
    """Devuelve la lista de problemas (vacía si el documento es aceptable)."""
    problems: list[str] = []
    if "^^" in tex:
        problems.append("No se permite la notación ^^ (códigos de carácter).")
    # Se analiza el texto completo, comentarios incluidos: quitarlos con una expresión regular se puede
    # burlar (p. ej. \verb|%|\input{...}). Preferimos algún falso positivo a un falso negativo.
    body = tex
    if "\\documentclass" not in body:
        problems.append("Falta \\documentclass.")
    if "\\begin{document}" not in body:
        problems.append("Falta \\begin{document}.")
    if "\\end{document}" not in body:
        problems.append("Falta \\end{document} (¿respuesta cortada? Hazla más concisa).")

    found = sorted({name for name in _CMD_RE.findall(body) if name in FORBIDDEN_COMMANDS or re.match(r"^@+i*input", name)})
    if found:
        problems.append("Comandos no permitidos: " + ", ".join("\\" + n for n in found) + ".")

    for group in _PKG_RE.findall(body):
        for name in (p.strip() for p in group.split(",")):
            if not name:
                continue
            if not re.fullmatch(r"[A-Za-z0-9\-]+", name):
                problems.append(f"Nombre de paquete/clase no válido: {name!r} (no se permiten rutas).")
            elif name in FORBIDDEN_PACKAGES:
                problems.append(f"Paquete no permitido: {name}.")
    for group in _TIKZLIB_RE.findall(body):
        if "external" in group:
            problems.append("La librería TikZ «external» no está permitida.")
    if _ADDPLOT_FILE_RE.search(body):
        problems.append("\\addplot no puede leer archivos externos ni usar gnuplot/shell: escribe los datos en línea (coordinates).")
    if re.search(r"\\begin\s*\{\s*filecontents\*?\s*\}", body):
        problems.append("El entorno filecontents no está permitido.")
    return problems


# --------------------------------------------------------------------------- macros del sistema
_LATEX_SPECIALS = {
    "\\": r"\textbackslash{}", "{": r"\{", "}": r"\}", "$": r"\$", "&": r"\&", "#": r"\#",
    "^": r"\textasciicircum{}", "_": r"\_", "%": r"\%", "~": r"\textasciitilde{}",
}


def latex_escape(text: str) -> str:
    text = unicodedata.normalize("NFC", text or "")
    # pdflatex con utf8 solo maneja bien caracteres latinos: sustituimos el resto.
    text = "".join(ch if ord(ch) < 0x250 else "?" for ch in text)
    text = re.sub(r"\s+", " ", text).strip()
    return "".join(_LATEX_SPECIALS.get(ch, ch) for ch in text)


def inject_macros(tex: str, student_name: str, task_title: str) -> str:
    """Define \\nombrealumno y \\titulotarea justo antes de \\begin{document}, en la MISMA línea
    (así los números de línea del log coinciden con el LaTeX que generó la IA, que nunca ve el nombre)."""
    defs = (
        "\\def\\nombrealumno{" + latex_escape(student_name) + "}"
        "\\def\\titulotarea{" + latex_escape(task_title) + "}"
    )
    return tex.replace("\\begin{document}", defs + "\\begin{document}", 1)


# --------------------------------------------------------------------------- compilación
@dataclass
class CompileResult:
    ok: bool
    pdf: bytes | None = None
    log: str = ""
    errors: str = ""
    timed_out: bool = False
    extra: dict = field(default_factory=dict)


def _kill_tree(proc: subprocess.Popen) -> None:
    try:
        if os.name == "posix":
            os.killpg(proc.pid, signal.SIGKILL)
        else:  # pragma: no cover - solo desarrollo en Windows
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
    except (ProcessLookupError, PermissionError):
        pass


def latex_available() -> bool:
    return shutil.which(settings.latexmk_path) is not None


def summarize_log(log: str, tex: str, max_chars: int = 6000) -> str:
    """Extrae los errores relevantes del log de pdflatex, con el fragmento de código correspondiente."""
    lines = log.splitlines()
    blocks: list[str] = []
    line_numbers: list[int] = []
    seen: set[str] = set()
    for i, line in enumerate(lines):
        m = re.match(r"^(?:\./)?main\.tex:(\d+): (.*)", line)
        if m or line.startswith("! "):
            block = "\n".join(lines[i : i + 6]).strip()
            if block in seen:
                continue
            seen.add(block)
            blocks.append(block)
            if m:
                line_numbers.append(int(m.group(1)))
            if len(blocks) >= 6:
                break
    if not blocks:
        tail = "\n".join(lines[-40:])
        return tail[-max_chars:] or "pdflatex falló sin mensaje de error reconocible."
    src = tex.splitlines()
    for n in line_numbers[:3]:
        lo, hi = max(1, n - 3), min(len(src), n + 2)
        snippet = "\n".join(f"{k:5d} | {src[k - 1]}" for k in range(lo, hi + 1))
        blocks.append(f"Código alrededor de la línea {n}:\n{snippet}")
    out = "\n\n".join(blocks)
    return out[:max_chars]


def compile_tex(tex: str, timeout: int | None = None) -> CompileResult:
    """Compila con latexmk + pdflatex en un directorio temporal aislado (solo si pasa el filtro)."""
    problems = check_tex(tex)
    if problems:  # nunca se compila algo que no haya pasado el filtro
        return CompileResult(ok=False, errors="\n".join(problems))
    if not latex_available():
        return CompileResult(ok=False, errors=f"No se encuentra {settings.latexmk_path} en el servidor (¿TeX Live instalado?).")
    return run_latexmk(tex, timeout or settings.latex_timeout)


def run_latexmk(tex: str, timeout: int) -> CompileResult:
    """Ejecución en sí (sin filtro). Úsese solo a través de compile_tex, salvo en la autocomprobación."""
    workdir = Path(tempfile.mkdtemp(prefix="latex-"))
    try:
        (workdir / "main.tex").write_text(tex, encoding="utf-8")
        engine = "pdflatex -no-shell-escape -interaction=nonstopmode -halt-on-error -file-line-error %O %S"
        cmd = [
            settings.latexmk_path, "-norc", "-pdf", "-bibtex-", "-interaction=nonstopmode", "-halt-on-error",
            "-file-line-error", f"-pdflatex={engine}", "main.tex",
        ]
        env = {
            **os.environ,
            "openin_any": "p",    # no leer fuera del directorio de trabajo ni rutas absolutas
            "openout_any": "p",   # no escribir fuera del directorio de trabajo
            "shell_escape": "f",  # \write18 desactivado aunque alguien lo pida
            "max_print_line": "1000",  # líneas de log sin cortar
        }
        env.pop("TEXMFOUTPUT", None)  # sin TEXMFOUTPUT, openin_any=p prohíbe cualquier ruta absoluta
        kwargs = {"start_new_session": True} if os.name == "posix" else {}
        proc = subprocess.Popen(
            cmd, cwd=workdir, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **kwargs
        )
        try:
            out, _ = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            _kill_tree(proc)
            proc.communicate()
            return CompileResult(ok=False, timed_out=True, errors=f"La compilación superó el tiempo máximo ({timeout} s). Simplifica las figuras.")

        log_path = workdir / "main.log"
        log = log_path.read_text(encoding="utf-8", errors="replace") if log_path.exists() else out.decode("utf-8", "replace")
        pdf_path = workdir / "main.pdf"
        if proc.returncode == 0 and pdf_path.exists() and pdf_path.stat().st_size > 0:
            return CompileResult(ok=True, pdf=pdf_path.read_bytes(), log=log)
        return CompileResult(ok=False, log=log, errors=summarize_log(log, tex))
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
