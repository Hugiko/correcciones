"""Cliente de Gemini (SDK google-genai): envía los PDF directamente y devuelve LaTeX."""
from __future__ import annotations

import io
import logging
import re
import time
from typing import Protocol

from . import prompts
from .config import settings

log = logging.getLogger("ai")

# Por encima de este tamaño el PDF se sube con la Files API en vez de ir en línea en la petición.
INLINE_LIMIT = 8 * 1024 * 1024
TRANSIENT_CODES = {408, 429, 500, 502, 503, 504}


class AIError(RuntimeError):
    pass


class Corrector(Protocol):
    def generate(
        self,
        statement_pdf: bytes | None,
        solution_pdf: bytes,
        *,
        title: str,
        subject: str | None,
        description: str | None,
        instructions: str | None = None,
        previous_tex: str | None = None,
    ) -> str: ...

    def fix(self, tex: str, errors: str) -> str: ...


def extract_latex(text: str | None) -> str:
    """Saca el documento LaTeX de la respuesta (quita ```latex, texto antes/después...)."""
    if not text or not text.strip():
        raise AIError("Gemini devolvió una respuesta vacía.")
    t = text.strip()
    fenced = re.search(r"```(?:latex|tex)?\s*\n(.*?)```", t, re.S)
    if fenced and "\\documentclass" in fenced.group(1):
        t = fenced.group(1)
    start = t.find("\\documentclass")
    if start == -1:
        raise AIError("La respuesta de Gemini no contiene un documento LaTeX (\\documentclass).")
    end = t.rfind("\\end{document}")
    # Si falta \end{document} (respuesta cortada) se devuelve igualmente: el filtro lo detecta y se pide arreglarlo.
    t = t[start : end + len("\\end{document}")] if end != -1 else t[start:]
    return t.strip() + "\n"


class GeminiCorrector:
    def __init__(self, api_key: str | None = None, model: str | None = None):
        from google import genai
        from google.genai import types

        api_key = api_key or settings.gemini_api_key
        if not api_key:
            raise AIError("Falta GEMINI_API_KEY: no se puede generar la corrección.")
        self.types = types
        self.model = model or settings.gemini_model
        self.client = genai.Client(api_key=api_key, http_options=types.HttpOptions(timeout=settings.gemini_timeout * 1000))

    # ----------------------------------------------------------------- utilidades
    def _call(self, contents: list, system_instruction: str) -> str:
        from google.genai import errors

        config = self.types.GenerateContentConfig(
            system_instruction=system_instruction,
            max_output_tokens=settings.gemini_max_output_tokens,
        )
        delays = [5, 20, 60]
        for attempt in range(len(delays) + 1):
            try:
                resp = self.client.models.generate_content(model=self.model, contents=contents, config=config)
            except errors.APIError as exc:
                if exc.code in TRANSIENT_CODES and attempt < len(delays):
                    log.warning("Gemini %s (intento %d): %s. Reintentando en %ds", exc.code, attempt + 1, exc, delays[attempt])
                    time.sleep(delays[attempt])
                    continue
                raise AIError(f"Error de la API de Gemini ({exc.code}): {exc}") from exc
            text = getattr(resp, "text", None)
            if not text:
                reason = None
                try:
                    reason = resp.candidates[0].finish_reason
                except (AttributeError, IndexError, TypeError):
                    reason = getattr(getattr(resp, "prompt_feedback", None), "block_reason", None)
                raise AIError(f"Gemini no devolvió texto (motivo: {reason}).")
            return text
        raise AIError("Gemini no respondió tras varios intentos.")  # pragma: no cover

    def _pdf_part(self, data: bytes, name: str, uploaded: list):
        if len(data) <= INLINE_LIMIT:
            return self.types.Part.from_bytes(data=data, mime_type="application/pdf")
        f = self.client.files.upload(
            file=io.BytesIO(data), config=self.types.UploadFileConfig(mime_type="application/pdf", display_name=name)
        )
        uploaded.append(f)
        deadline = time.monotonic() + 120
        while getattr(f.state, "name", str(f.state)) == "PROCESSING" and time.monotonic() < deadline:
            time.sleep(3)
            f = self.client.files.get(name=f.name)
        if getattr(f.state, "name", str(f.state)) == "FAILED":
            raise AIError(f"Gemini no pudo procesar el PDF «{name}».")
        return f

    # ----------------------------------------------------------------- API pública
    def generate(self, statement_pdf, solution_pdf, *, title, subject, description, instructions=None, previous_tex=None) -> str:
        uploaded: list = []
        try:
            contents: list = []
            if statement_pdf:
                contents += ["DOCUMENTO 1 — ENUNCIADO DE LA TAREA (PDF):", self._pdf_part(statement_pdf, "enunciado.pdf", uploaded)]
            contents += ["DOCUMENTO 2 — SOLUCIÓN ENTREGADA POR EL ALUMNO (PDF):", self._pdf_part(solution_pdf, "entrega.pdf", uploaded)]
            contents.append(prompts.correction_request(title, subject, description, bool(statement_pdf)))
            if instructions:
                contents.append(prompts.teacher_instructions_block(instructions, previous_tex))
            return extract_latex(self._call(contents, prompts.SYSTEM_PROMPT))
        finally:
            for f in uploaded:
                try:
                    self.client.files.delete(name=f.name)
                except Exception:  # pragma: no cover
                    log.warning("No se pudo borrar el archivo temporal %s de Gemini", f.name)

    def fix(self, tex: str, errors: str) -> str:
        return extract_latex(self._call([prompts.fix_request(tex, errors)], prompts.FIX_SYSTEM_PROMPT))


def default_corrector() -> Corrector:
    return GeminiCorrector()
