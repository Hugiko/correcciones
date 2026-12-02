"""Comprueba, desde tu equipo, que todos los servicios de la nube están bien configurados.

Uso:
    python scripts/verificar_nube.py configuracion-nube.env [--correo tu@correo.com]

Comprueba: variables obligatorias, conexión a MariaDB (y crea las tablas corr_*), almacenamiento de PDFs
(crea los buckets privados y prueba subir/firmar/descargar/borrar), Gemini (llamada mínima)
y Resend (envía un correo de prueba si indicas --correo). No modifica nada más.
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

REQUIRED = ["DATABASE_URL", "GEMINI_API_KEY", "ADMIN_USER", "ADMIN_PASSWORD"]
results: list[tuple[str, bool, str]] = []


def report(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, ok, detail))
    print(f"  [{'OK' if ok else 'FALLO'}] {name}" + (f" — {detail}" if detail else ""), flush=True)


def load_env_file(path: Path) -> dict[str, str]:
    values = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            values[k.strip()] = v.strip().strip('"').strip("'")
    return values


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("archivo", nargs="?", default="configuracion-nube.env")
    p.add_argument("--correo", help="envía un correo de prueba a esta dirección")
    args = p.parse_args()

    values = load_env_file(Path(args.archivo))
    os.environ["NO_DOTENV"] = "1"
    os.environ.pop("RENDER", None)
    for k, v in values.items():
        if v:
            os.environ[k] = v

    print("\n1) Variables")
    missing = [k for k in REQUIRED if not values.get(k)]
    report("Variables obligatorias", not missing, "faltan: " + ", ".join(missing) if missing else "completas")
    if values.get("ADMIN_PASSWORD") and len(values["ADMIN_PASSWORD"]) < 12:
        print("  [AVISO] Contraseña del profesor: se recomiendan 12+ caracteres")
    if values.get("SUPABASE_KEY", "").startswith("sb_publishable"):
        report("Clave de Supabase", False, "es la clave pública; hace falta la SECRETA (sb_secret_...)")

    from app.config import settings  # se importa después de cargar las variables

    print("\n2) Base de datos")
    if values.get("DATABASE_URL"):
        try:
            from sqlalchemy import inspect, text

            from app.db import engine, init_db

            with engine.connect() as conn:
                version = conn.execute(text("SELECT VERSION()")).scalar()
            report("Conexión", True, f"servidor {version}")
            init_db()
            tables = sorted(t for t in inspect(engine).get_table_names() if t.startswith("corr_"))
            report("Tablas de la app (prefijo corr_)", len(tables) == 6, ", ".join(tables))
        except Exception as exc:
            report("Conexión", False, str(exc).splitlines()[0][:300])

    print(f"\n3) Almacenamiento de PDFs ({settings.storage_backend})")
    if settings.storage_backend == "db" and values.get("DATABASE_URL"):
        try:
            from app.storage import DatabaseStorage

            st = DatabaseStorage()
            data = bytes(range(256)) * 9000  # ~2,3 MB: prueba el troceado en varias filas
            key = f"verificacion/{int(time.time())}.bin"
            st.upload("correcciones", key, data, "application/octet-stream")
            ok = st.download("correcciones", key) == data
            st.delete("correcciones", [key])
            report("Guardar / leer / borrar en MariaDB", ok, f"{len(data) // 1024} KB troceados en filas de 1 MB")
        except Exception as exc:
            report("Almacenamiento en BD", False, str(exc)[:300])
    if settings.storage_backend == "supabase":
        try:
            import httpx

            from app.storage import SupabaseStorage, all_buckets

            st = SupabaseStorage(settings.supabase_url, settings.supabase_key, 60)
            st.ensure_ready(all_buckets())
            for b in all_buckets():
                r = st.http.get(f"{st.api}/bucket/{b}")
                ok = r.status_code == 200 and not r.json().get("public")
                report(f"Bucket «{b}»", ok, "privado" if ok else f"{r.status_code} {r.text[:150]}")
            key = f"verificacion/{int(time.time())}.txt"
            st.upload(settings.bucket_correcciones, key, b"prueba", "text/plain")
            signed = st.signed_url(settings.bucket_correcciones, key)
            got = httpx.get(signed, timeout=30)
            st.delete(settings.bucket_correcciones, [key])
            report("Subir / URL firmada / borrar", got.status_code == 200 and got.content == b"prueba", f"HTTP {got.status_code}")
        except Exception as exc:
            report("Supabase", False, str(exc)[:300])

    print("\n4) Gemini")
    if settings.gemini_api_key:
        try:
            from app.ai import GeminiCorrector

            g = GeminiCorrector()
            t0 = time.monotonic()
            r = g.client.models.generate_content(model=g.model, contents="Responde solo con la palabra: listo")
            report(f"Modelo {g.model}", bool(r.text), f"respondió «{(r.text or '').strip()[:40]}» en {time.monotonic() - t0:.1f} s")
        except Exception as exc:
            report("Gemini", False, str(exc)[:300])

    print("\n5) Correo (Resend)")
    if not settings.resend_api_key:
        report("Resend", False, "sin RESEND_API_KEY: los avisos por correo se simularán")
    elif not values.get("MAIL_FROM"):
        report("Remitente", False, "falta MAIL_FROM")
    elif args.correo:
        try:
            from app.mailer import send_email

            send_email(args.correo, "Prueba de configuración", "<p>La configuración de Resend funciona.</p>", "La configuración de Resend funciona.")
            report("Correo de prueba", True, f"enviado a {args.correo} desde {settings.mail_from}")
        except Exception as exc:
            report("Correo de prueba", False, str(exc)[:300])
    else:
        report("Resend", True, "clave presente (usa --correo para enviar una prueba)")

    fails = [r for r in results if not r[1]]
    print("\n" + ("TODO LISTO para desplegar." if not fails else f"{len(fails)} punto(s) por revisar."))
    return 0 if not fails else 1


if __name__ == "__main__":
    sys.exit(main())
