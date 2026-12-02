"""Fase 3a: filtro de seguridad LaTeX, extracción de la respuesta, inyección de macros y compilación."""
import pytest

from app.ai import AIError, extract_latex
from app.latex import check_tex, compile_tex, inject_macros, latex_available, latex_escape, summarize_log

from .fakes import GOOD_TEX


def test_good_document_passes_filter():
    assert check_tex(GOOD_TEX) == []


@pytest.mark.parametrize(
    "payload",
    [
        r"\immediate\write18{rm -rf /}",
        r"\input{/etc/passwd}",
        r"\include{../secreto}",
        r"\openin5=/etc/passwd",
        r"\openout3=evil.tex",
        r"\read5 to \x",
        r"\catcode`\X=0",
        r"\csname input\endcsname{/etc/passwd}",
        r"\UseName{file_input:n}{/etc/passwd}",
        r"\makeatletter\@input{/etc/passwd}",
        r"\makeatletter\@@input /etc/passwd",
        r"\csuse{input}{/etc/passwd}",
        r"^^5cinput{/etc/passwd}",
        r"\scantokens{\input x}",
        r"\directlua{os.execute('id')}",
        r"\pdfobj file {/etc/passwd}",
        r"\pdffiledump length 100 {/etc/passwd}",
        r"\includegraphics{/etc/passwd}",
        r"\lstinputlisting{/etc/passwd}",
        r"\verbatiminput{/etc/passwd}",
        r"\verb|%|\input{/etc/passwd}",
        r"\ExplSyntaxOn \file_input:n {/etc/passwd}",
        r"\addplot table {/etc/passwd};",
        r"\addplot[red] file {datos.dat};",
        r"\addplot gnuplot {x^2};",
        r"\begin{filecontents}{x.tex}hola\end{filecontents}",
        r"\bibliography{/etc/passwd}",
    ],
)
def test_dangerous_commands_are_blocked(payload):
    tex = GOOD_TEX.replace(r"\section{Enunciado}", r"\section{Enunciado}" + payload, 1)
    assert check_tex(tex), payload


@pytest.mark.parametrize("pkg", [r"\usepackage{shellesc}", r"\usepackage{minted}", r"\usepackage{../../evil}", r"\usepackage{/tmp/x}"])
def test_dangerous_packages_are_blocked(pkg):
    tex = GOOD_TEX.replace(r"\begin{document}", pkg + "\n" + r"\begin{document}", 1)
    assert check_tex(tex)


def test_inline_tables_and_safe_commands_allowed():
    body = r"""\addplot table {
x y
0 0
1 1
};
\inputencoding{utf8} \fontsize{12}{14}\selectfont \textbf{\input-like text}"""
    # "\input-like" sí es \input -> bloqueado; lo quitamos para comprobar el resto
    body = body.replace(r"\input-like", "input-like")
    tex = GOOD_TEX.replace(r"\section{Enunciado}", r"\section{Enunciado}" + body, 1)
    assert check_tex(tex) == []


def test_truncated_document_detected():
    assert any("end{document}" in p for p in check_tex(GOOD_TEX.split(r"\section{Resumen")[0]))


def test_extract_latex_variants():
    assert extract_latex("```latex\n" + GOOD_TEX + "```").startswith(r"\documentclass")
    noisy = "Claro, aquí tienes:\n" + GOOD_TEX + "\nEspero que te sirva."
    out = extract_latex(noisy)
    assert out.startswith(r"\documentclass") and out.rstrip().endswith(r"\end{document}")
    with pytest.raises(AIError):
        extract_latex("No puedo ayudar con eso.")
    with pytest.raises(AIError):
        extract_latex("")


def test_inject_macros_escapes_and_keeps_line_numbers():
    tex = inject_macros(GOOD_TEX, "Ana_López & {hack}\\input", "Tarea #1: 50% $")
    assert tex.count("\n") == GOOD_TEX.count("\n")
    assert r"\def\nombrealumno{Ana\_López \& \{hack\}\textbackslash{}input}" in tex
    assert r"\def\titulotarea{Tarea \#1: 50\% \$}" in tex
    assert check_tex(tex) == []  # el nombre escapado no introduce comandos
    assert latex_escape("Zoë 🙂") == "Zoë ?"


def test_summarize_log_extracts_error_and_source():
    tex = "a\nb\n\\foo\nd\n"
    log = "This is pdfTeX\n./main.tex:3: Undefined control sequence.\nl.3 \\foo\n\nmore\n"
    out = summarize_log(log, tex)
    assert "Undefined control sequence" in out and "3 | \\foo" in out


def test_compile_refuses_dangerous_document_without_running():
    res = compile_tex(GOOD_TEX.replace(r"\section{Enunciado}", r"\section{Enunciado}\input{/etc/passwd}", 1))
    assert not res.ok and "no permitidos" in res.errors


@pytest.mark.skipif(not latex_available(), reason="latexmk no instalado (se ejecuta en la imagen Docker)")
def test_real_compilation_with_tikz_pgfplots_tcolorbox():
    res = compile_tex(inject_macros(GOOD_TEX, "Ana Pérez", "Cinemática"), timeout=240)
    assert res.ok, res.errors
    assert res.pdf.startswith(b"%PDF")
    bad = compile_tex(inject_macros(GOOD_TEX.replace(r"\section{Enunciado}", r"\section{Enunciado}\comandoroto", 1), "A", "T"))
    assert not bad.ok and "Undefined control sequence" in bad.errors
