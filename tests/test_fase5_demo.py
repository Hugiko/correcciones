"""Modo demostración local: PDFs generados válidos y pipeline simulado completo."""
from app import demo, pipeline
from app.files import validate_pdf
from app.samples import SAMPLE_TEX

from .fakes import EVIL_TEX


def test_text_pdf_is_valid_and_supports_spanish():
    pdf = demo.text_pdf("Corrección: Óptica", ["Ñandú, acción, 100 m / 20 s = 5 m/s (ejemplo)", "x" * 300])
    assert validate_pdf(pdf, "c.pdf", "application/pdf") == 1


def test_demo_pipeline_produces_pdf(monkeypatch):
    monkeypatch.setattr(demo.time, "sleep", lambda s: None)
    out = pipeline.run_generation(
        demo.DemoCorrector(), demo.demo_compile, statement_pdf=b"E", solution_pdf=b"S", title="Óptica & luz",
        subject=None, description=None, student_name="Lucía Martín", instructions="Añade una gráfica",
    )
    assert out.ok and validate_pdf(out.pdf, "c.pdf", "application/pdf") == 1
    assert "Lucía Martín" in out.pdf.decode("cp1252") and "Añade una gráfica" in out.pdf.decode("cp1252")


def test_demo_compiler_still_applies_security_filter():
    assert not demo.demo_compile(EVIL_TEX).ok
    assert demo.demo_compile(SAMPLE_TEX).ok
