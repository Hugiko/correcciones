# syntax=docker/dockerfile:1
# Python 3.12 + TeX Live de Debian 13 «trixie» (TeX Live 2024).
FROM python:3.12-slim-trixie

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    DEBIAN_FRONTEND=noninteractive

# TeX Live. En Debian: TikZ/PGF y pgfplots vienen en texlive-pictures; tcolorbox en texlive-latex-extra;
# babel-spanish en texlive-lang-spanish; siunitx en texlive-science.
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
        latexmk \
        lmodern \
        texlive-latex-base \
        texlive-latex-recommended \
        texlive-latex-extra \
        texlive-fonts-recommended \
        texlive-lang-spanish \
        texlive-science \
        texlive-pictures \
        texlive-plain-generic \
 && rm -rf /var/lib/apt/lists/* /usr/share/doc/* /usr/share/man/*

# Usuario sin privilegios: ni la app ni pdflatex se ejecutan como root.
RUN useradd --create-home --uid 10001 --shell /usr/sbin/nologin app

WORKDIR /srv
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY app ./app

USER app

# Autocomprobación en el build: compila el documento de ejemplo (TikZ, pgfplots, tcolorbox, babel-spanish)
# y verifica que el filtro y la restricción openin_any=p están activos. Si falla, el build se detiene aquí.
RUN python -m app.selfcheck

ENV PORT=8000
EXPOSE 8000
# Render indica el puerto en $PORT. --proxy-headers: IP real del cliente (rate limiting) y esquema https.
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips='*' --timeout-graceful-shutdown 20"]
